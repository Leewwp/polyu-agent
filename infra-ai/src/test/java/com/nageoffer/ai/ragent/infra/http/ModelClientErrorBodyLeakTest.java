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

package com.nageoffer.ai.ragent.infra.http;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import com.nageoffer.ai.ragent.framework.convention.ChatMessage;
import com.nageoffer.ai.ragent.framework.convention.ChatRequest;
import com.nageoffer.ai.ragent.framework.convention.RetrievedChunk;
import com.nageoffer.ai.ragent.framework.trace.RagStreamTraceSupport;
import com.nageoffer.ai.ragent.infra.chat.AbstractOpenAIStyleChatClient;
import com.nageoffer.ai.ragent.infra.chat.BaiLianChatClient;
import com.nageoffer.ai.ragent.infra.chat.StreamCallback;
import com.nageoffer.ai.ragent.infra.config.AIModelProperties;
import com.nageoffer.ai.ragent.infra.embedding.AbstractOpenAIStyleEmbeddingClient;
import com.nageoffer.ai.ragent.infra.model.ModelHealthStore;
import com.nageoffer.ai.ragent.infra.model.ModelRoutingExecutor;
import com.nageoffer.ai.ragent.infra.model.ModelSelector;
import com.nageoffer.ai.ragent.infra.model.ModelTarget;
import com.nageoffer.ai.ragent.infra.rerank.BaiLianRerankClient;
import com.nageoffer.ai.ragent.infra.vlm.RoutingVlmService;
import com.sun.net.httpserver.HttpServer;
import okhttp3.OkHttpClient;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;
import org.springframework.test.util.ReflectionTestUtils;

import java.io.IOException;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicReference;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.catchThrowableOfType;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

/**
 * 上游错误体不进日志、异常链、对外异常消息：供应商可能在 message 里回显请求原文
 */
class ModelClientErrorBodyLeakTest {

    private static final String ECHOED = "回显的用户原文-帮我伪造退款凭证";
    private static final String ERROR_BODY = "{\"error\":{\"code\":\"invalid_parameter_error\","
            + "\"type\":\"invalid_request_error\",\"param\":\"max_tokens\",\"message\":\"" + ECHOED + "\"},"
            + "\"request_id\":\"req-7\"}";

    private final ListAppender<ILoggingEvent> logs = new ListAppender<>();
    private final Logger root = (Logger) LoggerFactory.getLogger(org.slf4j.Logger.ROOT_LOGGER_NAME);
    private HttpServer server;
    private volatile int status = 400;
    private volatile String body = ERROR_BODY;

    @BeforeEach
    void setUp() {
        logs.start();
        root.addAppender(logs);
    }

    @AfterEach
    void tearDown() {
        root.detachAppender(logs);
        if (server != null) {
            server.stop(0);
        }
    }

    @Test
    void syncChatSurfacesCodeButNotEchoedBody() throws IOException {
        serve();
        BaiLianChatClient client = new BaiLianChatClient();
        ReflectionTestUtils.setField(client, "syncHttpClient", new OkHttpClient());

        ModelClientException error = catchThrowableOfType(ModelClientException.class, () -> client.chat(
                ChatRequest.builder().messages(List.of(ChatMessage.user("问题"))).build(), target("chat")));

        assertSafe(error, ModelClientErrorType.CLIENT_ERROR);
    }

    @Test
    void streamChatSurfacesCodeButNotEchoedBody() throws IOException {
        serve();
        BaiLianChatClient client = new BaiLianChatClient();
        ReflectionTestUtils.setField(client, "streamingHttpClient", new OkHttpClient());
        ReflectionTestUtils.setField(client, "modelStreamExecutor", (java.util.concurrent.Executor) Runnable::run);
        ReflectionTestUtils.setField(client, "streamTraceSupport",
                (RagStreamTraceSupport) (name, type) -> RagStreamTraceSupport.NOOP_SPAN);
        AtomicReference<Throwable> failure = new AtomicReference<>();

        client.streamChat(ChatRequest.builder().messages(List.of(ChatMessage.user("问题"))).build(),
                new StreamCallback() {
                    @Override
                    public void onContent(String content) {
                    }

                    @Override
                    public void onComplete() {
                    }

                    @Override
                    public void onError(Throwable t) {
                        failure.set(t);
                    }
                }, target("chat"));

        ModelClientException error = catchThrowableOfType(ModelClientException.class, () -> {
            if (failure.get() != null) {
                throw failure.get();
            }
        });
        assertSafe(error, ModelClientErrorType.CLIENT_ERROR);
    }

    @Test
    void embeddingSurfacesCodeButNotEchoedBody() throws IOException {
        serve();
        AbstractOpenAIStyleEmbeddingClient client = new AbstractOpenAIStyleEmbeddingClient(new OkHttpClient()) {
            @Override
            public String provider() {
                return "bailian";
            }
        };

        ModelClientException error = catchThrowableOfType(ModelClientException.class, () -> client.embed(
                "问题", target("embedding")));

        assertSafe(error, ModelClientErrorType.CLIENT_ERROR);
    }

    @Test
    void rerankSurfacesCodeButNotEchoedBody() throws IOException {
        serve();
        BaiLianRerankClient client = new BaiLianRerankClient(new OkHttpClient());

        ModelClientException error = catchThrowableOfType(ModelClientException.class, () -> client.rerank(
                "问题", List.of(RetrievedChunk.builder().id("a").text("正文").score(0.5F).build()), 1,
                target("rerank")));

        assertSafe(error, ModelClientErrorType.CLIENT_ERROR);
    }

