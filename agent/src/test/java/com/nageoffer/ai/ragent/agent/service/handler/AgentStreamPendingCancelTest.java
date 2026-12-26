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

package com.nageoffer.ai.ragent.agent.service.handler;

import com.nageoffer.ai.ragent.agent.config.AgentProperties;
import com.nageoffer.ai.ragent.agent.config.ReActAgentProvider;
import com.nageoffer.ai.ragent.agent.memory.AgentMemoryLearner;
import com.nageoffer.ai.ragent.agent.service.AgentConversationService;
import com.nageoffer.ai.ragent.agent.service.impl.AgentChatServiceImpl;
import com.nageoffer.ai.ragent.agent.tool.AgentToolCatalog.ResolvedCatalog;
import com.nageoffer.ai.ragent.framework.context.LoginUser;
import com.nageoffer.ai.ragent.framework.context.UserContext;
import com.nageoffer.ai.ragent.framework.web.StreamTaskManager;
import com.nageoffer.ai.ragent.rag.config.RAGClassifierProperties;
import com.nageoffer.ai.ragent.rag.service.preguard.QuestionScopeGuard;
import com.nageoffer.ai.ragent.rag.service.preguard.ScopeJudgeClient;
import io.agentscope.core.ReActAgent;
import io.agentscope.core.agent.RuntimeContext;
import io.agentscope.core.event.AgentEvent;
import io.agentscope.core.message.Msg;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.redisson.api.RBucket;
import org.redisson.api.RLock;
import org.redisson.api.RedissonClient;
import org.redisson.misc.CompletableFutureWrapper;
import org.springframework.web.servlet.mvc.method.annotation.SseEmitter;
import reactor.core.publisher.Sinks;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.spy;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/**
 * 本机断连与任务登记/订阅交接的真实交错：取消意图不得丢失，也不得让上游继续运行
 */
@Timeout(20)
class AgentStreamPendingCancelTest {

    private final long origin = System.nanoTime();
    private int seq;
    private String scenario;

    private synchronized void event(String name) {
        System.out.printf("SSE136 {\"case\":\"%s\",\"seq\":%d,\"ns\":%d,\"pid\":%d,\"thread\":%d,\"event\":\"%s\"}%n",
                scenario, ++seq, System.nanoTime() - origin, ProcessHandle.current().pid(),
                Thread.currentThread().getId(), name);
    }

    @BeforeEach
    void begin(org.junit.jupiter.api.TestInfo test) {
        scenario = test.getTestMethod().orElseThrow().getName();
        event("begin");
    }

    @AfterEach
    void clear() {
        UserContext.clear();
        event("end");
    }

    private final RedissonClient redis = mock(RedissonClient.class);
    private final Map<String, Long> owners = new ConcurrentHashMap<>();
    private final Map<String, RLock> locks = new ConcurrentHashMap<>();
    private final AgentProperties properties = new AgentProperties();
    private final AgentRunGate gate = spy(new AgentRunGate(redis, properties));
    private final ReActAgent agent = mock(ReActAgent.class);
    private final StreamTaskManager tasks = spy(new StreamTaskManager(redis));
    private final AgentConversationService store = mock(AgentConversationService.class);
    private final ResolvedCatalog catalog = new ResolvedCatalog("fixture", null, List.of(), List.of(), List.of());
    private final List<String> order = new CopyOnWriteArrayList<>();
    private final CountDownLatch learned = new CountDownLatch(1);
    private final CountDownLatch cancelled = new CountDownLatch(1);
    private final CountDownLatch cancelEntered = new CountDownLatch(1);
    private final Sinks.Many<AgentEvent> sink = Sinks.many().multicast().onBackpressureBuffer();
    private String task;

    private void record(String step) {
        order.add(step);
        event(step);
    }

    private RLock lock(String key) {
        RLock lock = mock(RLock.class);
        boolean slot = key.contains("run-permit:");
        when(lock.tryLockAsync(anyLong())).thenAnswer(invocation -> {
            long owner = invocation.getArgument(0);
            boolean won = owners.putIfAbsent(key, owner) == null;
            event((slot ? "permit" : "session") + (won ? "-won" : "-busy"));
            return new CompletableFutureWrapper<>(won);
        });
        when(lock.unlockAsync(anyLong())).thenAnswer(invocation -> {
            long owner = invocation.getArgument(0);
            if (!owners.remove(key, owner)) {
                event("stale-unlock");
                throw new IllegalMonitorStateException();
            }
            record(slot ? "permit" : "session");
            return new CompletableFutureWrapper<>((Void) null);
        });
        return lock;
    }

    @BeforeEach
    void setupGate() {
        properties.setMaxConcurrentRunsPerUser(5);
        when(redis.getLock(anyString())).thenAnswer(inv -> locks.computeIfAbsent(inv.getArgument(0), this::lock));
        when(redis.getBucket(anyString())).thenReturn(mock(RBucket.class));
        UserContext.set(LoginUser.builder().userId("u").build());
    }

