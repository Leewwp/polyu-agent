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

import com.nageoffer.ai.ragent.agent.dto.AgentBlock;
import com.nageoffer.ai.ragent.agent.dto.AgentBlockSource;
import com.nageoffer.ai.ragent.agent.dto.AgentToolProgress;
import com.nageoffer.ai.ragent.agent.service.AgentConversationService;
import com.nageoffer.ai.ragent.agent.tool.AgentToolBatchMiddleware;
import com.nageoffer.ai.ragent.agent.tool.AgentToolExecutionFacts;
import com.nageoffer.ai.ragent.agent.tool.KnowledgeSearchTool;
import com.nageoffer.ai.ragent.agent.tool.AgentToolCatalog.ResolvedCatalog;
import com.nageoffer.ai.ragent.rag.service.KnowledgeSearchFacade;
import com.nageoffer.ai.ragent.rag.service.KnowledgeSearchFacade.KnowledgeSearchOutcome;
import com.nageoffer.ai.ragent.rag.service.KnowledgeSearchFacade.KnowledgeSearchSource;
import com.nageoffer.ai.ragent.framework.web.SseEmitterSender;
import com.nageoffer.ai.ragent.framework.web.StreamTaskManager;
import io.agentscope.core.ReActAgent;
import io.agentscope.core.agent.RuntimeContext;
import io.agentscope.core.event.ToolResultTextDeltaEvent;
import io.agentscope.core.message.Msg;
import io.agentscope.core.message.MsgRole;
import io.agentscope.core.message.TextBlock;
import io.agentscope.core.message.ToolResultBlock;
import io.agentscope.core.message.ToolUseBlock;
import io.agentscope.core.model.ChatResponse;
import io.agentscope.core.model.GenerateOptions;
import io.agentscope.core.model.Model;
import io.agentscope.core.model.ToolSchema;
import io.agentscope.core.permission.PermissionContextState;
import io.agentscope.core.permission.PermissionMode;
import io.agentscope.core.state.InMemoryAgentStateStore;
import io.agentscope.core.tool.ToolBase;
import io.agentscope.core.tool.ToolCallParam;
import io.agentscope.core.tool.Toolkit;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.mockito.ArgumentCaptor;
import reactor.core.publisher.Flux;
import reactor.core.publisher.Mono;

