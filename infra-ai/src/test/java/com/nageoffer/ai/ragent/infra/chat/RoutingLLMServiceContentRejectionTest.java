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

package com.nageoffer.ai.ragent.infra.chat;

import com.nageoffer.ai.ragent.framework.convention.ChatRequest;
import com.nageoffer.ai.ragent.framework.exception.RemoteException;
import com.nageoffer.ai.ragent.infra.config.AIModelProperties;
import com.nageoffer.ai.ragent.infra.http.ModelClientErrorType;
import com.nageoffer.ai.ragent.infra.http.ModelClientException;
import com.nageoffer.ai.ragent.infra.model.ModelHealthStore;
import com.nageoffer.ai.ragent.infra.model.ModelRoutingExecutor;
import com.nageoffer.ai.ragent.infra.model.ModelSelector;
import com.nageoffer.ai.ragent.infra.model.ModelTarget;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.concurrent.atomic.AtomicInteger;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyBoolean;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/**
 * 同步与流式路由同一口径：审查拒收不计入熔断，接着试下一个候选
 */
class RoutingLLMServiceContentRejectionTest {

    private static final String REJECTED_MESSAGE =
            "bailian 流式请求失败: HTTP 400 code=data_inspection_failed type=data_inspection_failed param=- request_id=req-7";

    @Test
    void syncChatTriesNextCandidateWithoutMarkingFailureWhenContentRejected() {
        ModelTarget primary = target("qwen3.8", "bailian");
        ModelTarget fallback = target("deepseek-flash", "deepseek");
        ModelSelector selector = mock(ModelSelector.class);
        when(selector.selectChatCandidates(anyBoolean())).thenReturn(List.of(primary, fallback));
        ModelHealthStore healthStore = mock(ModelHealthStore.class);
        ModelHealthStore.CallPermit probe = new ModelHealthStore.CallPermit(primary.id(), 7L);
        when(healthStore.allowCall(primary.id())).thenReturn(probe);
        when(healthStore.allowCall(fallback.id())).thenReturn(new ModelHealthStore.CallPermit(fallback.id(), 0L));

        ChatClient rejecting = mock(ChatClient.class);
        when(rejecting.provider()).thenReturn("bailian");
        when(rejecting.chat(any(), any())).thenThrow(new ModelClientException(REJECTED_MESSAGE,
                ModelClientErrorType.CONTENT_REJECTED, 400));
        ChatClient answering = mock(ChatClient.class);
        when(answering.provider()).thenReturn("deepseek");
        when(answering.chat(any(), any())).thenReturn("好的");

        RoutingLLMService service = new RoutingLLMService(selector, healthStore,
                new ModelRoutingExecutor(healthStore), new LlmFirstPacketProbe(), List.of(rejecting, answering));

        assertThat(service.chat(ChatRequest.builder().build())).isEqualTo("好的");
        verify(healthStore, never()).markFailure(primary.id());
        verify(healthStore, never()).markSuccess(primary.id());
        verify(healthStore).releaseHalfOpenPermit(probe);
        verify(healthStore).markSuccess(fallback.id());
    }

