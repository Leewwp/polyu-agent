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
import com.nageoffer.ai.ragent.agent.tool.AgentToolExecutionFacts;
import com.nageoffer.ai.ragent.framework.context.LoginUser;
import com.nageoffer.ai.ragent.framework.context.UserContext;
import com.nageoffer.ai.ragent.framework.exception.ClientException;
import com.nageoffer.ai.ragent.framework.web.SseEmitterSender;
import com.nageoffer.ai.ragent.framework.web.StreamTaskManager;
import com.nageoffer.ai.ragent.rag.config.RAGClassifierProperties;
import com.nageoffer.ai.ragent.rag.service.preguard.QuestionScopeGuard;
import com.nageoffer.ai.ragent.rag.service.preguard.ScopeJudgeClient;
import io.agentscope.core.ReActAgent;
import io.agentscope.core.agent.RuntimeContext;
import io.agentscope.core.event.AgentEvent;
import io.agentscope.core.event.RequireUserConfirmEvent;
import io.agentscope.core.event.TextBlockDeltaEvent;
import io.agentscope.core.message.Msg;
import io.agentscope.core.message.ToolUseBlock;
import org.junit.jupiter.api.*;
import org.redisson.api.RBucket;
import org.redisson.api.RLock;
import org.redisson.api.RedissonClient;
import org.redisson.misc.CompletableFutureWrapper;
import org.springframework.web.servlet.mvc.method.annotation.SseEmitter;
import reactor.core.publisher.Flux;
import reactor.core.publisher.Sinks;

import java.time.Clock;
import java.util.*;
import java.util.concurrent.*;
import java.util.function.Consumer;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

