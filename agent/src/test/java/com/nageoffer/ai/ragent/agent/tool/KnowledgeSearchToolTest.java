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

package com.nageoffer.ai.ragent.agent.tool;

import com.nageoffer.ai.ragent.agent.dto.AgentBlockSource;
import com.nageoffer.ai.ragent.agent.language.AnswerLanguages;
import com.nageoffer.ai.ragent.rag.service.KnowledgeSearchFacade;
import io.agentscope.core.agent.RuntimeContext;
import io.agentscope.core.message.TextBlock;
import io.agentscope.core.message.ToolResultBlock;
import io.agentscope.core.message.ToolResultState;
import io.agentscope.core.message.ToolUseBlock;
import io.agentscope.core.tool.ToolCallParam;
import io.agentscope.core.tool.Toolkit;
import org.junit.jupiter.api.Test;

import java.time.Clock;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CancellationException;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class KnowledgeSearchToolTest {

    private final AgentToolExecutionFacts facts = new AgentToolExecutionFacts("source-test", Clock.systemUTC());

    private RuntimeContext contextWithFacts() {
        RuntimeContext context = RuntimeContext.empty();
        context.put(AgentToolExecutionFacts.RUNTIME_CONTEXT_KEY, facts);
        return context;
    }

    @Test
    void shouldExposeConfiguredDescriptionAndDelegateSearch() {
        KnowledgeSearchFacade knowledgeSearchFacade = mock(KnowledgeSearchFacade.class);
        when(knowledgeSearchFacade.searchWithSources("需要哪些材料", null))
                .thenReturn(new KnowledgeSearchFacade.KnowledgeSearchOutcome(
                        "需要发票和审批单", List.of()));
        KnowledgeSearchTool tool = new KnowledgeSearchTool(
                "检索当前 Agent 的企业知识库", knowledgeSearchFacade);
        ToolCallParam param = ToolCallParam.builder()
                .input(Map.of("query", " 需要哪些材料 "))
                .runtimeContext(RuntimeContext.builder()
                        .sessionId("conversation-1")
                        .userId("user-1")
                        .build())
                .build();

        ToolResultBlock result = tool.callAsync(param).block();

        assertThat(tool.getName()).isEqualTo(KnowledgeSearchTool.TOOL_NAME);
        assertThat(tool.getDescription()).isEqualTo("检索当前 Agent 的企业知识库");
        assertThat(tool.getParameters()).containsEntry("required", List.of("query"));
        assertThat(result).isNotNull();
        assertThat(result.getState()).isEqualTo(ToolResultState.SUCCESS);
        assertThat(((TextBlock) result.getOutput().get(0)).getText()).isEqualTo("需要发票和审批单");
        verify(knowledgeSearchFacade).searchWithSources("需要哪些材料", null);
    }

    /**
     * docId 不进模型上下文：来源只进旁路 stash，返回值只有答案文本
     */
    @Test
    void shouldStashSourcesBesideTextOnlyAnswer() {
        KnowledgeSearchFacade knowledgeSearchFacade = mock(KnowledgeSearchFacade.class);
        List<KnowledgeSearchFacade.KnowledgeSearchSource> sources = List.of(
                new KnowledgeSearchFacade.KnowledgeSearchSource(
                        "doc-42", "图书馆服务指南", "游泳池开放时间为早七至晚十…", "url",
                        "https://www.polyu.edu.hk/library/hours/"));
        when(knowledgeSearchFacade.searchWithSources(org.mockito.ArgumentMatchers.any(), org.mockito.ArgumentMatchers.any()))
                .thenReturn(new KnowledgeSearchFacade.KnowledgeSearchOutcome("开放时间是早七至晚十", sources));
        KnowledgeSearchTool tool = new KnowledgeSearchTool(
                "检索企业知识库", knowledgeSearchFacade);
        ToolCallParam param = ToolCallParam.builder()
                .input(Map.of("query", "游泳池什么时间开放"))
                .runtimeContext(contextWithFacts())
                .toolUseBlock(io.agentscope.core.message.ToolUseBlock.builder()
                        .id("call-42").name(KnowledgeSearchTool.TOOL_NAME).build())
                .build();

        ToolResultBlock result = tool.callAsync(param).block();

        assertThat(result.getState()).isEqualTo(ToolResultState.SUCCESS);
        String answer = ((TextBlock) result.getOutput().get(0)).getText();
        assertThat(answer).isEqualTo("开放时间是早七至晚十");
        assertThat(answer).doesNotContain("doc-42");
        List<AgentBlockSource> stashed = facts.sources().take("call-42");
        assertThat(stashed).hasSize(1);
        assertThat(stashed.get(0).getDocId()).isEqualTo("doc-42");
        assertThat(stashed.get(0).getDocName()).isEqualTo("图书馆服务指南");
    }

    /**
     * 空来源不留 stash 痕迹：取不到就是没有，不给桥一个空列表去挂块
     */
    @Test
    void shouldNotStashWhenSourcesEmpty() {
        KnowledgeSearchFacade knowledgeSearchFacade = mock(KnowledgeSearchFacade.class);
        when(knowledgeSearchFacade.searchWithSources(org.mockito.ArgumentMatchers.any(), org.mockito.ArgumentMatchers.any()))
                .thenReturn(new KnowledgeSearchFacade.KnowledgeSearchOutcome("答案", List.of()));
        KnowledgeSearchTool tool = new KnowledgeSearchTool(
                "检索企业知识库", knowledgeSearchFacade);

        tool.callAsync(ToolCallParam.builder()
                        .input(Map.of("query", "你好"))
                        .runtimeContext(contextWithFacts())
                        .toolUseBlock(io.agentscope.core.message.ToolUseBlock.builder()
                                .id("call-1").name(KnowledgeSearchTool.TOOL_NAME).build())
                        .build())
                .block();

        assertThat(facts.sources().take("call-1")).isNull();
    }

    /**
     * 回答语言取自 RuntimeContext 而非模型参数：入口判定什么语言，门面就收到什么语言
     */
    @Test
    void shouldPassAnswerLanguageFromRuntimeContextToFacade() {
        KnowledgeSearchFacade knowledgeSearchFacade = mock(KnowledgeSearchFacade.class);
        when(knowledgeSearchFacade.searchWithSources("library opening hours", "en"))
                .thenReturn(new KnowledgeSearchFacade.KnowledgeSearchOutcome(
                        "The library opens at 08:30.", List.of()));
        KnowledgeSearchTool tool = new KnowledgeSearchTool("检索知识库", knowledgeSearchFacade);
        RuntimeContext runtimeContext = RuntimeContext.builder()
                .sessionId("conversation-1")
                .userId("user-1")
                .build();
        runtimeContext.put(AnswerLanguages.RUNTIME_CONTEXT_KEY, "en");
        ToolCallParam param = ToolCallParam.builder()
                .input(Map.of("query", "library opening hours"))
                .runtimeContext(runtimeContext)
                .build();

        ToolResultBlock result = tool.callAsync(param).block();

        assertThat(result).isNotNull();
        assertThat(result.getState()).isEqualTo(ToolResultState.SUCCESS);
        assertThat(((TextBlock) result.getOutput().get(0)).getText()).isEqualTo("The library opens at 08:30.");
        verify(knowledgeSearchFacade).searchWithSources("library opening hours", "en");
    }

    @Test
    void shouldRejectBlankQueryWithoutSearching() {
        KnowledgeSearchFacade knowledgeSearchFacade = mock(KnowledgeSearchFacade.class);
        KnowledgeSearchTool tool = new KnowledgeSearchTool(
                "检索企业知识库", knowledgeSearchFacade);

        ToolResultBlock result = tool.callAsync(ToolCallParam.builder()
                        .input(Map.of("query", " "))
                        .build())
                .block();

        assertThat(result).isNotNull();
        assertThat(result.getState()).isEqualTo(ToolResultState.ERROR);
        assertThat(((TextBlock) result.getOutput().get(0)).getText()).contains("query 不能为空");
        verify(knowledgeSearchFacade, never())
                .searchWithSources(org.mockito.ArgumentMatchers.any(), org.mockito.ArgumentMatchers.any());
    }

    @Test
    void shouldRejectMissingInputWithoutSearching() {
        KnowledgeSearchFacade knowledgeSearchFacade = mock(KnowledgeSearchFacade.class);
        KnowledgeSearchTool tool = new KnowledgeSearchTool(
                "检索企业知识库", knowledgeSearchFacade);

        ToolResultBlock result = tool.callAsync(ToolCallParam.builder().build())
                .block();

        assertThat(result).isNotNull();
        assertThat(result.getState()).isEqualTo(ToolResultState.ERROR);
        assertThat(((TextBlock) result.getOutput().get(0)).getText()).contains("query 不能为空");
        verify(knowledgeSearchFacade, never()).searchWithSources(org.mockito.ArgumentMatchers.any(), org.mockito.ArgumentMatchers.any());
    }

    @Test
    void shouldReturnGenericErrorWithoutLeakingExceptionDetails() {
        KnowledgeSearchFacade knowledgeSearchFacade = mock(KnowledgeSearchFacade.class);
        when(knowledgeSearchFacade.searchWithSources("报销规则", null))
                .thenThrow(new IllegalStateException("jdbc:postgresql://internal-host/ragent?password=secret"));
        KnowledgeSearchTool tool = new KnowledgeSearchTool(
                "检索企业知识库", knowledgeSearchFacade);

        ToolResultBlock result = tool.callAsync(ToolCallParam.builder()
                        .input(Map.of("query", "报销规则"))
                        .build())
                .block();

        assertThat(result).isNotNull();
        assertThat(result.getState()).isEqualTo(ToolResultState.ERROR);
        assertThat(((TextBlock) result.getOutput().get(0)).getText())
                .isEqualTo("知识库检索异常，请稍后重试")
                .doesNotContain("internal-host", "secret");
    }

    @Test
    void shouldReturnInterruptedWhenSearchIsCancelled() {
        KnowledgeSearchFacade knowledgeSearchFacade = mock(KnowledgeSearchFacade.class);
        when(knowledgeSearchFacade.searchWithSources("报销规则", null))
                .thenThrow(new CancellationException("任务已取消"));
        KnowledgeSearchTool tool = new KnowledgeSearchTool(
                "检索企业知识库", knowledgeSearchFacade);

        ToolResultBlock result = tool.callAsync(ToolCallParam.builder()
                        .input(Map.of("query", "报销规则"))
                        .build())
                .block();

        assertThat(result).isNotNull();
        assertThat(result.getState()).isEqualTo(ToolResultState.INTERRUPTED);
        assertThat(((TextBlock) result.getOutput().get(0)).getText()).contains("用户已停止");
    }

    @Test
    void shouldReturnInterruptedWhenSearchDegradesInsteadOfThrowing() {
        KnowledgeSearchFacade knowledgeSearchFacade = mock(KnowledgeSearchFacade.class);
        // RAG 逐层降级，取消时拿到的往往不是异常而是一份空结果，只在 catch 里判会漏掉
        when(knowledgeSearchFacade.searchWithSources("报销规则", null)).thenAnswer(invocation -> {
            Thread.currentThread().interrupt();
            return new KnowledgeSearchFacade.KnowledgeSearchOutcome("", List.of());
        });
        KnowledgeSearchTool tool = new KnowledgeSearchTool(
                "检索企业知识库", knowledgeSearchFacade);

        ToolResultBlock result = tool.callAsync(ToolCallParam.builder()
                        .input(Map.of("query", "报销规则"))
                        .build())
                .block();

        assertThat(result).isNotNull();
        assertThat(result.getState()).isEqualTo(ToolResultState.INTERRUPTED);
        assertThat(((TextBlock) result.getOutput().get(0)).getText()).contains("用户已停止");
    }

    @Test
    void shouldKeepInterruptedStateThroughToolkitBoundary() {
        KnowledgeSearchFacade knowledgeSearchFacade = mock(KnowledgeSearchFacade.class);
        when(knowledgeSearchFacade.searchWithSources("报销规则", null))
                .thenThrow(new CancellationException("任务已取消"));
        KnowledgeSearchTool tool = new KnowledgeSearchTool(
                "检索企业知识库", knowledgeSearchFacade);
        Toolkit toolkit = new Toolkit();
        toolkit.registerAgentTool(tool);

        List<ToolResultBlock> results = toolkit.callTools(List.of(
                        ToolUseBlock.builder()
                                .id("call-1")
                                .name(KnowledgeSearchTool.TOOL_NAME)
                                .input(Map.of("query", "报销规则"))
                                // 框架按 content 里的原始 JSON 做 schema 校验，只给 input 会被判参数非法而进不了工具体
                                .content("{\"query\":\"报销规则\"}")
                                .build()), null, null, RuntimeContext.empty())
                .block();

        assertThat(results).singleElement().satisfies(result -> {
            assertThat(result.getState()).isEqualTo(ToolResultState.INTERRUPTED);
            assertThat(((TextBlock) result.getOutput().get(0)).getText())
                    .contains("用户已停止")
                    .doesNotContain("Tool execution failed");
        });
    }

    @Test
    void shouldTreatBlankFacadeResultAsError() {
        KnowledgeSearchFacade knowledgeSearchFacade = mock(KnowledgeSearchFacade.class);
        when(knowledgeSearchFacade.searchWithSources("报销规则", null))
                .thenReturn(new KnowledgeSearchFacade.KnowledgeSearchOutcome(" ", List.of()));
        KnowledgeSearchTool tool = new KnowledgeSearchTool(
                "检索企业知识库", knowledgeSearchFacade);

        ToolResultBlock result = tool.callAsync(ToolCallParam.builder()
                        .input(Map.of("query", "报销规则"))
                        .build())
                .block();

        assertThat(result).isNotNull();
        assertThat(result.getState()).isEqualTo(ToolResultState.ERROR);
        assertThat(((TextBlock) result.getOutput().get(0)).getText())
                .isEqualTo("知识库检索异常，请稍后重试");
    }


    @Test
    void lateKnowledgeCallbackCannotOverwriteNewRunWithSameId() throws Exception {
        var entered = new java.util.concurrent.CountDownLatch(1);
        var release = new java.util.concurrent.CountDownLatch(1);
        var facade = mock(KnowledgeSearchFacade.class);
        when(facade.searchWithSources("old", null)).thenAnswer(invocation -> {
            entered.countDown();
            assertThat(release.await(10, java.util.concurrent.TimeUnit.SECONDS)).isTrue();
            return outcome("old");
        });
        when(facade.searchWithSources("new", null)).thenReturn(outcome("new"));
        var tool = new KnowledgeSearchTool("fixture", facade);
        var newer = new AgentToolExecutionFacts("new-run", Clock.systemUTC());
        var oldResult = tool.callAsync(knowledgeParam("old", facts)).toFuture();
        try {
            assertThat(entered.await(10, java.util.concurrent.TimeUnit.SECONDS)).isTrue();
            facts.markInterrupted();
            var result = tool.callAsync(knowledgeParam("new", newer)).block(java.time.Duration.ofSeconds(5));
            assertThat(result.getState()).isEqualTo(ToolResultState.SUCCESS);
        } finally {
            release.countDown();
        }

        var late = oldResult.get(5, java.util.concurrent.TimeUnit.SECONDS);
        assertThat(late.getState()).isEqualTo(ToolResultState.SUCCESS);
        assertThat(facts.toolFact("same").result()).isSameAs(late);
        assertThat(facts.sources().take("same")).extracting(AgentBlockSource::getDocId).containsExactly("old");
        assertThat(newer.sources().take("same")).extracting(AgentBlockSource::getDocId).containsExactly("new");
    }

    private static KnowledgeSearchFacade.KnowledgeSearchOutcome outcome(String id) {
        var source = new KnowledgeSearchFacade.KnowledgeSearchSource(
                id, id, id, "url", "https://campus.invalid/" + id);
        return new KnowledgeSearchFacade.KnowledgeSearchOutcome(id, List.of(source));
    }

    private static ToolCallParam knowledgeParam(String query, AgentToolExecutionFacts run) {
        RuntimeContext context = RuntimeContext.empty();
        context.put(AgentToolExecutionFacts.RUNTIME_CONTEXT_KEY, run);
        return ToolCallParam.builder().runtimeContext(context).input(Map.of("query", query))
                .toolUseBlock(io.agentscope.core.message.ToolUseBlock.builder()
                        .id("same").name(KnowledgeSearchTool.TOOL_NAME).build())
                .build();
    }
}