    @Test
    void streamChatTriesNextCandidateWithoutMarkingFailureAndKeepsSseOpen() {
        ModelTarget primary = target("qwen3.8", "bailian");
        ModelTarget fallback = target("deepseek-flash", "deepseek");
        ModelSelector selector = mock(ModelSelector.class);
        when(selector.selectChatCandidates(anyBoolean())).thenReturn(List.of(primary, fallback));
        ModelHealthStore healthStore = mock(ModelHealthStore.class);
        ModelHealthStore.CallPermit probe = new ModelHealthStore.CallPermit(primary.id(), 7L);
        when(healthStore.allowCall(primary.id())).thenReturn(probe);
        when(healthStore.allowCall(fallback.id())).thenReturn(new ModelHealthStore.CallPermit(fallback.id(), 0L));

        StreamCancellationHandle primaryHandle = mock(StreamCancellationHandle.class);
        ChatClient rejecting = mock(ChatClient.class);
        when(rejecting.provider()).thenReturn("bailian");
        when(rejecting.streamChat(any(), any(), any())).thenAnswer(invocation -> {
            StreamCallback callback = invocation.getArgument(1);
            callback.onError(new ModelClientException(REJECTED_MESSAGE,
                    ModelClientErrorType.CONTENT_REJECTED, 400));
            return primaryHandle;
        });
        ChatClient answering = mock(ChatClient.class);
        when(answering.provider()).thenReturn("deepseek");
        when(answering.streamChat(any(), any(), any())).thenAnswer(invocation -> {
            StreamCallback callback = invocation.getArgument(1);
            callback.onContent("好的");
            return mock(StreamCancellationHandle.class);
        });

        StreamCallback downstream = mock(StreamCallback.class);
        RoutingLLMService service = new RoutingLLMService(selector, healthStore,
                new ModelRoutingExecutor(healthStore), new LlmFirstPacketProbe(), List.of(rejecting, answering));
        service.streamChat(ChatRequest.builder().build(), downstream);

        verify(healthStore, never()).markFailure(primary.id());
        verify(healthStore, never()).markSuccess(primary.id());
        verify(healthStore).releaseHalfOpenPermit(probe);
        verify(healthStore).markSuccess(fallback.id());
        verify(primaryHandle).cancel();
        // 拒收发生在首包前且未提交，SSE 不向客户端报错，由下一候选继续成功收尾
        verify(downstream, never()).onError(any());
        verify(downstream).onContent("好的");
    }

    @Test
    void allStreamCandidatesRejectedEndsSseWithRemoteErrorAndKeepsModelAvailable() {
        AIModelProperties properties = new AIModelProperties();
        properties.getSelection().setFailureThreshold(2);
        properties.getSelection().setOpenDurationMs(60_000L);
        ModelHealthStore healthStore = new ModelHealthStore(properties);
        ModelTarget target = target("qwen3.8", "bailian");
        ModelSelector selector = mock(ModelSelector.class);
        when(selector.selectChatCandidates(anyBoolean())).thenReturn(List.of(target));

        AtomicInteger calls = new AtomicInteger();
        ChatClient rejecting = mock(ChatClient.class);
        when(rejecting.provider()).thenReturn("bailian");
        when(rejecting.streamChat(any(), any(), any())).thenAnswer(invocation -> {
            calls.incrementAndGet();
            StreamCallback callback = invocation.getArgument(1);
            callback.onError(new ModelClientException(REJECTED_MESSAGE,
                    ModelClientErrorType.CONTENT_REJECTED, 400));
            return mock(StreamCancellationHandle.class);
        });

        RoutingLLMService service = new RoutingLLMService(selector, healthStore,
                new ModelRoutingExecutor(healthStore), new LlmFirstPacketProbe(), List.of(rejecting));

        // 连续拒收 3 次超过阈值 2，模型仍可选
        for (int i = 0; i < 3; i++) {
            StreamCallback callback = mock(StreamCallback.class);
            assertThatThrownBy(() -> service.streamChat(ChatRequest.builder().build(), callback))
                    .isInstanceOf(RemoteException.class)
                    .hasMessageContaining("大模型调用失败");
            verify(callback, times(1)).onError(any(RemoteException.class));
        }
        assertThat(calls).hasValue(3);
        assertThat(healthStore.isUnavailable(target.id())).isFalse();
        assertThat(healthStore.allowCall(target.id())).isNotNull();
    }

    private static ModelTarget target(String id, String provider) {
        AIModelProperties.ModelCandidate candidate = new AIModelProperties.ModelCandidate();
        candidate.setId(id);
        candidate.setProvider(provider);
        candidate.setModel(id);
        return new ModelTarget(id, candidate, new AIModelProperties.ProviderConfig(), 1_000L);
    }
}