import java.time.Clock;
import java.time.Duration;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.any;
import static org.mockito.Mockito.atLeastOnce;
import static org.mockito.Mockito.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class AgentToolAttributionTest {
    static final String PAPER = "search_exam_papers", KB = "search_knowledge";

    static ToolUseBlock call(String id, String name, String q) {
        return ToolUseBlock.builder().id(id).name(name).input(Map.of("query", q))
                .content("{\"query\":\"" + q + "\"}").build();
    }

    @ParameterizedTest
    @ValueSource(strings = {"matchNormal", "matchStop", "switchNormal", "switchStop", "reusePaper", "reuseKnowledge"})
    void checkAttribution(String scenario) throws java.io.IOException {
        boolean reuse = scenario.startsWith("reuse");
        boolean switched = scenario.startsWith("switch");
        boolean stop = scenario.endsWith("Stop");
        var stopped = new java.util.concurrent.atomic.AtomicBoolean();
        String key = "fixture-" + scenario;
        Clock clock = Clock.fixed(java.time.Instant.ofEpochMilli(2037974400000L), java.time.ZoneOffset.ofHours(8));
        var facts = new AgentToolExecutionFacts("task", clock);
        var ctx = RuntimeContext.builder().userId("fixture").sessionId(scenario)
                .put(AgentToolExecutionFacts.RUNTIME_CONTEXT_KEY, facts).build();
        var sender = mock(SseEmitterSender.class);
        var svc = mock(AgentConversationService.class);
        var bridge = AgentStreamEventBridge.builder()
                .runHandle(new AgentRunHandle("task", sender, mock(StreamTaskManager.class), facts, ctx))
                .conversationService(svc).catalog(new ResolvedCatalog("kb", null, List.of(), List.of(), List.of()))
                .conversationId(scenario).userId("fixture").title("fixture").replyToMessageId("fixture")
                .clock(clock).facts(facts).build();
        when(svc.addAssistantMessage(any(), any(), any(), any(), any(), any(), any(), any())).thenReturn("saved");
        var facade = mock(KnowledgeSearchFacade.class);
        List<String> executed = new java.util.concurrent.CopyOnWriteArrayList<>();
        when(facade.searchWithSources(any(), any())).thenAnswer(inv -> {
            String q = inv.getArgument(0);
            executed.add(KB + "-" + q);
            return new KnowledgeSearchOutcome("kb-" + q, List.of(new KnowledgeSearchSource(
                    "doc-" + q, "notice-" + q, "excerpt-" + q, "url", "https://fixture.invalid/" + q)));
        });
        var kb = new KnowledgeSearchTool("kb", facade);
        Toolkit toolkit = new Toolkit();
        toolkit.registerAgentTool(kb);
        toolkit.registerAgentTool(new ToolBase(ToolBase.builder().name(PAPER).description("paper")
                .inputSchema(kb.getParameters()).readOnly(true).concurrencySafe(true)) {

            @Override
            public Mono<ToolResultBlock> callAsync(ToolCallParam param) {
                executed.add(PAPER + "-b");
                return Mono.just(ToolResultBlock.text("paper-b"));
            }
        });
        Model model = new Model() {
            int step;

            @Override
            public String getModelName() { return "fixture-synthetic"; }

            @Override
            public Flux<ChatResponse> stream(List<Msg> msgs, List<ToolSchema> tools, GenerateOptions options) {
                ++step;
                if (reuse && step <= 2) {
                    String name = step == 2 && scenario.endsWith("Paper") ? PAPER : KB;
                    return Flux.just(ChatResponse.builder().content(List.of(call(key, name, step == 1 ? "a" : "b")))
                            .finishReason("tool_calls").build());
                }
                if (step == 1) {
                    var idOnly = ToolUseBlock.builder().id(key).name(switched ? PAPER : KB).content("").build();
                    return Flux.just(ChatResponse.builder().content(List.of(idOnly)).build(),
                             ChatResponse.builder().content(List.of(call(key, KB, "a"))).finishReason("tool_calls").build());
                }
                return Flux.just(ChatResponse.builder().content(List.of(TextBlock.builder().text("finished").build())).finishReason("stop").build());
            }
        };
        try (var agent = ReActAgent.builder().name("fixture").sysPrompt("test").model(model)
                .toolkit(toolkit).stateStore(new InMemoryAgentStateStore())
                .permissionContext(PermissionContextState.builder().mode(PermissionMode.BYPASS).build())
                .middleware(new AgentToolBatchMiddleware()).maxIters(4).build()) {
            agent.streamEvents(Msg.builder().role(MsgRole.USER).name("user").textContent("test").build(), ctx)
                .doOnNext(evt -> {
                    if (stop && evt instanceof ToolResultTextDeltaEvent && stopped.compareAndSet(false, true)) {
                        bridge.finishCancelledStream();
                    }
                    if (!stopped.get()) bridge.onEvent(evt);
                }).blockLast(Duration.ofSeconds(8));
            if (!stopped.get()) bridge.onComplete();
        }
        ArgumentCaptor<List<AgentBlock>> saved = ArgumentCaptor.forClass(List.class);
        verify(svc).addAssistantMessage(any(), any(), any(), any(), saved.capture(), any(), any(), any());
        var persisted = saved.getValue().stream().filter(b -> "tool".equals(b.getKind())).toList();
        var frames = ArgumentCaptor.forClass(Object.class);
        verify(sender, atLeastOnce()).sendEvent(eq("block"), frames.capture());
        var sse = frames.getAllValues().stream().filter(AgentToolProgress.class::isInstance).toList();
        assertThat(stopped.get()).isEqualTo(stop);
        assertThat(executed).containsExactly(KB + "-a");
        var progress = sse.stream().map(AgentToolProgress.class::cast).toList();
        var mapper = new com.fasterxml.jackson.databind.ObjectMapper();
        try (var stream = getClass().getResourceAsStream("/tool-attribution.json")) {
            var expected = mapper.readTree(stream).get(scenario);
            var actual = mapper.readTree(mapper.writeValueAsBytes(Map.of("sse", progress, "persisted", persisted)));
            assertThat(actual).isEqualTo(expected);
        }
        assertThat(persisted).hasSize(reuse ? 2 : 1);
        assertThat(progress).filteredOn(p -> p.ok() != null)
                .containsExactlyElementsOf(persisted.stream().map(AgentToolProgress::of).toList());
        if (!switched) {
            AgentBlock first = persisted.get(0);
            AgentToolProgress done = progress.stream().filter(p -> Boolean.TRUE.equals(p.ok()))
                    .findFirst().orElseThrow();
            assertThat(done.name()).isEqualTo(KB);
            assertThat(done.result()).isEqualTo("kb-a");
            assertThat(done.sources()).extracting(AgentBlockSource::getDocId).containsExactly("doc-a");
            assertThat(first.getName()).isEqualTo(KB);
            assertThat(first.getStatus()).isEqualTo("done");
            assertThat(first.getResult()).isEqualTo("kb-a");
            assertThat(first.getSources()).extracting(AgentBlockSource::getDocId).containsExactly("doc-a");
        }
        if (switched || reuse) {
            AgentBlock uncertain = persisted.get(persisted.size() - 1);
            assertThat(uncertain.getName()).isEqualTo(switched || scenario.endsWith("Paper") ? PAPER : KB);
            assertThat(uncertain.getStatus()).isEqualTo("interrupted");
            assertThat(uncertain.getResult()).isNull();
            assertThat(uncertain.getSources()).isNull();
            assertThat(uncertain.getStartedAt()).isNull();
            assertThat(uncertain.getEndedAt()).isNull();
            assertThat(uncertain.getDurationMs()).isNull();
        }
    }
}
