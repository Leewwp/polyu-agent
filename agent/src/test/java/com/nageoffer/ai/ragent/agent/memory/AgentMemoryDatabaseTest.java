/*
 * Licensed to the Apache Software Foundation (ASF) under one or more
 * contributor license agreements.  See the NOTICE file distributed with
 * this work for additional information regarding copyright ownership.
 * The ASF licenses this file to You under the Apache License, Version 2.0
 * (the "License"); you may not use this file except in compliance with
 * the License.  You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

package com.nageoffer.ai.ragent.agent.memory;

import com.baomidou.mybatisplus.core.MybatisConfiguration;
import com.baomidou.mybatisplus.core.config.GlobalConfig;
import com.baomidou.mybatisplus.core.toolkit.GlobalConfigUtils;
import com.baomidou.mybatisplus.core.toolkit.IdWorker;
import com.baomidou.mybatisplus.spring.MybatisSqlSessionFactoryBean;
import org.springframework.http.converter.json.Jackson2ObjectMapperBuilder;
import com.nageoffer.ai.ragent.agent.config.AgentProperties;
import com.nageoffer.ai.ragent.agent.dao.entity.AgentMessageDO;
import com.nageoffer.ai.ragent.agent.dao.mapper.AgentMemoryCursorMapper;
import com.nageoffer.ai.ragent.agent.dao.mapper.AgentMemoryMapper;
import com.nageoffer.ai.ragent.agent.dao.mapper.AgentMessageMapper;
import com.nageoffer.ai.ragent.framework.database.MyMetaObjectHandler;
import com.nageoffer.ai.ragent.rag.core.prompt.AgentPromptResolver;
import io.agentscope.core.message.Msg;
import io.agentscope.core.message.TextBlock;
import io.agentscope.core.model.ChatResponse;
import io.agentscope.core.model.Model;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.mockito.ArgumentCaptor;
import org.mybatis.spring.SqlSessionTemplate;
import org.redisson.Redisson;
import org.redisson.api.RLock;
import org.redisson.api.RedissonClient;
import org.redisson.config.Config;
import org.springframework.context.annotation.AnnotationConfigApplicationContext;
import org.springframework.context.annotation.Configuration;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.springframework.transaction.annotation.EnableTransactionManagement;
import org.springframework.transaction.support.TransactionTemplate;
import reactor.core.publisher.Flux;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyList;
import static org.mockito.ArgumentMatchers.anyMap;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/**
 * 真实 PostgreSQL 上的批次机制：门槛按用户跨会话累计，A→B→A 的积压是一批、一次仲裁
 * 模型与锁是桩，只验取数、排序、会话编号与游标；语义交给 resources/regression/agent-long-term-memory 的在线回归
 * 使用单独的合成 PostgreSQL 和 Redis 环境，普通单测跳过。
 */