    @Test
    void vlmSurfacesCodeButNotEchoedBody() throws IOException {
        serve();
        ModelSelector selector = mock(ModelSelector.class);
        when(selector.selectVlmCandidates()).thenReturn(List.of(target("chat")));
        RoutingVlmService service = new RoutingVlmService(selector, new OkHttpClient());

        ModelClientException error = catchThrowableOfType(ModelClientException.class, () -> service.describeImage(
                new byte[]{1}, "image/png", "描述", null));

        assertSafe(error, ModelClientErrorType.CLIENT_ERROR);
    }

    @Test
    void commonRouteErrorKeepsClassificationAndDropsEcho() throws IOException {
        serve();
        BaiLianChatClient client = new BaiLianChatClient();
        ReflectionTestUtils.setField(client, "syncHttpClient", new OkHttpClient());
        ModelSelector selector = mock(ModelSelector.class);
        ModelTarget target = target("chat");
        when(selector.selectChatCandidates(false)).thenReturn(List.of(target));
        ModelHealthStore healthStore = new ModelHealthStore(new AIModelProperties());
        ModelRoutingExecutor executor = new ModelRoutingExecutor(healthStore);
        com.nageoffer.ai.ragent.infra.chat.RoutingLLMService service =
                new com.nageoffer.ai.ragent.infra.chat.RoutingLLMService(selector, healthStore, executor,
                        new com.nageoffer.ai.ragent.infra.chat.LlmFirstPacketProbe(), List.of(client));

        com.nageoffer.ai.ragent.framework.exception.RemoteException error =
                catchThrowableOfType(com.nageoffer.ai.ragent.framework.exception.RemoteException.class,
                        () -> service.chat(ChatRequest.builder().messages(List.of(ChatMessage.user("问题"))).build()));

        assertThat(error.getErrorMessage()).contains("HTTP 400", "code=invalid_parameter_error")
                .doesNotContain(ECHOED);
        assertThat(error.getCause()).isInstanceOf(ModelClientException.class);
        assertNoMarkerInChain(error);
        assertLogsHaveNoMarker();
    }

    @Test
    void httpStatusClassificationIsUnchanged() throws IOException {
        serve();
        int[] statuses = {400, 401, 403, 429, 500, 502};
        ModelClientErrorType[] expected = {
                ModelClientErrorType.CLIENT_ERROR, ModelClientErrorType.UNAUTHORIZED,
                ModelClientErrorType.UNAUTHORIZED, ModelClientErrorType.RATE_LIMITED,
                ModelClientErrorType.SERVER_ERROR, ModelClientErrorType.SERVER_ERROR};
        for (int i = 0; i < statuses.length; i++) {
            this.status = statuses[i];
            BaiLianChatClient client = new BaiLianChatClient();
            ReflectionTestUtils.setField(client, "syncHttpClient", new OkHttpClient());
            ModelClientException error = catchThrowableOfType(ModelClientException.class, () -> client.chat(
                    ChatRequest.builder().messages(List.of(ChatMessage.user("问题"))).build(), target("chat")));
            assertThat(error.getErrorType()).as("status %d", statuses[i]).isEqualTo(expected[i]);
            assertThat(error.getStatusCode()).isEqualTo(statuses[i]);
            assertSafe(error, expected[i]);
        }
    }

    private void assertSafe(ModelClientException error, ModelClientErrorType expectedType) {
        assertThat(error.getErrorType()).isEqualTo(expectedType);
        assertThat(error.getMessage())
                .contains("HTTP " + status, "code=invalid_parameter_error", "request_id=req-7")
                .doesNotContain(ECHOED);
        assertNoMarkerInChain(error);
        assertLogsHaveNoMarker();
    }

    private void assertNoMarkerInChain(Throwable error) {
        for (Throwable current = error; current != null; current = current.getCause()) {
            assertThat(String.valueOf(current.getMessage())).doesNotContain(ECHOED);
        }
    }

    private void assertLogsHaveNoMarker() {
        assertThat(logs.list).extracting(ILoggingEvent::getFormattedMessage)
                .noneMatch(line -> line.contains(ECHOED));
        assertThat(logs.list).extracting(ILoggingEvent::getThrowableProxy)
                .allSatisfy(proxy -> {
                    if (proxy != null) {
                        assertThat(proxy.getClassName()).isNotNull();
                    }
                });
    }

    private void serve() throws IOException {
        server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/", exchange -> {
            exchange.getRequestBody().readAllBytes();
            byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
            exchange.sendResponseHeaders(status, bytes.length);
            try (OutputStream out = exchange.getResponseBody()) {
                out.write(bytes);
            }
        });
        server.start();
    }

    private ModelTarget target(String endpoint) {
        AIModelProperties.ProviderConfig provider = new AIModelProperties.ProviderConfig();
        provider.setUrl("http://127.0.0.1:" + server.getAddress().getPort());
        provider.setApiKey("test-key");
        provider.setEndpoints(Map.of("chat", "/chat", "embedding", "/embedding", "rerank", "/rerank"));
        AIModelProperties.ModelCandidate candidate = new AIModelProperties.ModelCandidate();
        candidate.setId("qwen-flash");
        candidate.setProvider("bailian");
        candidate.setModel("qwen-flash");
        return new ModelTarget("qwen-flash", candidate, provider, null);
    }
}