@Timeout(20)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class AgentStreamRace135Test {
    private final long origin = System.nanoTime();
    private int seq;
    private String scenario;

    private synchronized void event(String name) {
        System.out.printf("SSE135 {\"case\":\"%s\",\"seq\":%d,\"ns\":%d,\"pid\":%d,\"thread\":%d,\"event\":\"%s\"}%n",
                scenario, ++seq, System.nanoTime() - origin, ProcessHandle.current().pid(),
                Thread.currentThread().getId(), name);
    }

    @BeforeEach void begin(TestInfo test) {
        scenario = test.getTestMethod().orElseThrow().getName();
        event("begin");
    }

    @AfterEach void clear() {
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
    private final CountDownLatch secondLearn = new CountDownLatch(1);
    private final CountDownLatch cancelled = new CountDownLatch(1);
    private final Sinks.Many<AgentEvent> sink = Sinks.many().multicast().onBackpressureBuffer();
    private boolean acquireFault;
    private boolean releaseFault;
    private Runnable oldRelease;
    private String task;

    private void record(String step) {
        order.add(step);
        event(step);
    }

    // Mock the two Redisson operations only. Real AgentRunGate chooses every key, slot and owner.
    private RLock lock(String key) {
        RLock lock = mock(RLock.class);
        boolean slot = key.contains("run-permit:");
        when(lock.tryLockAsync(anyLong())).thenAnswer(i -> {
            long owner = i.getArgument(0);
            if (slot && acquireFault) throw new IllegalStateException("permit injection");
            boolean won = owners.putIfAbsent(key, owner) == null;
            event((slot ? "permit" : "session") + (won ? "-won" : "-busy"));
            return new CompletableFutureWrapper<>(won);
        });
        when(lock.unlockAsync(anyLong())).thenAnswer(i -> {
            long owner = i.getArgument(0);
            if (slot && releaseFault) throw new IllegalStateException("unlock injection");
            if (!owners.remove(key, owner)) {
                event("stale-unlock");
                throw new IllegalMonitorStateException();
            }
            record(slot ? "permit" : "session");
            return new CompletableFutureWrapper<>((Void) null);
        });
        return lock;
    }

    @BeforeEach void setupGate() {
        properties.setMaxConcurrentRunsPerUser(5);
        when(redis.getLock(anyString())).thenAnswer(i -> locks.computeIfAbsent(i.getArgument(0), this::lock));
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
            if (learned.getCount() == 0) secondLearn.countDown();
            learned.countDown();
            return null;
        });
        doAnswer(i -> {
            task = i.getArgument(1);
            oldRelease = (Runnable) i.callRealMethod();
            return oldRelease;
        }).when(gate).acquire(anyString(), anyString(), anyString());
        doAnswer(i -> {
            record("unregister");
            return i.callRealMethod();
        }).when(tasks).unregister(anyString());
        doAnswer(i -> {
            event("local-cancel");
            i.callRealMethod();
            event("cancel-return");
            cancelled.countDown();
            return null;
        }).when(tasks).cancel(anyString());
        doAnswer(i -> {
            record("save");
            if (scenario.equals("saveFault")) throw new IllegalStateException("save injection");
            return null;
        }).when(agent).saveAgentState("u", "c");
        doAnswer(i -> { record("clear"); return null; }).when(agent).clearStateCache("u", "c");
        doAnswer(i -> {
            event("interrupt");
            sink.tryEmitComplete();
            return null;
        }).when(agent).interrupt("u", "c");
        when(agent.streamEvents(any(Msg.class), any(RuntimeContext.class))).thenAnswer(i -> {
            if (scenario.equals("startupFault")) throw new IllegalStateException("startup injection");
            return sink.asFlux().doOnSubscribe(s -> event("subscribe"));
        });
        return new AgentChatServiceImpl(provider, store, tasks, gate, memory,
                new QuestionScopeGuard(new RAGClassifierProperties(), mock(ScopeJudgeClient.class)),
                mock(com.nageoffer.ai.ragent.agent.audit.AgentToolCallAuditWriter.class),
                mock(com.nageoffer.ai.ragent.agent.permission.AgentToolPermissionService.class));
    }

    private void reenter() {
        assertTrue(owners.isEmpty());
        gate.acquire("u", "999", "c").run();
        assertTrue(owners.isEmpty());
        event("reentered");
    }

    @Test void sameSession() {
        var chat = service();
        Runnable first = gate.acquire("u", "101", "c");
        event("held");
        event("attempt");
        assertThrows(ClientException.class, () -> chat.streamChat("q", "c", new SseEmitter()));
        assertThrows(ClientException.class, () -> chat.confirmPendingTool("c", "m", true, new SseEmitter()));
        assertEquals(List.of(101L, 101L), new ArrayList<>(owners.values()));
        event("observed");
        gate.acquire("u", "102", "d").run();
        first.run();
        reenter();
    }

    @Test void quota() {
        List<Runnable> active = new ArrayList<>();
        for (int n = 1; n <= 5; n++) active.add(gate.acquire("u", "" + n, "c" + n));
        assertEquals(10, owners.size());
        event("held");
        event("attempt");
        assertThrows(ClientException.class, () -> gate.acquire("u", "6", "c6"));
        assertEquals(10, owners.size());
        event("observed");
        gate.acquire("v", "7", "c1").run();
        active.remove(0).run();
        active.add(gate.acquire("u", "8", "c6"));
        assertThrows(ClientException.class, () -> gate.acquire("u", "9", "c7"));
        active.forEach(Runnable::run);
        reenter();
    }

    @Test void permitFault() {
        acquireFault = true;
        assertThrows(IllegalStateException.class, () -> gate.acquire("u", "1", "c"));
        acquireFault = false;
        reenter();
    }

    @Test void unlockFault() {
        properties.setMaxConcurrentRunsPerUser(1);
        Runnable release = gate.acquire("u", "1", "c");
        releaseFault = true;
        release.run();
        releaseFault = false;
        assertThrows(ClientException.class, () -> gate.acquire("u", "2", "c"));
        assertEquals(Map.of("ragent:agent:run-permit:u:0", 1L), owners);
        event("residual-permit");
    }

    @Test void startupFault() {
        var chat = service();
        assertThrows(IllegalStateException.class, () -> chat.streamChat("q", "c", new SseEmitter()));
        assertEquals(List.of("clear", "permit", "session", "unregister"), order);
        reenter();
    }

    @Test void unregisterFault() { faultyHook(true); }
    @Test void hookFault() { faultyHook(false); }

    private void faultyHook(boolean unregister) {
        var handle = new AgentRunHandle("1", mock(SseEmitterSender.class), tasks, null, null);
        if (unregister) doThrow(new IllegalStateException("unregister injection")).when(tasks).unregister("1");
        handle.onRelease(() -> {
            record("first");
            if (!unregister) throw new IllegalStateException("hook injection");
        });
        handle.onRelease(gate.acquire("u", "1", "c"));
        handle.onRelease(() -> record("last"));
        handle.complete(() -> {});
        handle.onRelease(() -> record("late"));
        verify(tasks).unregister("1");
        assertEquals(List.of("first", "permit", "session", "last", "late"), order);
        reenter();
    }

    private static void await(CountDownLatch latch) throws InterruptedException {
        assertTrue(latch.await(5, TimeUnit.SECONDS), "timeout");
    }

    @Test void finishFirst() throws Exception { terminal("finish", "NORMAL", false); }
    @Test void cancelFirst() throws Exception { terminal("cancel", "INTERRUPTED", true); }
    @Test void errorFirst() throws Exception { terminal("finish", "INTERRUPTED", false); }
    @Test void confirmFirst() throws Exception { terminal("confirm", "AWAITING_CONFIRM", false); }
    @Test void confirmCancel() throws Exception { terminal("confirm", "AWAITING_CONFIRM", true); }
    @Test void emptyCancel() throws Exception { terminal("cancel", null, true); }

    private void terminal(String expected, String status, boolean cancelWins) throws Exception {
        var sender = mock(SseEmitterSender.class);
        var clock = Clock.systemUTC();
        var facts = new AgentToolExecutionFacts("1", clock);
        var handle = new AgentRunHandle("1", sender, tasks, facts, null);
        var bridge = AgentStreamEventBridge.builder().runHandle(handle).conversationService(store)
                .clock(clock).facts(facts).catalog(catalog).conversationId("c").userId("u").build();
        List<String> messages = new CopyOnWriteArrayList<>();
        List<String> sent = new CopyOnWriteArrayList<>();
        when(store.addAssistantMessage(any(), any(), any(), any(), any(), any(), any(), any())).thenAnswer(i -> {
            String state = i.getArguments()[6].toString();
            messages.add(state);
            event(state);
            return "m";
        });
        doAnswer(i -> {
            String type = i.getArgument(0);
            sent.add(type);
            event(type);
            return null;
        }).when(sender).sendEvent(anyString(), any());
        if (status != null) bridge.onEvent(new TextBlockDeltaEvent("r", "b", "x"));
        if (expected.equals("confirm")) bridge.onEvent(new RequireUserConfirmEvent("r", List.of(
                ToolUseBlock.builder().id("t").name("fixture").input(Map.of()).build())));
        Runnable normal = scenario.equals("errorFirst")
                ? () -> bridge.onError(new IllegalStateException("stream injection")) : bridge::onComplete;
        Runnable winner = cancelWins ? bridge::finishCancelledStream : normal;
        Runnable loser = cancelWins ? normal : bridge::finishCancelledStream;
        var ready = new CountDownLatch(1);
        var release = new CountDownLatch(1);
        var executor = Executors.newSingleThreadExecutor();
        try {
            Future<Void> delayed = executor.submit(() -> {
                event("loser-ready");
                ready.countDown();
                await(release);
                loser.run();
                return null;
            });
            await(ready);
            event("held");
            event("winner-ready");
            event("attempt");
            winner.run();
            event("observed");
            release.countDown();
            delayed.get(5, TimeUnit.SECONDS);
        } finally {
            release.countDown();
            executor.shutdownNow();
        }
        assertEquals(status == null ? List.of() : List.of(status), messages);
        assertEquals(List.of(expected, "done"), sent.stream()
                .filter(Set.of("finish", "cancel", "confirm", "done")::contains).toList());
        assertEquals(List.of(expected, "done"), sent.subList(sent.size() - 2, sent.size()));
        verify(sender).complete();
        verify(tasks).unregister("1");
        assertEquals(cancelWins || scenario.equals("errorFirst"), handle.isStateSaveRequired());
    }

    private class Channel {
        final SseEmitter emitter = mock(SseEmitter.class);
        final List<Runnable> timeout = new ArrayList<>();
        final List<Runnable> completion = new ArrayList<>();
        final List<Consumer<Throwable>> errors = new ArrayList<>();

        Channel() {
            doAnswer(i -> { timeout.add(i.getArgument(0)); return null; }).when(emitter).onTimeout(any());
            doAnswer(i -> { completion.add(i.getArgument(0)); return null; }).when(emitter).onCompletion(any());
            doAnswer(i -> { errors.add(i.getArgument(0)); return null; }).when(emitter).onError(any());
        }

        void close() {
            event("completion");
            completion.forEach(Runnable::run);
        }

        void mix() {
            timeout.forEach(Runnable::run);
            errors.forEach(c -> c.accept(new IllegalStateException("disconnect")));
            close();
        }
    }

    @Test void timeoutOnly() throws Exception { lifecycle(); }
    @Test void errorOnly() throws Exception { lifecycle(); }
    @Test void completionOnly() throws Exception { lifecycle(); }
    @Test void mixed() throws Exception { lifecycle(); }
    @Test void late() throws Exception { lifecycle(); }
    @Test void saveFault() throws Exception { lifecycle(); }
    @Test void streamError() throws Exception { lifecycle(); }

    private void lifecycle() throws Exception {
        Channel channel = new Channel();
        service().streamChat("q", "c", channel.emitter);
        assertEquals(1, sink.currentSubscriberCount());
        assertEquals(2, owners.size());
        boolean late = scenario.equals("late");
        boolean error = scenario.equals("streamError");
        if (late) {
            assertEquals(Sinks.EmitResult.OK, sink.tryEmitComplete());
            await(learned);
            channel.mix();
        } else {
            event("held");
            event("attempt");
            switch (scenario) {
                case "timeoutOnly" -> channel.timeout.forEach(Runnable::run);
                case "errorOnly" -> channel.errors.forEach(c -> c.accept(new IllegalStateException("disconnect")));
                case "mixed" -> channel.mix();
                case "streamError" -> assertEquals(Sinks.EmitResult.OK,
                        sink.tryEmitError(new IllegalStateException("stream injection")));
                default -> channel.close();
            }
            if (!error) await(cancelled);
            await(learned);
            event("observed");
        }
        verify(tasks, times(late || error ? 0 : 1)).cancel(anyString());
        verify(redis, never()).getTopic(anyString());
        assertEquals(late ? List.of("unregister", "clear", "permit", "session", "learn")
                : List.of("unregister", "save", "clear", "permit", "session", "learn"), order);
        assertEquals(0, sink.currentSubscriberCount());
        reenter();
    }

    @Test void oldReplay() throws Exception {
        var chat = service();
        var first = new Channel();
        chat.streamChat("q", "c", first.emitter);
        String previous = task;
        Runnable release = oldRelease;
        var prior = Map.copyOf(owners);
        sink.tryEmitComplete();
        await(learned);
        var next = Sinks.many().multicast().<AgentEvent>onBackpressureBuffer();
        doReturn(next.asFlux()).when(agent).streamEvents(any(Msg.class), any(RuntimeContext.class));
        chat.streamChat("q", "c", new SseEmitter());
        assertEquals(prior.keySet(), owners.keySet());
        assertNotEquals(previous, task);
        long current = Long.parseLong(task);
        event("held");
        event("attempt");
        release.run();
        tasks.cancel(previous);
        first.mix();
        assertThrows(ClientException.class, () -> gate.acquire("u", "3", "c"));
        assertEquals(2, owners.size());
        assertTrue(owners.values().stream().allMatch(v -> v == current));
        assertEquals(1, next.currentSubscriberCount());
        verify(agent, times(1)).clearStateCache("u", "c");
        verify(agent, never()).interrupt("u", "c");
        event("observed");
        assertEquals(Sinks.EmitResult.OK, next.tryEmitNext(new TextBlockDeltaEvent("r", "b", "x")));
        assertEquals(Sinks.EmitResult.OK, next.tryEmitComplete());
        await(secondLearn);
        verify(agent, times(2)).clearStateCache("u", "c");
        verify(tasks, times(1)).cancel(anyString());
        reenter();
    }

    @Test @Order(Integer.MAX_VALUE)
    void earlyDisconnect() throws Exception {
        var chat = service();
        var channel = new Channel();
        doAnswer(i -> {
            assertEquals(2, owners.size());
            event("held");
            event("attempt");
            channel.close();
            await(cancelled);
            event("observed");
            event("register");
            return i.callRealMethod();
        }).when(tasks).register(anyString(), anyString(), any());
        chat.streamChat("q", "c", channel.emitter);
        verify(tasks).cancel(task);
        verify(redis, never()).getTopic(anyString());
        event("subscribers-" + sink.currentSubscriberCount());
        event("owners-" + owners.size());
        boolean busy = false;
        try {
            gate.acquire("u", "999", "c").run();
        } catch (ClientException occupied) {
            busy = true;
            event("reentry-denied");
        }
        assertEquals("0/0/false", sink.currentSubscriberCount() + "/" + owners.size() + "/" + busy,
                "active subscriptions / retained locks / reentry denied");
    }
}