@EnabledIfEnvironmentVariable(named = "RAGENT_LIVE_MEMORY_TEST", matches = "true")
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class AgentMemoryDatabaseTest {

    private final List<String> users = new ArrayList<>();
    private AnnotationConfigApplicationContext context;
    private AgentMemoryRepository repository;
    private JdbcTemplate jdbc;
    private AgentMemoryProperties memory;
    private RedissonClient reviewRedis;
    private AgentMemoryLock reviewLock;
    private SqlSessionTemplate session;
    private DataSourceTransactionManager manager;

    @Configuration(proxyBeanMethods = false)
    @EnableTransactionManagement(proxyTargetClass = true)
    static class Transactions {
    }

    @BeforeAll
    void setUp() throws Exception {
        memory = new AgentMemoryProperties();
        DriverManagerDataSource source = new DriverManagerDataSource();
        source.setDriverClassName("org.postgresql.Driver");
        String url = System.getenv("RAGENT_MEMORY_TEST_JDBC_URL");
        assertThat(url).matches("jdbc:postgresql://[a-zA-Z0-9.-]+:[0-9]+/memory_fixture");
        source.setUrl(url);
        source.setUsername("memory_fixture");
        source.setPassword(System.getenv("RAGENT_MEMORY_TEST_PG_PASSWORD"));
        jdbc = new JdbcTemplate(source);
        manager = new DataSourceTransactionManager(source);
        assertThat(jdbc.queryForObject("select current_database()", String.class)).isEqualTo("memory_fixture");
        String redisAddress = System.getenv("RAGENT_MEMORY_TEST_REDIS");
        assertThat(redisAddress).matches("redis://[a-zA-Z0-9.-]+:[0-9]+");
        Config redis = new Config();
        redis.setPassword(System.getenv("RAGENT_MEMORY_TEST_REDIS_PASSWORD"));
        redis.useSingleServer().setAddress(redisAddress);
        reviewRedis = Redisson.create(redis);
        reviewLock = new AgentMemoryLock(reviewRedis);

        MybatisConfiguration configuration = new MybatisConfiguration();
        configuration.setMapUnderscoreToCamelCase(true);
        GlobalConfig globalConfig = GlobalConfigUtils.defaults().setMetaObjectHandler(new MyMetaObjectHandler());
        GlobalConfigUtils.setGlobalConfig(configuration, globalConfig);
        configuration.addMapper(AgentMemoryMapper.class);
        configuration.addMapper(AgentMemoryCursorMapper.class);
        configuration.addMapper(AgentMessageMapper.class);
        MybatisSqlSessionFactoryBean factory = new MybatisSqlSessionFactoryBean();
        factory.setDataSource(source);
        factory.setConfiguration(configuration);
        factory.setGlobalConfig(globalConfig);
        session = new SqlSessionTemplate(factory.getObject());
        context = new AnnotationConfigApplicationContext();
        context.register(Transactions.class);
        context.registerBean("transactionManager", DataSourceTransactionManager.class, () -> manager);
        context.registerBean(AgentMemoryRepository.class, () -> repository(memory, new AgentMemorySchema(jdbc, memory)));
        context.refresh();
        repository = context.getBean(AgentMemoryRepository.class);
    }

    @AfterAll
    void cleanUp() {
        for (String user : users) {
            for (String table : List.of("t_agent_memory", "t_agent_message", "t_agent_memory_cursor", "t_agent_conversation")) {
                jdbc.update("delete from " + table + " where user_id = ?", user);
            }
        }
        if (context != null) context.close();
        if (reviewRedis != null) reviewRedis.shutdown();
    }

    /**
     * 主动整理只看本轮请求及同会话背景：别的对话里的积压不进材料，后台游标不动；新行带上请求消息 id 与表达时间
     */
    @Test
    void flushShouldHandleOnlyTheRequestAndRecordItsSource() {
        Seed seed = seed(List.of(new Step("A", "user", "我一直喜欢大屏"), new Step("T", "assistant", "您平时戴眼镜吗？"),
                new Step("T", "user", "对，一直戴，记住")));
        Model model = answering("{\"decisions\":[{\"action\":\"ADD\",\"content\":\"用户戴眼镜\",\"sourceMessageId\":\""
                + seed.lastUserMessage + "\"}],\"explanation\":\"结合助手的问题确认了戴眼镜\"}");

        AgentMemoryOutcome outcome = flusher(model).flush(seed.user, seed.lastUserMessage);

        assertThat(outcome.status()).isEqualTo(AgentMemoryOutcome.Status.COMMITTED);
        assertThat(outcome.changes()).containsExactly("新增：\"用户戴眼镜\"");
        assertThat(cursor(seed.user)).isNull();
        String material = judgeInput(model).get(1);
        assertThat(material).contains("您平时戴眼镜吗？", "对，一直戴，记住").doesNotContain("我一直喜欢大屏");
        // 种子消息走库默认时间带微秒，Date 只到毫秒；生产链路的消息时间由应用按毫秒写入
        Map<String, Object> row = jdbc.queryForMap("select m.source_message_id,"
                + " m.expressed_at = date_trunc('milliseconds', u.create_time) as same_time"
                + " from t_agent_memory m join t_agent_message u on u.id = m.source_message_id where m.user_id = ?", seed.user);
        assertThat(row.get("source_message_id")).isEqualTo(seed.lastUserMessage);
        assertThat(row.get("same_time")).isEqualTo(true);
    }

    /**
     * 后台门槛数的是用户跨会话的待处理条数：两条不抽，第三条一到就三条一起抽
     */
    @Test
    void backgroundShouldWaitForThreeAcrossConversationsThenTakeThemAll() throws Exception {
        Seed seed = seed(List.of(new Step("A", "user", "一"), new Step("B", "user", "二")));
        assertThat(learner(answering(EMPTY)).learn(seed.user).status())
                .isEqualTo(AgentMemoryOutcome.Status.BELOW_THRESHOLD);
        assertThat(cursor(seed.user)).isNull();

        String third = insert(seed.user, seed.conversations.get("A"), "user", "三");
        AgentMemoryOutcome outcome = learner(answering(EMPTY)).learn(seed.user);

        assertThat(outcome.status()).isEqualTo(AgentMemoryOutcome.Status.COMMITTED);
        assertThat(cursor(seed.user)).isEqualTo(third);
    }

    /**
     * 游标初值是建行那一刻已有的最后一条用户发言，之后再调不动；没有发言时为 NULL
     */
    @Test
    void ensureCursorShouldStopAtExistingMessagesAndNeverMove() {
        String user = IdWorker.getIdStr();
        users.add(user);
        String conversation = IdWorker.getIdStr();
        String history = insert(user, conversation, "user", "接入前的旧发言");

        repository.ensureCursor(user);
        insert(user, conversation, "user", "接入后的第一句");
        repository.ensureCursor(user);

        assertThat(cursor(user)).isEqualTo(history);
        assertThat(repository.loadUserMessagesAfter(user, cursor(user), 40)).extracting(AgentMessageDO::getContent)
                .containsExactly("接入后的第一句");
    }

    /**
     * 游标推进和记忆修改在同一个事务里：后面一步落空，前面已执行的删除和游标推进一起回滚
     */
    @Test
    void failedWriteShouldRollBackCursorAndEarlierChanges() {
        Seed seed = seed(List.of(new Step("A", "user", "忘掉我住杭州")));
        String memoryId = IdWorker.getIdStr();
        jdbc.update("insert into t_agent_memory (id,user_id,content,source_type) values (?,?,?,?)",
                memoryId, seed.user, "用户住在杭州", "FLUSH");
        AgentMemoryEdit edit = new AgentMemoryEdit(List.of(memoryId, "missing-id"), List.of(), List.of(), List.of());

        assertThatThrownBy(() -> repository.commitBackground(seed.user, null, seed.lastUserMessage, edit))
                .isInstanceOf(IllegalStateException.class);

        assertThat(cursor(seed.user)).isNull();
        assertThat(jdbc.queryForObject("select count(*) from t_agent_memory where user_id=? and invalid_at is null",
                Integer.class, seed.user)).isOne();
    }

    @Test
    void forgetChoiceIsOwnerAndVersionBoundAndClearsOnlySelectedContent() {
        memory.setForgetConfirmationEnabled(true);
        try {
            Seed sample = seed(List.of(new Step("A", "user", "请忘掉地址，保留颜色")));
            Seed other = seed(List.of(new Step("B", "user", "我是另一名用户")));
            String conversation = sample.conversations().get("A");
            String foreignConversation = other.conversations().get("B");
            ownConversation(sample.user(), conversation);
            ownConversation(other.user(), foreignConversation);
            String address = memoryRow(sample.user(), "合成地址：门牌 456, 喜欢橙色");
            String color = memoryRow(sample.user(), "喜欢蓝色");
            String otherAddress = memoryRow(other.user(), "另一位用户的地址");
            String decision = "{\"decisions\":[{\"action\":\"DELETE\",\"id\":\"" + address
                    + "\",\"sourceMessageId\":\"" + sample.lastUserMessage()
                    + "\"}],\"explanation\":\"已经忘掉\"}";
            var service = reviewFlusher(answering(decision));

            assertThat(service.flush(sample.user(), foreignConversation, sample.lastUserMessage()).status())
                    .isEqualTo(AgentMemoryOutcome.Status.FAILED);
            assertThat(service.flush(sample.user(), conversation, sample.lastUserMessage()).status())
                    .isEqualTo(AgentMemoryOutcome.Status.NEEDS_CONFIRMATION);
            assertThat(service.pendingForget(sample.user(), conversation, false).targets()).isEmpty();
            assertThat(service.pendingForget(other.user(), conversation, true).requests()).isEmpty();
            assertThat(service.pendingForget(sample.user(), foreignConversation, true).targets()).isEmpty();
            var shown = service.pendingForget(sample.user(), conversation, true);
            assertThat(shown.requests()).containsExactly(new AgentMemoryForget.Pending(sample.lastUserMessage()));
            assertThat(shown.targets()).extracting(AgentMemoryForget.Target::content)
                    .containsExactlyInAnyOrder("合成地址：门牌 456, 喜欢橙色", "喜欢蓝色");
            var old = shown.targets().stream().filter(target -> target.id().equals(address)).findFirst().orElseThrow();
            var choice = new AgentMemoryForget.Selection(address, old.version());
            assertThat(service.resolveForget(other.user(), forgetRequest(sample, List.of(choice))))
                    .isEqualTo(AgentMemoryForget.Status.NOT_PENDING);
            assertThat(service.resolveForget(sample.user(), forgetRequest(sample,
                    List.of(new AgentMemoryForget.Selection(otherAddress, old.version())))))
                    .isEqualTo(AgentMemoryForget.Status.STALE);

            jdbc.update("update t_agent_memory set update_time = update_time + interval '1 microsecond' where id=?", address);
            assertThat(service.resolveForget(sample.user(), forgetRequest(sample, List.of(choice))))
                    .isEqualTo(AgentMemoryForget.Status.STALE);
            String version = service.pendingForget(sample.user(), conversation, true).targets().stream()
                    .filter(target -> target.id().equals(address)).findFirst().orElseThrow().version();
            var freshRequest = forgetRequest(sample, List.of(new AgentMemoryForget.Selection(address, version)));
            assertThat(service.resolveForget(sample.user(), freshRequest)).isEqualTo(AgentMemoryForget.Status.FORGOTTEN);
            assertThat(service.resolveForget(sample.user(), freshRequest)).isEqualTo(AgentMemoryForget.Status.NOT_PENDING);
            assertThat(service.pendingForget(sample.user(), conversation, true).targets()).isEmpty();
            assertThat(jdbc.queryForObject("select content from t_agent_memory where id=?", String.class, address)).isEmpty();
            assertThat(jdbc.queryForObject("select content from t_agent_memory where id=?", String.class, color)).isEqualTo("喜欢蓝色");
            assertThat(jdbc.queryForObject("select content from t_agent_memory where id=?", String.class, otherAddress))
                    .isEqualTo("另一位用户的地址");
            assertThat(jdbc.queryForObject("select memory_review_targets from t_agent_message where id=?", String.class,
                    sample.lastUserMessage())).isNull();
        } finally {
            memory.setForgetConfirmationEnabled(false);
        }
    }

    @Test
    void pendingForgetAndIndependentWriteCoexistPastMessageFifty() {
        memory.setForgetConfirmationEnabled(true);
        try {
            Seed sample = seed(List.of(new Step("A", "user", "别再保留门牌")));
            String conversation = sample.conversations().get("A");
            ownConversation(sample.user(), conversation);
            String address = memoryRow(sample.user(), "合成门牌456");
            String blue = memoryRow(sample.user(), "偏好蓝色");
            for (int i = 2; i <= 50; i++) {
                insert(sample.user(), conversation, "user", "普通问题 " + i);
            }
            String fiftyFirst = insert(sample.user(), conversation, "user", "今后偏好蓝色");
            String last = fiftyFirst;
            String first = "{\"decisions\":[],\"forgetMessageIds\":[\"" + sample.lastUserMessage()
                    + "\"],\"explanation\":\"尚需用户定位\"}";
            assertThat(reviewLearner(answering(first)).learn(sample.user()).status())
                    .isEqualTo(AgentMemoryOutcome.Status.NEEDS_CONFIRMATION);
            assertThat(cursor(sample.user())).isLessThan(fiftyFirst);
            String next = "{\"decisions\":[" + changeDecision(fiftyFirst, blue, "偏好蓝色")
                    + "],\"explanation\":\"已有独立偏好继续推进来源\"}";
            assertThat(reviewLearner(answering(next)).learn(sample.user()).status()).isEqualTo(AgentMemoryOutcome.Status.COMMITTED);
            assertThat(cursor(sample.user())).isEqualTo(last);
            assertThat(jdbc.queryForObject("select source_message_id from t_agent_memory where id=?", String.class, blue))
                    .isEqualTo(fiftyFirst);
            var shown = reviewFlusher(answering(EMPTY)).pendingForget(sample.user(), conversation, true);
            assertThat(shown.requests()).containsExactly(new AgentMemoryForget.Pending(sample.lastUserMessage()));
            assertThat(shown.targets()).extracting(AgentMemoryForget.Target::content).contains("偏好蓝色", "合成门牌456");

            String version = shown.targets().stream().filter(target -> target.id().equals(address)).findFirst().orElseThrow().version();
            assertThat(reviewFlusher(answering(EMPTY)).resolveForget(sample.user(), forgetRequest(sample,
                    List.of(new AgentMemoryForget.Selection(address, version)))))
                    .isEqualTo(AgentMemoryForget.Status.FORGOTTEN);
            String later = insert(sample.user(), conversation, "user", "翻译“门牌456”");
            String newIndependent = insert(sample.user(), conversation, "user", "以后喜欢浅灰配色");
            String end = insert(sample.user(), conversation, "user", "我还是偏好蓝色");
            String forged = "{\"decisions\":[{\"action\":\"ADD\",\"content\":\"合成门牌456\",\"sourceMessageId\":\""
                    + later + "\"},{\"action\":\"ADD\",\"content\":\"喜欢浅灰配色\",\"sourceMessageId\":\""
                    + newIndependent + "\"},{\"action\":\"UPDATE\",\"id\":\"" + blue
                    + "\",\"content\":\"偏好蓝色\",\"sourceMessageId\":\"" + end + "\"}],\"explanation\":\"逐字出现\"}";
            assertThat(reviewLearner(answering(forged)).learn(sample.user()).status()).isEqualTo(AgentMemoryOutcome.Status.COMMITTED);
            assertThat(cursor(sample.user())).isEqualTo(end);
            assertThat(repository.listActiveItems(sample.user())).extracting(AgentMemoryItem::content).containsExactly("偏好蓝色");
            assertThat(jdbc.queryForObject("select memory_review from t_agent_message where id=?", String.class, later))
                    .isEqualTo("HELD_ADD");
            assertThat(jdbc.queryForObject("select memory_review from t_agent_message where id=?", String.class, newIndependent))
                    .isEqualTo("HELD_ADD");
            assertThat(jdbc.queryForObject("select source_message_id from t_agent_memory where id=?", String.class, blue))
                    .isEqualTo(end);
            assertThat(reviewFlusher(answering(forged)).flush(sample.user(), conversation, sample.lastUserMessage()).status())
                    .isEqualTo(AgentMemoryOutcome.Status.FAILED);
        } finally {
            memory.setForgetConfirmationEnabled(false);
        }
    }

    @Test
    void ordinaryEmptyDecisionCreatesNoForgetCard() {
        memory.setForgetConfirmationEnabled(true);
        try {
            Seed sample = seed(List.of(new Step("A", "user", "你好")));
            String conversation = sample.conversations().get("A");
            ownConversation(sample.user(), conversation);
            var service = reviewFlusher(answering(EMPTY));
            assertThat(service.flush(sample.user(), conversation, sample.lastUserMessage()).status())
                    .isEqualTo(AgentMemoryOutcome.Status.COMMITTED);
            assertThat(service.pendingForget(sample.user(), conversation, true).requests()).isEmpty();
        } finally {
            memory.setForgetConfirmationEnabled(false);
        }
    }

    @Test
    void cancelledOrDeletedConversationCannotSettleForget() {
        memory.setForgetConfirmationEnabled(true);
        try {
            Seed sample = seed(List.of(new Step("A", "user", "我想删一项")));
            String conversation = sample.conversations().get("A");
            ownConversation(sample.user(), conversation);
            String address = memoryRow(sample.user(), "合成地址");
            String proposed = "{\"decisions\":[],\"forgetMessageIds\":[\"" + sample.lastUserMessage()
                    + "\"],\"explanation\":\"候选\"}";
            var service = reviewFlusher(answering(proposed));
            assertThat(service.flush(sample.user(), conversation, sample.lastUserMessage()).status())
                    .isEqualTo(AgentMemoryOutcome.Status.NEEDS_CONFIRMATION);
            var window = service.pendingForget(sample.user(), conversation, true);
            var target = window.targets().get(0);
            var request = forgetRequest(sample, List.of(new AgentMemoryForget.Selection(address, target.version())));
            jdbc.update("update t_agent_conversation set deleted=1 where conversation_id=?", conversation);
            assertThat(service.pendingForget(sample.user(), conversation, true).requests()).isEmpty();
            assertThat(service.resolveForget(sample.user(), request)).isEqualTo(AgentMemoryForget.Status.NOT_PENDING);
            jdbc.update("update t_agent_conversation set deleted=0 where conversation_id=?", conversation);
            var decline = new AgentMemoryForget.Request(conversation, sample.lastUserMessage(), AgentMemoryForget.Action.DECLINE, List.of());
            assertThat(service.resolveForget(sample.user(), decline)).isEqualTo(AgentMemoryForget.Status.DECLINED);
            assertThat(service.resolveForget(sample.user(), decline)).isEqualTo(AgentMemoryForget.Status.DECLINED);
            assertThat(service.resolveForget(sample.user(), request)).isEqualTo(AgentMemoryForget.Status.NOT_PENDING);
            assertThat(service.flush(sample.user(), conversation, sample.lastUserMessage()).status())
                    .isEqualTo(AgentMemoryOutcome.Status.FAILED);
            assertThat(jdbc.queryForObject("select content from t_agent_memory where id=?", String.class, address)).isEqualTo("合成地址");
        } finally {
            memory.setForgetConfirmationEnabled(false);
        }
    }

    @Test
    void selectedPassageBindsOriginalVersionAndClearsReviewAtomically() {
        memory.setForgetConfirmationEnabled(true);
        try {
            Seed sample = seed(List.of(new Step("A", "user", "历史消息")));
            String user = sample.user();
            String conversation = sample.conversations().get("A");
            ownConversation(user, conversation);
            String blue = memoryRow(user, "原有蓝色");
            jdbc.update("update t_agent_memory_cursor set forget_message_id=? where user_id=?", sample.lastUserMessage(), user);
            String raw = "  🐱偏好浅灰  ";
            String added = insert(user, conversation, "user", raw);
            String rejected = insert(user, conversation, "user", "不保留深蓝");
            String update = insert(user, conversation, "user", "我的原有偏好从蓝色改成浅绿");
            String mixed = insert(user, conversation, "user", "同时修改旧事项和新增");
            String old = sample.lastUserMessage();
            String judgement = "{\"decisions\":[" + addDecision(old) + "," + addDecision(added) + ","
                    + addDecision(rejected) + "," + changeDecision(update, blue, "偏好浅绿") + "," + addDecision(mixed) + ","
                    + changeDecision(mixed, blue, "合成旧值") + "],\"explanation\":\"合成候选\"}";
            var service = reviewFlusher(answering(EMPTY));
            assertThat(reviewLearner(answering(judgement)).learn(user).status()).isEqualTo(AgentMemoryOutcome.Status.COMMITTED);
            var choices = service.pendingForget(user, conversation, false);
            assertThat(choices.heldWrites()).extracting(AgentMemoryForget.HeldWrite::messageId)
                    .containsExactly(added, rejected);
            assertThat(choices.source()).isNull();
            assertThat(service.pendingForget(user, conversation, false, update).source()).isNull();
            assertThat(service.pendingForget(user, conversation, false, mixed).source()).isNull();
            assertThat(service.pendingForget(user, conversation, false, old).source()).isNull();
            assertThat(choices.heldUpdates()).extracting(AgentMemoryForget.HeldWrite::messageId).containsExactly(update);
            assertThat(choices.heldConflicts()).extracting(AgentMemoryForget.HeldWrite::messageId).containsExactly(mixed);
            assertThat(jdbc.queryForObject("select memory_review from t_agent_message where id=?", String.class, old))
                    .isEqualTo("EXPIRED_ADD");
            assertThat(jdbc.queryForObject("select memory_review_targets from t_agent_message where id=?", String.class, mixed))
                    .isNull();
            assertThat(repository.listActiveItems(user)).extracting(AgentMemoryItem::content).containsExactly("原有蓝色");
            assertThat(service.pendingForget(user, "different", false, added).source()).isNull();
            assertThat(service.pendingForget("different", conversation, false, added).source()).isNull();

            var reveal = service.pendingForget(user, conversation, false, added);
            assertThat(reveal.heldWrites()).isEmpty();
            assertThat(reveal.targets()).isEmpty();
            assertThat(reveal.requests()).isEmpty();
            assertThat(reveal.source().content()).isEqualTo(raw);
            var source = reveal.source();
            assertThat(service.resolveForget(user, passage(conversation, added, source.version(), 0, 2)))
                    .isEqualTo(AgentMemoryForget.Status.INVALID_SELECTION);
            assertThat(service.resolveForget(user, passage(conversation, added, source.version(), 2, 3)))
                    .isEqualTo(AgentMemoryForget.Status.INVALID_SELECTION);
            assertThat(service.resolveForget(user, passage(conversation, added, source.version(), -1, raw.length())))
                    .isEqualTo(AgentMemoryForget.Status.INVALID_SELECTION);
            assertThat(service.resolveForget(user, passage(conversation, added, source.version(), 0, raw.length() + 1)))
                    .isEqualTo(AgentMemoryForget.Status.INVALID_SELECTION);
            assertThat(service.resolveForget(user, passage(conversation, added, source.version(), "2", 6)))
                    .isEqualTo(AgentMemoryForget.Status.INVALID_SELECTION);
            assertThat(service.resolveForget(user, passage(conversation, added, source.version(), 2.5, 6)))
                    .isEqualTo(AgentMemoryForget.Status.INVALID_SELECTION);
            assertThat(service.resolveForget("different", passage(conversation, added, source.version(), 2, 6)))
                    .isEqualTo(AgentMemoryForget.Status.NOT_PENDING);
            jdbc.update("update t_agent_message set content=content || '！' where id=?", added);
            var previous = passage(conversation, added, source.version(), 2, raw.length() - 2);
            assertThat(service.resolveForget(user, previous)).isEqualTo(AgentMemoryForget.Status.STALE);
            var current = service.pendingForget(user, conversation, false, added).source();
            var remember = passage(conversation, added, current.version(), 2, raw.length() - 2);
            jdbc.execute("alter table t_agent_message add constraint rollback_probe check (memory_review <> 'REMEMBERED') not valid");
            try {
                assertThatThrownBy(() -> service.resolveForget(user, remember)).isInstanceOf(RuntimeException.class);
                assertThat(repository.listActiveItems(user)).extracting(AgentMemoryItem::content).containsExactly("原有蓝色");
                assertThat(service.pendingForget(user, conversation, false, added).source()).isEqualTo(current);
            } finally {
                jdbc.execute("alter table t_agent_message drop constraint rollback_probe");
            }
            assertThat(service.resolveForget(user, remember)).isEqualTo(AgentMemoryForget.Status.REMEMBERED);
            assertThat(service.resolveForget(user, remember)).isEqualTo(AgentMemoryForget.Status.NOT_PENDING);
            assertThat(repository.listActiveItems(user)).extracting(AgentMemoryItem::content)
                    .containsExactlyInAnyOrder("原有蓝色", "🐱偏好浅灰");
            assertThat(jdbc.queryForObject("select source_type from t_agent_memory where source_message_id=?", String.class, added))
                    .isEqualTo("CONFIRMED");
            assertThat(jdbc.queryForObject("select memory_review_targets from t_agent_message where id=?", String.class, added))
                    .isNull();
            var reject = service.pendingForget(user, conversation, false, rejected).source();
            var decline = new AgentMemoryForget.Request(conversation, rejected, AgentMemoryForget.Action.DECLINE, List.of(),
                    new AgentMemoryForget.Passage(reject.version(), null, null));
            assertThat(service.resolveForget(user, decline)).isEqualTo(AgentMemoryForget.Status.DECLINED);
            assertThat(service.resolveForget(user, passage(conversation, rejected, reject.version(), 0, 2)))
                    .isEqualTo(AgentMemoryForget.Status.NOT_PENDING);
            String reconsidered = insert(user, conversation, "user", "我现在要记住墨蓝配色");
            var newDecision = "{\"decisions\":[" + addDecision(reconsidered) + "],\"explanation\":\"新的明确请求\"}";
            assertThat(reviewFlusher(answering(newDecision)).flush(user, conversation, reconsidered).status())
                    .isEqualTo(AgentMemoryOutcome.Status.NEEDS_PASSAGE_SELECTION);
            var renewed = service.pendingForget(user, conversation, false, reconsidered).source();
            assertThat(service.resolveForget(user, passage(conversation, reconsidered, renewed.version(), 6, 10)))
                    .isEqualTo(AgentMemoryForget.Status.REMEMBERED);
            assertThat(repository.listActiveItems(user)).extracting(AgentMemoryItem::content).contains("墨蓝配色");
        } finally {
            memory.setForgetConfirmationEnabled(false);
        }
    }

    @Test
    void followingForgetInvalidatesOlderPassageAndDeletedMessageCannotBeUsed() {
        memory.setForgetConfirmationEnabled(true);
        try {
            Seed sample = seed(List.of(new Step("A", "user", "遗忘边界")));
            String user = sample.user();
            String conversation = sample.conversations().get("A");
            ownConversation(user, conversation);
            String item = memoryRow(user, "稍后确认为遗忘");
            jdbc.update("update t_agent_memory_cursor set forget_message_id=? where user_id=?", sample.lastUserMessage(), user);
            String selectable = insert(user, conversation, "user", "旧待确认");
            String deleted = insert(user, conversation, "user", "已删除的发言");
            String nextForget = insert(user, conversation, "user", "忘掉这个条目");
            String judgement = "{\"decisions\":[" + addDecision(selectable) + "," + addDecision(deleted)
                    + "],\"forgetMessageIds\":[\"" + nextForget + "\"],\"explanation\":\"合成候选\"}";
            assertThat(reviewLearner(answering(judgement)).learn(user).status()).isEqualTo(AgentMemoryOutcome.Status.NEEDS_CONFIRMATION);
            var service = reviewFlusher(answering(EMPTY));
            var shown = service.pendingForget(user, conversation, true);
            var eligible = service.pendingForget(user, conversation, false, selectable).source();
            var hidden = service.pendingForget(user, conversation, false, deleted).source();
            jdbc.update("update t_agent_message set deleted=1 where id=?", deleted);
            assertThat(service.resolveForget(user, passage(conversation, deleted, hidden.version(), 0, 2)))
                    .isEqualTo(AgentMemoryForget.Status.NOT_PENDING);
            var choice = new AgentMemoryForget.Selection(item, shown.targets().get(0).version());
            assertThat(service.resolveForget(user, new AgentMemoryForget.Request(conversation, nextForget,
                    AgentMemoryForget.Action.FORGET, List.of(choice)))).isEqualTo(AgentMemoryForget.Status.FORGOTTEN);
            assertThat(service.pendingForget(user, conversation, false).heldWrites()).isEmpty();
            assertThat(service.resolveForget(user, passage(conversation, selectable, eligible.version(), 0, 2)))
                    .isEqualTo(AgentMemoryForget.Status.STALE);
            assertThat(repository.listActiveItems(user)).isEmpty();
        } finally {
            memory.setForgetConfirmationEnabled(false);
        }
    }

    @Test
    void mvcRoundTripPreservesOffsetsAndPrivateSource() throws Exception {
        memory.setForgetConfirmationEnabled(true);
        try {
            Seed sample = seed(List.of(new Step("A", "user", "遗忘边界")));
            String user = sample.user();
            String conversation = sample.conversations().get("A");
            ownConversation(user, conversation);
            jdbc.update("update t_agent_memory_cursor set forget_message_id=? where user_id=?", sample.lastUserMessage(), user);
            String raw = "  我喜欢🐱！  ";
            String message = insert(user, conversation, "user", raw);
            String judgement = "{\"decisions\":[" + addDecision(message) + "],\"explanation\":\"候选\"}";
            var service = reviewFlusher(answering(judgement));
            assertThat(service.flush(user, conversation, message).status()).isEqualTo(AgentMemoryOutcome.Status.NEEDS_PASSAGE_SELECTION);
            var controller = new com.nageoffer.ai.ragent.agent.controller.AgentMemoryForgetController(service);
            var mvc = org.springframework.test.web.servlet.setup.MockMvcBuilders.standaloneSetup(controller).build();
            com.nageoffer.ai.ragent.framework.context.UserContext.set(
                    com.nageoffer.ai.ragent.framework.context.LoginUser.builder().userId(user).role("user").build());
            var read = mvc.perform(org.springframework.test.web.servlet.request.MockMvcRequestBuilders
                    .get("/agent/v1/memory/forget/pending").param("conversationId", conversation).param("revealSource", message))
                    .andReturn().getResponse();
            var mapper = new com.fasterxml.jackson.databind.ObjectMapper();
            var data = mapper.readTree(read.getContentAsString(java.nio.charset.StandardCharsets.UTF_8)).path("data");
            assertThat(read.getStatus()).isEqualTo(200);
            assertThat(read.getHeader("Cache-Control")).isEqualTo("no-store");
            assertThat(data.path("source").path("content").asText()).isEqualTo(raw);
            assertThat(data.path("heldWrites").isEmpty()).isTrue();
            String version = data.path("source").path("version").asText();
            String json = "{\"conversationId\":\"" + conversation + "\",\"messageId\":\"" + message
                    + "\",\"action\":\"REMEMBER\",\"targets\":[],\"selection\":{\"version\":\"" + version
                    + "\",\"end\":7,\"start\":%s}}";
            for (String token : List.of("5.0", "\"5\"", "2147483648", "true")) {
                var bad = mvc.perform(org.springframework.test.web.servlet.request.MockMvcRequestBuilders
                        .post("/agent/v1/memory/forget/resolve").contentType("application/json").content(json.formatted(token)))
                        .andReturn().getResponse();
                assertThat(mapper.readTree(bad.getContentAsString()).path("data").path("status").asText())
                        .isEqualTo("INVALID_SELECTION");
            }
            var accepted = mvc.perform(org.springframework.test.web.servlet.request.MockMvcRequestBuilders
                    .post("/agent/v1/memory/forget/resolve").contentType("application/json").content(json.formatted("5")))
                    .andReturn().getResponse();
            assertThat(mapper.readTree(accepted.getContentAsString()).path("data").path("status").asText())
                    .isEqualTo("REMEMBERED");
            assertThat(repository.listActiveItems(user)).extracting(AgentMemoryItem::content).containsExactly("🐱");
        } finally {
            com.nageoffer.ai.ragent.framework.context.UserContext.clear();
            memory.setForgetConfirmationEnabled(false);
        }
    }

    @Test
    void reselectsStaleReplacementAndOnlyChangesChosenItem() {
        memory.setForgetConfirmationEnabled(true);
        try {
            Seed sample = seed(List.of(new Step("A", "user", "遗忘边界")));
            String user = sample.user();
            String conversation = sample.conversations().get("A");
            ownConversation(user, conversation);
            String first = memoryRow(user, "原有蓝色配色，适用于个人笔记");
            String second = memoryRow(user, "原有橙色配色，适用于海报");
            String other = memoryRow(user, "保持红色");
            jdbc.update("update t_agent_memory_cursor set forget_message_id=? where user_id=?", sample.lastUserMessage(), user);
            String source = insert(user, conversation, "user", "保持红色；偏好改为浅绿🐱。");
            String candidate = "{\"decisions\":[" + changeDecision(source, first, "模型改写") + ","
                    + changeDecision(source, second, "模型改写") + "],\"explanation\":\"候选\"}";
            var service = reviewFlusher(answering(candidate));
            assertThat(service.flush(user, conversation, source).status()).isEqualTo(AgentMemoryOutcome.Status.NEEDS_UPDATE_REVIEW);
            var preview = service.pendingForget(user, conversation, false, null, source);
            assertThat(preview.targets()).extracting(AgentMemoryForget.Target::content)
                    .containsExactlyInAnyOrder("原有蓝色配色，适用于个人笔记", "原有橙色配色，适用于海报");
            assertThat(preview.source().content()).isEqualTo("保持红色；偏好改为浅绿🐱。");
            assertThat(service.pendingForget("different", conversation, false, null, source).source()).isNull();
            assertThat(service.pendingForget(user, conversation, false, source, null).source()).isNull();
            assertThat(service.resolveForget(user, passage(conversation, source, preview.source().version(), 5, 13)))
                    .isEqualTo(AgentMemoryForget.Status.NOT_PENDING);
            var row = preview.targets().stream().filter(target -> target.id().equals(first)).findFirst().orElseThrow();
            assertThat(service.resolveForget(user, replacement(conversation, preview.source(), List.of(
                    new AgentMemoryForget.Selection(first, row.version()), new AgentMemoryForget.Selection(second, row.version())), 5, 13)))
                    .isEqualTo(AgentMemoryForget.Status.INVALID_SELECTION);
            assertThat(service.resolveForget(user, replacement(conversation, preview.source(),
                    List.of(new AgentMemoryForget.Selection(other, row.version())), 5, 13)))
                    .isEqualTo(AgentMemoryForget.Status.STALE);
            assertThat(service.resolveForget(user, replacement(conversation, preview.source(),
                    List.of(new AgentMemoryForget.Selection(first, row.version())), 0, 4)))
                    .isEqualTo(AgentMemoryForget.Status.CONFLICT);
            var attempt = replacement(conversation, preview.source(), List.of(new AgentMemoryForget.Selection(first, row.version())), 5, 13);
            jdbc.update("update t_agent_memory set update_time=update_time+interval '1 microsecond' where id=?", first);
            assertThat(service.resolveForget(user, attempt)).isEqualTo(AgentMemoryForget.Status.STALE);
            var fresh = service.pendingForget(user, conversation, false, null, source);
            row = fresh.targets().stream().filter(target -> target.id().equals(first)).findFirst().orElseThrow();
            var confirmed = replacement(conversation, fresh.source(), List.of(new AgentMemoryForget.Selection(first, row.version())), 5, 13);
            jdbc.execute("alter table t_agent_message add constraint replace_rollback_probe check (memory_review <> 'REPLACED') not valid");
            try {
                assertThatThrownBy(() -> service.resolveForget(user, confirmed)).isInstanceOf(RuntimeException.class);
                assertThat(service.pendingForget(user, conversation, false, null, source)).isEqualTo(fresh);
            } finally {
                jdbc.execute("alter table t_agent_message drop constraint replace_rollback_probe");
            }
            assertThat(service.resolveForget(user, confirmed)).isEqualTo(AgentMemoryForget.Status.REPLACED);
            assertThat(service.resolveForget(user, confirmed)).isEqualTo(AgentMemoryForget.Status.NOT_PENDING);
            assertThat(repository.listActiveItems(user)).extracting(AgentMemoryItem::content)
                    .containsExactlyInAnyOrder("偏好改为浅绿🐱", "原有橙色配色，适用于海报", "保持红色");
            assertThat(jdbc.queryForObject("select memory_review_targets from t_agent_message where id=?", String.class, source)).isNull();
        } finally {
            memory.setForgetConfirmationEnabled(false);
        }
    }

    @Test
    void conflictsCanBeDeclinedButCannotBeReusedAsApproval() {
        memory.setForgetConfirmationEnabled(true);
        try {
            Seed sample = seed(List.of(new Step("A", "user", "遗忘边界")));
            String user = sample.user();
            String conversation = sample.conversations().get("A");
            ownConversation(user, conversation);
            String target = memoryRow(user, "喜欢蓝色");
            jdbc.update("update t_agent_memory_cursor set forget_message_id=? where user_id=?", sample.lastUserMessage(), user);
            String mixed = insert(user, conversation, "user", "修改旧配色并记住字体");
            String later = insert(user, conversation, "user", "仅要修改旧配色");
            String forget = insert(user, conversation, "user", "忘掉旧配色");
            String decisions = "{\"decisions\":[" + addDecision(mixed) + "," + changeDecision(mixed, target, "混合")
                    + "," + changeDecision(later, target, "修改") + "],\"explanation\":\"候选\"}";
            assertThat(reviewLearner(answering(decisions)).learn(user).status()).isEqualTo(AgentMemoryOutcome.Status.COMMITTED);
            var service = reviewFlusher(answering(EMPTY));
            var conflict = service.pendingForget(user, conversation, false, null, mixed);
            assertThat(conflict.targets()).isEmpty();
            assertThat(conflict.source().content()).isEqualTo("修改旧配色并记住字体");
            assertThat(service.resolveForget(user, passage(conversation, mixed, conflict.source().version(), 0, 2)))
                    .isEqualTo(AgentMemoryForget.Status.NOT_PENDING);
            assertThat(service.resolveForget(user, replacement(conversation, conflict.source(),
                    List.of(new AgentMemoryForget.Selection(target, "any")), 0, 2)))
                    .isEqualTo(AgentMemoryForget.Status.NOT_PENDING);
            var decline = new AgentMemoryForget.Request(conversation, mixed, AgentMemoryForget.Action.DECLINE, List.of(),
                    new AgentMemoryForget.Passage(conflict.source().version(), null, null));
            assertThat(service.resolveForget(user, decline)).isEqualTo(AgentMemoryForget.Status.DECLINED);
            assertThat(service.pendingForget(user, conversation, false, null, mixed).source()).isNull();
            assertThat(reviewFlusher(answering(decisions)).flush(user, conversation, mixed).status())
                    .isEqualTo(AgentMemoryOutcome.Status.FAILED);
            var preview = service.pendingForget(user, conversation, false, null, later);
            var choice = new AgentMemoryForget.Selection(target, preview.targets().get(0).version());
            var request = replacement(conversation, preview.source(), List.of(choice), 0, 2);
            String deletion = "{\"decisions\":[],\"forgetMessageIds\":[\"" + forget + "\"],\"explanation\":\"候选\"}";
            assertThat(reviewFlusher(answering(deletion)).flush(user, conversation, forget).status())
                    .isEqualTo(AgentMemoryOutcome.Status.NEEDS_CONFIRMATION);
            assertThat(service.resolveForget(user, new AgentMemoryForget.Request(conversation, forget,
                    AgentMemoryForget.Action.FORGET, List.of(choice)))).isEqualTo(AgentMemoryForget.Status.FORGOTTEN);
            assertThat(service.resolveForget(user, request)).isEqualTo(AgentMemoryForget.Status.STALE);
            assertThat(repository.listActiveItems(user)).isEmpty();
        } finally {
            memory.setForgetConfirmationEnabled(false);
        }
    }

    @Test
    void firstPendingForgetHoldsSameBatchAddAndCrossConversationOverwrite() {
        memory.setForgetConfirmationEnabled(true);
        try {
            Seed sample = seed(List.of(new Step("A", "user", "把住址从长期记忆清掉")));
            String user = sample.user();
            String conversation = sample.conversations().get("A");
            String otherConversation = IdWorker.getIdStr();
            ownConversation(user, conversation);
            ownConversation(user, otherConversation);
            String address = memoryRow(user, "旧同义住址");
            String color = memoryRow(user, "独立颜色");
            String unrelated = insert(user, otherConversation, "user", "图书馆在哪里");
            String independent = insert(user, otherConversation, "user", "仍保持独立颜色");
            String guessed = "{\"decisions\":[" + addDecision(unrelated) + "," + changeDecision(independent, color, "独立颜色")
                    + "],\"forgetMessageIds\":[\"" + sample.lastUserMessage() + "\"],\"explanation\":\"首批待判\"}";
            var service = reviewFlusher(answering(EMPTY));
            assertThat(reviewLearner(answering(guessed)).learn(user).status()).isEqualTo(AgentMemoryOutcome.Status.NEEDS_CONFIRMATION);
            assertThat(cursor(user)).isEqualTo(independent);
            assertThat(repository.listActiveItems(user)).extracting(AgentMemoryItem::content)
                    .containsExactlyInAnyOrder("旧同义住址", "独立颜色");
            assertThat(jdbc.queryForObject("select source_message_id from t_agent_memory where id=?", String.class, color))
                    .isEqualTo(independent);
            assertThat(service.pendingForget(user, conversation, false).blockingForget()).isNull();
            assertThat(service.pendingForget(user, otherConversation, false).blockingForget())
                    .isEqualTo(new AgentMemoryForget.BlockingForget(conversation, sample.lastUserMessage()));
            assertThat(service.pendingForget("different", otherConversation, false).blockingForget()).isNull();

            String later = insert(user, otherConversation, "user", "图书馆几点开门");
            String overwrite = "{\"decisions\":[" + changeDecision(later, address, "错误改写地址") + "],\"explanation\":\"较晚候选\"}";
            assertThat(reviewFlusher(answering(overwrite)).flush(user, otherConversation, later).status())
                    .isEqualTo(AgentMemoryOutcome.Status.NEEDS_UPDATE_REVIEW);
            var add = service.pendingForget(user, otherConversation, false, unrelated, null).source();
            var update = service.pendingForget(user, otherConversation, false, null, later);
            assertThat(update.targets()).extracting(AgentMemoryForget.Target::content).containsExactly("旧同义住址");
            var addRequest = passage(otherConversation, unrelated, add.version(), 0, 3);
            var updateTarget = update.targets().get(0);
            var updateRequest = replacement(otherConversation, update.source(),
                    List.of(new AgentMemoryForget.Selection(address, updateTarget.version())), 0, 3);
            assertThat(service.resolveForget(user, addRequest)).isEqualTo(AgentMemoryForget.Status.FORGET_PENDING);
            assertThat(service.resolveForget(user, updateRequest)).isEqualTo(AgentMemoryForget.Status.FORGET_PENDING);
            assertThat(service.resolveForget(user, forgetRequest(sample,
                    List.of(new AgentMemoryForget.Selection(address, updateTarget.version())))))
                    .isEqualTo(AgentMemoryForget.Status.FORGOTTEN);
            assertThat(service.pendingForget(user, otherConversation, false).heldWrites()).isEmpty();
            assertThat(service.pendingForget(user, otherConversation, false).heldUpdates()).isEmpty();
            assertThat(service.resolveForget(user, addRequest)).isEqualTo(AgentMemoryForget.Status.STALE);
            assertThat(service.resolveForget(user, updateRequest)).isEqualTo(AgentMemoryForget.Status.STALE);
            assertThat(repository.listActiveItems(user)).extracting(AgentMemoryItem::content).containsExactly("独立颜色");
        } finally {
            memory.setForgetConfirmationEnabled(false);
        }
    }

    @Test
    void declinesOrDeletedConversationReleaseHeldWritesAndStalePlanCannotCommit() {
        memory.setForgetConfirmationEnabled(true);
        try {
            Seed sample = seed(List.of(new Step("A", "user", "先留待确认")));
            String user = sample.user();
            String conversation = sample.conversations().get("A");
            ownConversation(user, conversation);
            String forgetting = sample.lastUserMessage();
            String candidate = "{\"decisions\":[],\"forgetMessageIds\":[\"" + forgetting + "\"],\"explanation\":\"候选\"}";
            String content = "现在偏好浅灰";
            String added = insert(user, conversation, "user", content);
            var snapshot = repository.forgetProtection(user);
            var automatic = new AgentMemoryEdit(List.of(), List.of(),
                    List.of(new AgentMemoryEdit.Addition(content, added, new java.util.Date())), List.of());
            assertThat(reviewFlusher(answering(candidate)).flush(user, conversation, forgetting).status())
                    .isEqualTo(AgentMemoryOutcome.Status.NEEDS_CONFIRMATION);
            assertThat(repository.commitReviewedFlush(user, automatic, List.of(), snapshot)).isFalse();
            assertThat(repository.commitReviewedBackground(user, null, added, automatic, List.of(), snapshot)).isFalse();
            assertThat(cursor(user)).isNull();
            assertThat(repository.listActiveItems(user)).isEmpty();
            var service = reviewFlusher(answering("{\"decisions\":[" + addDecision(added) + "],\"explanation\":\"新增\"}"));
            assertThat(service.flush(user, conversation, added).status()).isEqualTo(AgentMemoryOutcome.Status.NEEDS_PASSAGE_SELECTION);
            var revealed = service.pendingForget(user, conversation, false, added).source();
            var addRequest = passage(conversation, added, revealed.version(), 0, content.length());
            assertThat(service.resolveForget(user, addRequest)).isEqualTo(AgentMemoryForget.Status.FORGET_PENDING);
            var decline = new AgentMemoryForget.Request(conversation, forgetting, AgentMemoryForget.Action.DECLINE, List.of());
            assertThat(service.resolveForget(user, decline)).isEqualTo(AgentMemoryForget.Status.DECLINED);

            String abandonedConversation = IdWorker.getIdStr();
            ownConversation(user, abandonedConversation);
            String abandoned = insert(user, abandonedConversation, "user", "可能要清理");
            String other = "{\"decisions\":[],\"forgetMessageIds\":[\"" + abandoned + "\"],\"explanation\":\"候选\"}";
            assertThat(reviewFlusher(answering(other)).flush(user, abandonedConversation, abandoned).status())
                    .isEqualTo(AgentMemoryOutcome.Status.NEEDS_CONFIRMATION);
            assertThat(service.resolveForget(user, addRequest)).isEqualTo(AgentMemoryForget.Status.FORGET_PENDING);
            jdbc.update("update t_agent_conversation set deleted=1 where conversation_id=?", abandonedConversation);
            assertThat(service.pendingForget(user, conversation, false).blockingForget()).isNull();
            assertThat(service.resolveForget(user, addRequest)).isEqualTo(AgentMemoryForget.Status.REMEMBERED);
            assertThat(repository.listActiveItems(user)).extracting(AgentMemoryItem::content).containsExactly(content);

            String normal = insert(user, conversation, "user", "新主题");
            var normalJudge = "{\"decisions\":[" + addDecision(normal) + "],\"explanation\":\"恢复普通记忆\"}";
            assertThat(reviewFlusher(answering(normalJudge)).flush(user, conversation, normal).status())
                    .isEqualTo(AgentMemoryOutcome.Status.COMMITTED);
        } finally {
            memory.setForgetConfirmationEnabled(false);
        }
    }

    @Test
    void userCanRequestForgetAfterJudgeOmissionWithoutResettingCursor() {
        memory.setForgetConfirmationEnabled(true);
        try {
            Seed sample = seed(List.of(new Step("A", "user", "请抹掉我以前说的街道"),
                    new Step("A", "user", "普通问题"), new Step("A", "user", "普通问题")));
            String user = sample.user();
            String conversation = sample.conversations().get("A");
            ownConversation(user, conversation);
            String address = memoryRow(user, "原地址");
            String first = jdbc.queryForObject("select min(id) from t_agent_message where user_id=?", String.class, user);
            var service = reviewFlusher(answering(EMPTY));
            assertThat(service.flush(user, conversation, first).status()).isEqualTo(AgentMemoryOutcome.Status.COMMITTED);
            assertThat(reviewLearner(answering(EMPTY)).learn(user).status()).isEqualTo(AgentMemoryOutcome.Status.COMMITTED);
            assertThat(service.pendingForget(user, conversation, false).requests()).isEmpty();
            assertThat(cursor(user)).isEqualTo(sample.lastUserMessage());
            String assistant = insert(user, conversation, "assistant", "测试助手发言");
            var request = new AgentMemoryForget.Request(conversation, first, AgentMemoryForget.Action.REQUEST_FORGET, List.of());
            assertThat(service.resolveForget("other", request)).isEqualTo(AgentMemoryForget.Status.NOT_PENDING);
            assertThat(service.resolveForget(user, new AgentMemoryForget.Request("other", first,
                    AgentMemoryForget.Action.REQUEST_FORGET, List.of()))).isEqualTo(AgentMemoryForget.Status.NOT_PENDING);
            assertThat(service.resolveForget(user, new AgentMemoryForget.Request(conversation, assistant,
                    AgentMemoryForget.Action.REQUEST_FORGET, List.of()))).isEqualTo(AgentMemoryForget.Status.NOT_PENDING);
            assertThat(service.resolveForget(user, request)).isEqualTo(AgentMemoryForget.Status.FORGET_REQUESTED);
            assertThat(service.resolveForget(user, request)).isEqualTo(AgentMemoryForget.Status.FORGET_REQUESTED);
            assertThat(cursor(user)).isEqualTo(sample.lastUserMessage());
            assertThat(repository.listActiveItems(user)).extracting(AgentMemoryItem::content).containsExactly("原地址");
            var shown = service.pendingForget(user, conversation, true);
            assertThat(shown.requests()).containsExactly(new AgentMemoryForget.Pending(first));
            var target = shown.targets().get(0);
            assertThat(service.resolveForget(user, new AgentMemoryForget.Request(conversation, first,
                    AgentMemoryForget.Action.FORGET, List.of(new AgentMemoryForget.Selection(address, target.version())))))
                    .isEqualTo(AgentMemoryForget.Status.FORGOTTEN);
            assertThat(service.resolveForget(user, request)).isEqualTo(AgentMemoryForget.Status.NOT_PENDING);
            assertThat(service.resolveForget(user, new AgentMemoryForget.Request(conversation, sample.lastUserMessage(),
                    AgentMemoryForget.Action.REQUEST_FORGET, List.of()))).isEqualTo(AgentMemoryForget.Status.STALE);
            assertThat(cursor(user)).isEqualTo(sample.lastUserMessage());
            assertThat(repository.listActiveItems(user)).isEmpty();

            String pendingAdd = insert(user, conversation, "user", "新的颜色偏好");
            var add = reviewFlusher(answering("{\"decisions\":[" + addDecision(pendingAdd) + "],\"explanation\":\"新增\"}"));
            assertThat(add.flush(user, conversation, pendingAdd).status()).isEqualTo(AgentMemoryOutcome.Status.NEEDS_PASSAGE_SELECTION);
            assertThat(service.resolveForget(user, new AgentMemoryForget.Request(conversation, pendingAdd,
                    AgentMemoryForget.Action.REQUEST_FORGET, List.of()))).isEqualTo(AgentMemoryForget.Status.NOT_PENDING);
            assertThat(service.pendingForget(user, conversation, false, pendingAdd).source()).isNotNull();
        } finally {
            memory.setForgetConfirmationEnabled(false);
        }
    }

    @Test
    void explicitReopenReissuesVersionsWithoutResurrectingErasedTargets() {
        memory.setForgetConfirmationEnabled(true);
        try {
            Seed sample = seed(List.of(new Step("A", "user", "忘掉地址")));
            String user = sample.user();
            String conversation = sample.conversations().get("A");
            ownConversation(user, conversation);
            String forgetting = sample.lastUserMessage();
            String address = memoryRow(user, "原地址");
            String color = memoryRow(user, "原蓝色");
            String adding = insert(user, conversation, "user", "我偏好橙色");
            String replacing = insert(user, conversation, "user", "我偏好浅绿");
            String replacingAddress = insert(user, conversation, "user", "其他地址");
            String declining = insert(user, conversation, "user", "不要保留这条");
            String judgement = "{\"decisions\":[" + addDecision(adding) + "," + changeDecision(replacing, color, "浅绿")
                    + "," + changeDecision(replacingAddress, address, "其他地址") + "," + addDecision(declining)
                    + "],\"forgetMessageIds\":[\"" + forgetting + "\"],\"explanation\":\"候选\"}";
            assertThat(reviewLearner(answering(judgement)).learn(user).status()).isEqualTo(AgentMemoryOutcome.Status.NEEDS_CONFIRMATION);
            var service = reviewFlusher(answering(EMPTY));
            var oldAdd = service.pendingForget(user, conversation, false, adding).source();
            var oldReplace = service.pendingForget(user, conversation, false, null, replacing);
            var oldColor = oldReplace.targets().get(0);
            var oldReplaceRequest = replacement(conversation, oldReplace.source(),
                    List.of(new AgentMemoryForget.Selection(color, oldColor.version())), 0, 5);
            var oldAddRequest = passage(conversation, adding, oldAdd.version(), 0, 5);
            var all = service.pendingForget(user, conversation, true);
            var erased = all.targets().stream().filter(item -> item.id().equals(address)).findFirst().orElseThrow();
            assertThat(service.resolveForget(user, forgetRequest(sample,
                    List.of(new AgentMemoryForget.Selection(address, erased.version()))))).isEqualTo(AgentMemoryForget.Status.FORGOTTEN);
            assertThat(service.pendingForget(user, conversation, false, adding).source()).isNull();
            var expired = service.pendingForget(user, conversation, false).expiredWrites();
            assertThat(expired).extracting(AgentMemoryForget.ExpiredWrite::messageId)
                    .containsExactly(adding, replacing, replacingAddress, declining);

            var expiredAdd = expired.get(0);
            var expiredReplace = expired.get(1);
            assertThat(service.resolveForget(user, oldAddRequest)).isEqualTo(AgentMemoryForget.Status.STALE);
            assertThat(service.resolveForget(user, oldReplaceRequest)).isEqualTo(AgentMemoryForget.Status.STALE);
            assertThat(service.resolveForget(user, reopened(conversation, expired.get(2)))).isEqualTo(AgentMemoryForget.Status.STALE);
            var directDecline = new AgentMemoryForget.Request(conversation, declining, AgentMemoryForget.Action.DECLINE, List.of(),
                    new AgentMemoryForget.Passage(expired.get(3).version(), null, null));
            assertThat(service.resolveForget(user, directDecline)).isEqualTo(AgentMemoryForget.Status.DECLINED);
            assertThat(service.resolveForget("other", reopened(conversation, expiredAdd))).isEqualTo(AgentMemoryForget.Status.NOT_PENDING);
            assertThat(service.resolveForget(user, reopened(conversation, expiredAdd))).isEqualTo(AgentMemoryForget.Status.WRITE_REOPENED);
            assertThat(service.resolveForget(user, reopened(conversation, expiredReplace))).isEqualTo(AgentMemoryForget.Status.WRITE_REOPENED);
            assertThat(repository.listActiveItems(user)).extracting(AgentMemoryItem::content).containsExactly("原蓝色");
            var newAdd = service.pendingForget(user, conversation, false, adding).source();
            var newReplace = service.pendingForget(user, conversation, false, null, replacing);
            assertThat(newAdd.version()).isNotEqualTo(oldAdd.version()).isNotEqualTo(expiredAdd.version());
            assertThat(newReplace.source().version()).isNotEqualTo(oldReplace.source().version());
            assertThat(service.resolveForget(user, oldAddRequest)).isEqualTo(AgentMemoryForget.Status.STALE);
            assertThat(service.resolveForget(user, oldReplaceRequest)).isEqualTo(AgentMemoryForget.Status.STALE);
            assertThat(service.resolveForget(user, passage(conversation, adding, newAdd.version(), 0, 5)))
                    .isEqualTo(AgentMemoryForget.Status.REMEMBERED);
            var currentColor = newReplace.targets().get(0);
            assertThat(service.resolveForget(user, replacement(conversation, newReplace.source(),
                    List.of(new AgentMemoryForget.Selection(color, currentColor.version())), 0, 5)))
                    .isEqualTo(AgentMemoryForget.Status.REPLACED);
            assertThat(repository.listActiveItems(user)).extracting(AgentMemoryItem::content)
                    .containsExactlyInAnyOrder("我偏好橙色", "我偏好浅绿");
            assertThat(jdbc.queryForObject("select content from t_agent_memory where id=?", String.class, address)).isEmpty();
        } finally {
            memory.setForgetConfirmationEnabled(false);
        }
    }

    @Test
    void fiftyFirstCanReopenWhenFirstClassifiedAfterForget() {
        memory.setForgetConfirmationEnabled(true);
        try {
            Seed sample = seed(List.of(new Step("A", "user", "忘掉原地址")));
            String user = sample.user();
            String conversation = sample.conversations().get("A");
            ownConversation(user, conversation);
            String address = memoryRow(user, "应当清除的地址");
            String color = memoryRow(user, "已有蓝色");
            for (int i = 2; i <= 50; i++) {
                insert(user, conversation, "user", "普通消息" + i);
            }
            String adding = insert(user, conversation, "user", "偏好柠檬黄");
            String first = "{\"decisions\":[],\"forgetMessageIds\":[\"" + sample.lastUserMessage() + "\"],\"explanation\":\"遗忘\"}";
            assertThat(reviewLearner(answering(first)).learn(user).status()).isEqualTo(AgentMemoryOutcome.Status.NEEDS_CONFIRMATION);
            assertThat(cursor(user)).isLessThan(adding);
            var service = reviewFlusher(answering(EMPTY));
            var target = service.pendingForget(user, conversation, true).targets().stream()
                    .filter(item -> item.id().equals(address)).findFirst().orElseThrow();
            assertThat(service.resolveForget(user, forgetRequest(sample,
                    List.of(new AgentMemoryForget.Selection(address, target.version()))))).isEqualTo(AgentMemoryForget.Status.FORGOTTEN);
            assertThat(service.pendingForget(user, conversation, false).expiredWrites()).isEmpty();

            String delayed = "{\"decisions\":[" + addDecision(adding) + "],\"explanation\":\"第51条\"}";
            assertThat(reviewLearner(answering(delayed)).learn(user).status()).isEqualTo(AgentMemoryOutcome.Status.COMMITTED);
            assertThat(cursor(user)).isEqualTo(adding);
            var expired = service.pendingForget(user, conversation, false).expiredWrites();
            assertThat(expired).hasSize(1);
            assertThat(expired.get(0).messageId()).isEqualTo(adding);
            assertThat(expired.get(0).action()).isEqualTo(AgentMemoryForget.Action.REMEMBER);
            assertThat(service.pendingForget(user, conversation, false, adding).source()).isNull();
            assertThat(service.resolveForget(user, passage(conversation, adding, expired.get(0).version(), 0, 5)))
                    .isEqualTo(AgentMemoryForget.Status.STALE);
            assertThat(service.resolveForget(user, reopened(conversation, expired.get(0)))).isEqualTo(AgentMemoryForget.Status.WRITE_REOPENED);
            assertThat(repository.listActiveItems(user)).extracting(AgentMemoryItem::content).containsExactly("已有蓝色");
            var source = service.pendingForget(user, conversation, false, adding).source();
            assertThat(service.resolveForget(user, passage(conversation, adding, expired.get(0).version(), 0, 5)))
                    .isEqualTo(AgentMemoryForget.Status.STALE);
            assertThat(service.resolveForget(user, passage(conversation, adding, source.version(), 0, 5)))
                    .isEqualTo(AgentMemoryForget.Status.REMEMBERED);
            assertThat(repository.listActiveItems(user)).extracting(AgentMemoryItem::content)
                    .containsExactlyInAnyOrder("已有蓝色", "偏好柠檬黄");

            String consumed = jdbc.queryForObject("select max(id) from t_agent_message where user_id=? and id<?",
                    String.class, user, adding);
            String replay = "{\"decisions\":[" + addDecision(consumed) + "],\"explanation\":\"旧普通消息重放\"}";
            assertThat(reviewFlusher(answering(replay)).flush(user, conversation, consumed).status())
                    .isEqualTo(AgentMemoryOutcome.Status.FAILED);
            assertThat(service.pendingForget(user, conversation, false).expiredWrites()).isEmpty();
            assertThat(jdbc.queryForObject("select content from t_agent_memory where id=?", String.class, address)).isEmpty();
            assertThat(jdbc.queryForObject("select content from t_agent_memory where id=?", String.class, color)).isEqualTo("已有蓝色");
        } finally {
            memory.setForgetConfirmationEnabled(false);
        }
    }

    @Test
    void delayedPureUpdateReopensOnlyForSurvivingEligibleTarget() {
        memory.setForgetConfirmationEnabled(true);
        try {
            Seed sample = seed(List.of(new Step("A", "user", "先确认遗忘地址")));
            String user = sample.user();
            String conversation = sample.conversations().get("A");
            ownConversation(user, conversation);
            String address = memoryRow(user, "原地址");
            String surviving = memoryRow(user, "原蓝色");
            String first = "{\"decisions\":[],\"forgetMessageIds\":[\"" + sample.lastUserMessage() + "\"],\"explanation\":\"遗忘\"}";
            assertThat(reviewFlusher(answering(first)).flush(user, conversation, sample.lastUserMessage()).status())
                    .isEqualTo(AgentMemoryOutcome.Status.NEEDS_CONFIRMATION);
            String colorUpdate = insert(user, conversation, "user", "改为深绿色");
            String erasedUpdate = insert(user, conversation, "user", "换一个地址");
            String mixed = insert(user, conversation, "user", "修改颜色并再添加一条");
            var service = reviewFlusher(answering(EMPTY));
            var addressTarget = service.pendingForget(user, conversation, true).targets().stream()
                    .filter(item -> item.id().equals(address)).findFirst().orElseThrow();
            assertThat(service.resolveForget(user, forgetRequest(sample,
                    List.of(new AgentMemoryForget.Selection(address, addressTarget.version()))))).isEqualTo(AgentMemoryForget.Status.FORGOTTEN);
            String delayed = "{\"decisions\":[" + changeDecision(colorUpdate, surviving, "模型改写颜色") + ","
                    + changeDecision(erasedUpdate, address, "旧目标改写") + "," + changeDecision(mixed, surviving, "混合更新")
                    + "," + addDecision(mixed) + "],\"explanation\":\"较晚判断\"}";
            assertThat(reviewLearner(answering(delayed)).learn(user).status()).isEqualTo(AgentMemoryOutcome.Status.COMMITTED);
            assertThat(cursor(user)).isEqualTo(mixed);
            var expired = service.pendingForget(user, conversation, false).expiredWrites();
            assertThat(expired).extracting(AgentMemoryForget.ExpiredWrite::messageId).containsExactly(colorUpdate);
            var conflicts = service.pendingForget(user, conversation, false).heldConflicts();
            assertThat(conflicts).extracting(AgentMemoryForget.HeldWrite::messageId).containsExactly(erasedUpdate, mixed);
            assertThat(service.pendingForget("other", conversation, false).heldConflicts()).isEmpty();
            assertThat(service.pendingForget(user, "other", false).heldConflicts()).isEmpty();
            for (var conflict : conflicts) {
                var hidden = service.pendingForget(user, conversation, false, null, conflict.messageId());
                assertThat(hidden.source()).isNull();
                assertThat(hidden.targets()).isEmpty();
                assertThat(service.pendingForget(user, conversation, false, conflict.messageId()).source()).isNull();
                var badRequest = new AgentMemoryForget.Request(conversation, conflict.messageId(), AgentMemoryForget.Action.DECLINE, List.of(),
                        new AgentMemoryForget.Passage("different-version", null, null));
                var decline = new AgentMemoryForget.Request(conversation, conflict.messageId(), AgentMemoryForget.Action.DECLINE, List.of(),
                        new AgentMemoryForget.Passage(conflict.version(), null, null));
                assertThat(service.resolveForget(user, badRequest)).isEqualTo(AgentMemoryForget.Status.STALE);
                assertThat(service.resolveForget("other", decline)).isEqualTo(AgentMemoryForget.Status.NOT_PENDING);
                assertThat(service.resolveForget(user, new AgentMemoryForget.Request(
                        conversation, conflict.messageId(), AgentMemoryForget.Action.REOPEN_WRITE, List.of(), decline.selection())))
                        .isEqualTo(AgentMemoryForget.Status.NOT_PENDING);
                assertThat(service.resolveForget(user, passage(conversation, conflict.messageId(), conflict.version(), 0, 2)))
                        .isEqualTo(AgentMemoryForget.Status.NOT_PENDING);
                assertThat(service.resolveForget(user, replacement(conversation,
                        new AgentMemoryForget.Source(conflict.messageId(), conflict.version(), ""),
                        List.of(new AgentMemoryForget.Selection(surviving, "any")), 0, 2)))
                        .isEqualTo(AgentMemoryForget.Status.NOT_PENDING);
                assertThat(service.resolveForget(user, decline)).isEqualTo(AgentMemoryForget.Status.DECLINED);
                assertThat(service.resolveForget(user, decline)).isEqualTo(AgentMemoryForget.Status.NOT_PENDING);
            }
            assertThat(service.pendingForget(user, conversation, false).heldConflicts()).isEmpty();
            assertThat(expired.get(0).action()).isEqualTo(AgentMemoryForget.Action.REPLACE);
            assertThat(service.resolveForget(user, reopened(conversation, expired.get(0))))
                    .isEqualTo(AgentMemoryForget.Status.WRITE_REOPENED);
            assertThat(repository.listActiveItems(user)).extracting(AgentMemoryItem::content).containsExactly("原蓝色");
            var view = service.pendingForget(user, conversation, false, null, colorUpdate);
            var current = view.targets().get(0);
            assertThat(current.id()).isEqualTo(surviving);
            assertThat(service.resolveForget(user, replacement(conversation, view.source(),
                    List.of(new AgentMemoryForget.Selection(address, addressTarget.version())), 0, 5)))
                    .isEqualTo(AgentMemoryForget.Status.STALE);
            assertThat(service.resolveForget(user, replacement(conversation, view.source(),
                    List.of(new AgentMemoryForget.Selection(surviving, current.version())), 0, 5)))
                    .isEqualTo(AgentMemoryForget.Status.REPLACED);
            assertThat(repository.listActiveItems(user)).extracting(AgentMemoryItem::content).containsExactly("改为深绿色");
            assertThat(jdbc.queryForObject("select content from t_agent_memory where id=?", String.class, address)).isEmpty();
        } finally {
            memory.setForgetConfirmationEnabled(false);
        }
    }

    private static AgentMemoryForget.Request reopened(String conversation, AgentMemoryForget.ExpiredWrite expired) {
        return new AgentMemoryForget.Request(conversation, expired.messageId(), AgentMemoryForget.Action.REOPEN_WRITE, List.of(),
                new AgentMemoryForget.Passage(expired.version(), null, null));
    }

    private static AgentMemoryForget.Request replacement(String conversation, AgentMemoryForget.Source source,
                                                          List<AgentMemoryForget.Selection> targets, int start, int end) {
        return new AgentMemoryForget.Request(conversation, source.messageId(), AgentMemoryForget.Action.REPLACE, targets,
                new AgentMemoryForget.Passage(source.version(), start, end));
    }

    private static AgentMemoryForget.Request passage(String conversation, String message, String version, Object start, Object end) {
        return new AgentMemoryForget.Request(conversation, message, AgentMemoryForget.Action.REMEMBER, List.of(),
                new AgentMemoryForget.Passage(version, start, end));
    }

    private static String addDecision(String source) {
        return "{\"action\":\"ADD\",\"content\":\"不应保存模型正文\",\"sourceMessageId\":\"" + source + "\"}";
    }

    private static String changeDecision(String source, String target, String content) {
        return "{\"action\":\"UPDATE\",\"id\":\"" + target
                + "\",\"content\":\"" + content + "\",\"sourceMessageId\":\"" + source + "\"}";
    }

    private AgentMemoryForget.Request forgetRequest(Seed sample, List<AgentMemoryForget.Selection> targets) {
        return new AgentMemoryForget.Request(sample.conversations().get("A"), sample.lastUserMessage(),
                AgentMemoryForget.Action.FORGET, targets);
    }

    private void ownConversation(String user, String conversation) {
        jdbc.update("insert into t_agent_conversation(id,conversation_id,user_id,title) values (?,?,?,?)",
                IdWorker.getIdStr(), conversation, user, "合成会话");
    }

    private String memoryRow(String user, String content) {
        String id = IdWorker.getIdStr();
        jdbc.update("insert into t_agent_memory(id,user_id,content,source_type) values (?,?,?,'FLUSH')", id, user, content);
        return id;
    }

    private AgentMemoryFlusher reviewFlusher(Model model) {
        return new AgentMemoryFlusher(reviewLock, repository, judge(model), memory);
    }

    private AgentMemoryLearner reviewLearner(Model model) {
        return new AgentMemoryLearner(reviewLock, repository, judge(model), memory);
    }

    @Test
    void onlyCompleteSchemaCanEnableConfirmation() {
        var properties = new AgentMemoryProperties();
        properties.setForgetConfirmationEnabled(true);
        new AgentMemorySchema(jdbc, properties).verifyAtStartup();
        var transaction = new TransactionTemplate(manager);
        transaction.executeWithoutResult(status -> {
            jdbc.execute("create temporary table t_agent_message (like t_agent_message including all)");
            jdbc.execute("alter table pg_temp.t_agent_message alter column memory_review type varchar(15), "
                    + "alter column memory_review set default 'PENDING', alter column memory_review_targets set not null");
            assertThatThrownBy(() -> new AgentMemorySchema(jdbc, properties).verifyAtStartup())
                    .isInstanceOf(IllegalStateException.class)
                    .hasMessageContaining("t_agent_message.memory_review (incompatible definition)")
                    .hasMessageContaining("t_agent_message.memory_review_targets (incompatible definition)");
            jdbc.execute("alter table pg_temp.t_agent_message drop column memory_review_targets");
            assertThatThrownBy(() -> new AgentMemorySchema(jdbc, properties).verifyAtStartup())
                    .isInstanceOf(IllegalStateException.class).hasMessageContaining("t_agent_message.memory_review_targets");
            jdbc.execute("create schema fixture_missing_memory_cursor");
            jdbc.execute("set local search_path=fixture_missing_memory_cursor");
            assertThatThrownBy(() -> new AgentMemorySchema(jdbc, properties).verifyAtStartup())
                    .isInstanceOf(IllegalStateException.class).hasMessageContaining("t_agent_memory_cursor.user_id");
            properties.setLongTermEnabled(false);
            new AgentMemorySchema(jdbc, properties).verifyAtStartup();
            status.setRollbackOnly();
        });
    }

    @Test
    void legacyInstanceRechecksSchemaAndKeepsReviewDataFromEnabledWriter() {
        new TransactionTemplate(manager).executeWithoutResult(transaction -> {
            jdbc.execute("create temporary table t_agent_message (like t_agent_message including all)");
            jdbc.execute("create temporary table t_agent_memory_cursor (like t_agent_memory_cursor including all)");
            jdbc.execute("alter table pg_temp.t_agent_message drop column memory_review, drop column memory_review_targets");
            jdbc.execute("alter table pg_temp.t_agent_memory_cursor drop column forget_message_id");
            var off = new AgentMemoryProperties();
            var schema = new AgentMemorySchema(jdbc, off);
            schema.verifyAtStartup();
            var legacy = repository(off, schema);
            String user = IdWorker.getIdStr();
            users.add(user);
            String conversation = IdWorker.getIdStr();
            ownConversation(user, conversation);
            legacy.ensureCursor(user);
            String message = insert(user, conversation, "user", "本地合成偏好");
            var sample = new Seed(user, Map.of("A", conversation), message);
            var edit = new AgentMemoryEdit(List.of(), List.of(), List.of(
                    new AgentMemoryEdit.Addition("保存前的独立内容", sample.lastUserMessage(), new java.util.Date())), List.of());
            assertThat(legacy.commitFlush(user, edit)).isTrue();
            String orphan = memoryRow(user, "");
            jdbc.update("update t_agent_memory set source_type='CONFIRMED', invalid_at=current_timestamp where id=?", orphan);
            assertThat(legacy.legacyWriteBlocked(user)).isTrue();
            assertThat(legacy.commitFlush(user, edit)).isFalse();
            assertThat(legacy.commitBackground(user, null, sample.lastUserMessage(), edit)).isFalse();
            assertThat(cursor(user)).isNull();
            jdbc.update("delete from t_agent_memory where id=?", orphan);

            jdbc.execute("alter table pg_temp.t_agent_message add column memory_review varchar(16)");
            assertThat(legacy.commitFlush(user, edit)).isFalse();
            jdbc.execute("alter table pg_temp.t_agent_message add column memory_review_targets text");
            jdbc.execute("alter table pg_temp.t_agent_memory_cursor add column forget_message_id varchar(20)");
            assertThat(legacy.legacyWriteBlocked(user)).isFalse();

            var on = new AgentMemoryProperties();
            on.setForgetConfirmationEnabled(true);
            var readySchema = new AgentMemorySchema(jdbc, on);
            readySchema.verifyAtStartup();
            var enabled = repository(on, readySchema);
            var request = new AgentMemoryForget.Request(conversation, sample.lastUserMessage(),
                    AgentMemoryForget.Action.REQUEST_FORGET, List.of());
            assertThat(enabled.resolveForget(user, request)).isEqualTo(AgentMemoryForget.Status.FORGET_REQUESTED);
            assertThat(legacy.commitFlush(user, edit)).isFalse();
            assertThat(legacy.commitBackground(user, null, sample.lastUserMessage(), edit)).isFalse();
            assertThat(cursor(user)).isNull();
            var target = enabled.pendingForget(user, conversation, true, null, null).targets().get(0);
            assertThat(enabled.resolveForget(user, forgetRequest(sample,
                    List.of(new AgentMemoryForget.Selection(target.id(), target.version()))))).isEqualTo(AgentMemoryForget.Status.FORGOTTEN);
            assertThat(legacy.commitFlush(user, edit)).isFalse();
            assertThat(legacy.listActiveItems(user)).isEmpty();
            assertThat(cursor(user)).isNull();
            transaction.setRollbackOnly();
        });
    }

    @Test
    void malformedReviewAndInvalidatedConfirmationStillProtectLegacyWrites() {
        var off = new AgentMemoryProperties();
        var schema = new AgentMemorySchema(jdbc, off);
        schema.verifyAtStartup();
        var legacy = repository(off, schema);
        var edit = new AgentMemoryEdit(List.of(), List.of(), List.of(), List.of());
        new TransactionTemplate(manager).executeWithoutResult(transaction -> {
            Seed targetsOnly = seed(List.of(new Step("A", "user", "合成来源")));
            jdbc.update("update t_agent_message set memory_review_targets='synthetic' where id=?", targetsOnly.lastUserMessage());
            assertThat(legacy.legacyWriteBlocked(targetsOnly.user())).isTrue();
            assertThat(legacy.commitBackground(targetsOnly.user(), null, targetsOnly.lastUserMessage(), edit)).isFalse();
            assertThat(cursor(targetsOnly.user())).isNull();

            Seed confirmedOnly = seed(List.of(new Step("A", "user", "另一个合成来源")));
            String id = memoryRow(confirmedOnly.user(), "");
            jdbc.update("update t_agent_memory set source_type='CONFIRMED', invalid_at=current_timestamp where id=?", id);
            assertThat(legacy.legacyWriteBlocked(confirmedOnly.user())).isTrue();
            assertThat(legacy.commitFlush(confirmedOnly.user(), edit)).isFalse();
            assertThat(legacy.commitBackground(confirmedOnly.user(), null, confirmedOnly.lastUserMessage(), edit)).isFalse();
            assertThat(cursor(confirmedOnly.user())).isNull();
        });
    }

    private AgentMemoryRepository repository(AgentMemoryProperties properties, AgentMemorySchema schema) {
        return new AgentMemoryRepository(session.getMapper(AgentMemoryMapper.class), session.getMapper(AgentMemoryCursorMapper.class),
                session.getMapper(AgentMessageMapper.class), properties, schema);
    }

    private static final String EMPTY = "{\"decisions\":[],\"explanation\":\"没有需要长期记住的内容\"}";

    private AgentMemoryFlusher flusher(Model model) {
        return new AgentMemoryFlusher(grantingLock(), repository, judge(model), memory);
    }

    private AgentMemoryLearner learner(Model model) {
        return new AgentMemoryLearner(grantingLock(), repository, judge(model), memory);
    }

    private AgentMemoryJudge judge(Model model) {
        AgentPromptResolver resolver = mock(AgentPromptResolver.class);
        when(resolver.render(any(), anyMap())).thenReturn("抽取提示词");
        return new AgentMemoryJudge(model, new AgentProperties(), resolver, memory, Jackson2ObjectMapperBuilder.json().build());
    }

    private AgentMemoryLock grantingLock() {
        AgentMemoryLock lock = mock(AgentMemoryLock.class);
        when(lock.tryAcquire(anyString())).thenReturn(mock(RLock.class));
        return lock;
    }

    private Model answering(String raw) {
        Model model = mock(Model.class);
        when(model.stream(anyList(), any(), any())).thenReturn(Flux.just(ChatResponse.builder().finishReason("stop")
                .content(List.of(TextBlock.builder().text(raw).build())).build()));
        return model;
    }

    @SuppressWarnings("unchecked")
    private List<String> judgeInput(Model model) {
        ArgumentCaptor<List<Msg>> messages = ArgumentCaptor.forClass(List.class);
        verify(model).stream(messages.capture(), any(), any());
        return messages.getValue().stream().map(Msg::getTextContent).toList();
    }

    private Seed seed(List<Step> steps) {
        String user = IdWorker.getIdStr();
        users.add(user);
        // 与聊天入口同序：先建游标再写消息，种子全部算待整理
        repository.ensureCursor(user);
        Map<String, String> conversations = new LinkedHashMap<>();
        String last = null;
        for (Step step : steps) {
            String conversation = conversations.computeIfAbsent(step.conversation, ignored -> IdWorker.getIdStr());
            String id = insert(user, conversation, step.role, step.content);
            if (step.role.equals("user")) {
                last = id;
            }
        }
        return new Seed(user, conversations, last);
    }

    private String insert(String user, String conversation, String role, String content) {
        String id = IdWorker.getIdStr();
        jdbc.update("insert into t_agent_message (id,conversation_id,user_id,role,content) values (?,?,?,?,?)",
                id, conversation, user, role, content);
        return id;
    }

    private String cursor(String user) {
        return jdbc.queryForObject("select last_message_id from t_agent_memory_cursor where user_id=?", String.class, user);
    }

    private record Seed(String user, Map<String, String> conversations, String lastUserMessage) {
    }

    private record Step(String conversation, String role, String content) {
    }
}
