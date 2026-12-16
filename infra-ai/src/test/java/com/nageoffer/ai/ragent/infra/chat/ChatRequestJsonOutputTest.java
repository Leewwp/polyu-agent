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

import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import com.nageoffer.ai.ragent.framework.convention.ChatMessage;
import com.nageoffer.ai.ragent.framework.convention.ChatRequest;
import com.nageoffer.ai.ragent.framework.trace.RagStreamTraceSupport;
import com.nageoffer.ai.ragent.infra.config.AIModelProperties;
import com.nageoffer.ai.ragent.infra.model.ModelTarget;
import com.sun.net.httpserver.HttpServer;
import okhttp3.OkHttpClient;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.springframework.test.util.ReflectionTestUtils;

import java.io.IOException;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicReference;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.catchThrowable;

/**
 * 线格式回归护栏：response_format 只在调用方显式要求 JSON 输出时发送，其它取值请求体保持原样
 */
class ChatRequestJsonOutputTest {

    private static final String FIELD = "response_format";

    private final AtomicReference<String> captured = new AtomicReference<>();
    private HttpServer server;

    @AfterEach
    void tearDown() {
        if (server != null) {
            server.stop(0);
        }
    }

    @Test
    void trueAddsJsonObjectFormatToEveryOpenAiStyleClient() {
        for (AbstractOpenAIStyleChatClient client : allClients()) {
            for (boolean stream : new boolean[]{false, true}) {
                JsonObject body = client.buildRequestBody(request(Boolean.TRUE), target(), stream);
                assertThat(body.getAsJsonObject(FIELD).get("type").getAsString())
                        .as("%s stream=%s", client.provider(), stream)
                        .isEqualTo("json_object");
                assertThat(body.getAsJsonObject(FIELD).size()).isEqualTo(1);
            }
        }
    }

    @Test
    void unsetNullAndFalseLeaveRequestBodyByteForByteEquivalent() {
        for (AbstractOpenAIStyleChatClient client : allClients()) {
            for (boolean stream : new boolean[]{false, true}) {
                String unset = client.buildRequestBody(requestUnset(), target(), stream).toString();
                String explicitNull = client.buildRequestBody(request(null), target(), stream).toString();
                String explicitFalse = client.buildRequestBody(request(Boolean.FALSE), target(), stream).toString();

                assertThat(explicitNull).as("%s stream=%s", client.provider(), stream).isEqualTo(unset);
                assertThat(explicitFalse).as("%s stream=%s", client.provider(), stream).isEqualTo(unset);
                assertThat(client.buildRequestBody(request(null), target(), stream).has(FIELD)).isFalse();
            }
        }
    }

    @Test
    void trueOnlyAddsTargetFieldComparedWithUnsetBody() {
        for (AbstractOpenAIStyleChatClient client : allClients()) {
            for (boolean stream : new boolean[]{false, true}) {
                JsonObject baseline = client.buildRequestBody(requestUnset(), target(), stream).deepCopy();
                JsonObject withJson = client.buildRequestBody(request(Boolean.TRUE), target(), stream);
                JsonObject format = withJson.remove(FIELD).getAsJsonObject();
                assertThat(format.get("type").getAsString()).isEqualTo("json_object");
                assertThat(withJson).isEqualTo(baseline);
            }
        }
    }

    @Test
    void capturesFinalSyncAndStreamRequestBodies() throws IOException {
        serve();
        BaiLianChatClient client = new BaiLianChatClient();
        ReflectionTestUtils.setField(client, "syncHttpClient", new OkHttpClient());
        ReflectionTestUtils.setField(client, "streamingHttpClient", new OkHttpClient());
        ReflectionTestUtils.setField(client, "modelStreamExecutor", (java.util.concurrent.Executor) Runnable::run);
        ReflectionTestUtils.setField(client, "streamTraceSupport",
                (RagStreamTraceSupport) (name, type) -> RagStreamTraceSupport.NOOP_SPAN);

        String unsetSync = captureSync(client, requestUnset());
        String nullSync = captureSync(client, request(null));
        String falseSync = captureSync(client, request(Boolean.FALSE));
        assertThat(nullSync).isEqualTo(unsetSync);
        assertThat(falseSync).isEqualTo(unsetSync);
        assertThat(JsonParser.parseString(unsetSync).getAsJsonObject().has(FIELD)).isFalse();

        String trueSync = captureSync(client, request(Boolean.TRUE));
        JsonObject trueSyncJson = JsonParser.parseString(trueSync).getAsJsonObject();
        assertThat(trueSyncJson.remove(FIELD).getAsJsonObject().get("type").getAsString()).isEqualTo("json_object");
        assertThat(trueSyncJson).isEqualTo(JsonParser.parseString(unsetSync).getAsJsonObject());

        String unsetStream = captureStream(client, requestUnset());
        String nullStream = captureStream(client, request(null));
        String falseStream = captureStream(client, request(Boolean.FALSE));
        assertThat(nullStream).isEqualTo(unsetStream);
        assertThat(falseStream).isEqualTo(unsetStream);
        assertThat(JsonParser.parseString(unsetStream).getAsJsonObject().has(FIELD)).isFalse();

        String trueStream = captureStream(client, request(Boolean.TRUE));
        JsonObject trueStreamJson = JsonParser.parseString(trueStream).getAsJsonObject();
        assertThat(trueStreamJson.remove(FIELD).getAsJsonObject().get("type").getAsString()).isEqualTo("json_object");
        assertThat(trueStreamJson).isEqualTo(JsonParser.parseString(unsetStream).getAsJsonObject());
    }