    private AgentChatServiceImpl service() {
        var provider = mock(ReActAgentProvider.class);
        var memory = mock(AgentMemoryLearner.class);
        when(provider.getAgent()).thenReturn(new ReActAgentProvider.ActiveAgent(agent, catalog));
        when(store.touchConversation(anyString(), anyString(), anyString())).thenReturn("title");
        when(store.addUserMessage(anyString(), anyString(), anyString())).thenReturn("m");
        when(memory.learn("u")).thenAnswer(i -> {
            record("learn");
            learned.countDown();
            return null;
        });
        doAnswer(i -> {
            task = i.getArgument(1);
            return i.callRealMethod();
        }).when(gate).acquire(anyString(), anyString(), anyString());
        doAnswer(i -> {
            record("unregister");
            return i.callRealMethod();
        }).when(tasks).unregister(anyString());
        doAnswer(i -> {
            event("local-cancel");
            cancelEntered.countDown();
            i.callRealMethod();
            event("cancel-return");
            cancelled.countDown();
            return null;
        }).when(tasks).cancel(anyString());
        doAnswer(i -> {
            record("save");
            return null;
        }).when(agent).saveAgentState("u", "c");
        doAnswer(i -> {
            record("clear");
            return null;
        }).when(agent).clearStateCache("u", "c");
        doAnswer(i -> {
            event("interrupt");
            sink.tryEmitComplete();
            return null;
        }).when(agent).interrupt("u", "c");
        when(agent.streamEvents(any(Msg.class), any(RuntimeContext.class))).thenAnswer(i -> {
            event("streamEvents");
            return sink.asFlux().doOnSubscribe(s -> event("subscribe"));
        });
        return new AgentChatServiceImpl(provider, store, tasks, gate, memory,
                new QuestionScopeGuard(new RAGClassifierProperties(), mock(ScopeJudgeClient.class)),
                mock(com.nageoffer.ai.ragent.agent.audit.AgentToolCallAuditWriter.class),
                mock(com.nageoffer.ai.ragent.agent.permission.AgentToolPermissionService.class));
    }

    private class Channel {
        final SseEmitter emitter = mock(SseEmitter.class);
        final List<Runnable> completion = new ArrayList<>();

        Channel() {
            doAnswer(i -> {
                completion.add(i.getArgument(0));
                return null;
            }).when(emitter).onCompletion(any());
        }

        void close() {
            event("completion");
            completion.forEach(Runnable::run);
        }
    }

    private static void await(CountDownLatch latch) throws InterruptedException {
        assertTrue(latch.await(5, TimeUnit.SECONDS), "timeout");
    }

    private static void awaitUnchecked(CountDownLatch latch) {
        try {
            await(latch);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new AssertionError(e);
        }
    }

    @Test
    void pendingCancelBeforeRegisterStopsBeforeUpstreamStarts() throws Exception {
        var chat = service();
        var channel = new Channel();
        doAnswer(i -> {
            assertEquals(2, owners.size());
            event("held");
            event("attempt");
            channel.close();
            await(cancelled);
            event("register");
            return i.callRealMethod();
        }).when(tasks).register(anyString(), anyString(), any());

        chat.streamChat("q", "c", channel.emitter);

        verify(tasks).cancel(task);
        // 登记时消费了待定取消，上游流既没有创建也没有订阅
        verify(agent, never()).streamEvents(any(Msg.class), any(RuntimeContext.class));
        verify(agent, never()).interrupt(anyString(), anyString());
        await(learned);
        assertEquals(0, sink.currentSubscriberCount());
        assertEquals(List.of("unregister", "save", "clear", "permit", "session", "learn"), order);
        event("subscribers-" + sink.currentSubscriberCount());
        event("owners-" + owners.size());
        assertTrue(owners.isEmpty());
        gate.acquire("u", "999", "c").run();
        assertTrue(owners.isEmpty());
        event("reentered");
    }

    @Test
    void cancelAfterRegisterCheckDuringSubscriptionInterruptsUpstream() throws Exception {
        var chat = service();
        var channel = new Channel();
        when(agent.streamEvents(any(Msg.class), any(RuntimeContext.class))).thenAnswer(i ->
                sink.asFlux().doOnSubscribe(sub -> {
                    event("subscribe-enter");
                    channel.close();
                    awaitUnchecked(cancelEntered);
                    event("subscribe-proceed");
                }));

        chat.streamChat("q", "c", channel.emitter);
        await(cancelled);
        await(learned);

        verify(tasks).cancel(task);
        // 取消落在 register 检查之后、订阅执行之中：交接时补跑中断并回收订阅
        verify(agent).interrupt("u", "c");
        assertEquals(0, sink.currentSubscriberCount());
        assertEquals(List.of("unregister", "save", "clear", "permit", "session", "learn"), order);
        event("subscribers-" + sink.currentSubscriberCount());
        event("owners-" + owners.size());
        assertTrue(owners.isEmpty());
        gate.acquire("u", "999", "c").run();
        assertTrue(owners.isEmpty());
        event("reentered");
    }
}