    @Test
    void requestCopyAndSerializationKeepJsonOutput() {
        ChatRequest original = ChatRequest.builder()
                .messages(List.of(ChatMessage.user("只输出 JSON")))
                .temperature(0D)
                .maxTokens(256)
                .thinking(false)
                .jsonOutput(Boolean.TRUE)
                .build();
        ChatRequest copy = ChatRequest.builder()
                .messages(original.getMessages())
                .temperature(original.getTemperature())
                .maxTokens(original.getMaxTokens())
                .thinking(original.getThinking())
                .jsonOutput(original.getJsonOutput())
                .build();

        assertThat(copy.getJsonOutput()).isTrue();
        assertThat(copy).isEqualTo(original);
        assertThat(copy.hashCode()).isEqualTo(original.hashCode());
        assertThat(original.toString()).contains("jsonOutput=true");
    }

    private String captureSync(AbstractOpenAIStyleChatClient client, ChatRequest request) {
        captured.set(null);
        catchThrowable(() -> client.chat(request, target()));
        return captured.get();
    }

    private String captureStream(AbstractOpenAIStyleChatClient client, ChatRequest request) {
        captured.set(null);
        AtomicReference<Throwable> error = new AtomicReference<>();
        client.streamChat(request, new StreamCallback() {
            @Override
            public void onContent(String content) {
            }

            @Override
            public void onComplete() {
            }

            @Override
            public void onError(Throwable t) {
                error.set(t);
            }
        }, target());
        assertThat(error.get()).isNotNull();
        return captured.get();
    }

    private void serve() throws IOException {
        server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/", exchange -> {
            captured.set(new String(exchange.getRequestBody().readAllBytes(), StandardCharsets.UTF_8));
            byte[] body = "{\"error\":{\"code\":\"test_reject\"}}".getBytes(StandardCharsets.UTF_8);
            exchange.sendResponseHeaders(400, body.length);
            try (OutputStream out = exchange.getResponseBody()) {
                out.write(body);
            }
        });
        server.start();
    }

    private List<AbstractOpenAIStyleChatClient> allClients() {
        return List.of(new BaiLianChatClient(), new DeepSeekChatClient(), new MiniMaxChatClient(),
                new AIHubMixChatClient(), new OllamaChatClient(), new SiliconFlowChatClient());
    }

    private ChatRequest requestUnset() {
        return ChatRequest.builder().messages(List.of(ChatMessage.user("请回答"))).build();
    }

    private ChatRequest request(Boolean jsonOutput) {
        return ChatRequest.builder()
                .messages(List.of(ChatMessage.user("请回答")))
                .jsonOutput(jsonOutput)
                .build();
    }

    private ModelTarget target() {
        AIModelProperties.ProviderConfig provider = new AIModelProperties.ProviderConfig();
        provider.setUrl(server == null ? "http://127.0.0.1:1" : "http://127.0.0.1:" + server.getAddress().getPort());
        provider.setApiKey("test-key");
        provider.setEndpoints(Map.of("chat", "/chat"));
        AIModelProperties.ModelCandidate candidate = new AIModelProperties.ModelCandidate();
        candidate.setId("test-id");
        candidate.setProvider("bailian");
        candidate.setModel("test-model");
        return new ModelTarget("test-id", candidate, provider, 1_000L);
    }
}
