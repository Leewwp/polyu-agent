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

package com.nageoffer.ai.ragent.framework.web;

import com.nageoffer.ai.ragent.framework.cancellation.TaskCancellation;
import com.nageoffer.ai.ragent.framework.context.LoginUser;
import com.nageoffer.ai.ragent.framework.context.UserContext;
import com.nageoffer.ai.ragent.framework.exception.ClientException;
import org.junit.jupiter.api.*;
import org.redisson.api.*;
import org.redisson.api.listener.MessageListener;

import java.time.Duration;
import java.util.ArrayDeque;
import java.util.concurrent.CancellationException;
import java.util.concurrent.atomic.AtomicInteger;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

@Timeout(20)
class StreamTaskRace135Test {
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

    @Test void beforeRegister() { exercise(true, false, false); }
    @Test void beforeBind() { exercise(false, false, false); }
    @Test void afterBind() { exercise(false, true, false); }
    @Test void wrongOwner() { exercise(true, true, true); }

    private final ArrayDeque<Runnable> deletes = new ArrayDeque<>();

    // Only storage and message delivery are simulated. Both managers run their own production logic.
    private class Cell {
        String value;
        Duration ttl;
        @SuppressWarnings("unchecked")
        RBucket<String> bucket = mock(RBucket.class);

        Cell(String label) {
            when(bucket.get()).thenAnswer(i -> value);
            doAnswer(i -> {
                value = i.getArgument(0);
                ttl = i.getArgument(1);
                event(label + ttl.getSeconds());
                return null;
            }).when(bucket).set(anyString(), any(Duration.class));
            when(bucket.deleteAsync()).thenAnswer(i -> {
                deletes.add(() -> value = null);
                event("queue-" + label);
                return null;
            });
        }
    }

    @SuppressWarnings("unchecked")
    private void exercise(boolean pending, boolean bound, boolean wrong) {
        var redis = mock(RedissonClient.class);
        var topic = mock(RTopic.class);
        var owner = new Cell("owner");
        var marker = new Cell("marker");
        when(redis.<String>getBucket("ragent:stream:owner:135")).thenReturn(owner.bucket);
        when(redis.<String>getBucket("ragent:stream:cancel:135")).thenReturn(marker.bucket);
        when(redis.getTopic("ragent:stream:cancel")).thenReturn(topic);
        var sender = new StreamTaskManager(redis);
        var worker = new StreamTaskManager(redis);
        worker.subscribe();
        org.mockito.ArgumentCaptor<MessageListener<String>> receiver =
                org.mockito.ArgumentCaptor.forClass(MessageListener.class);
        verify(topic).addListener(eq(String.class), receiver.capture());
        var listener = receiver.getValue();
        when(topic.publish(anyString())).thenAnswer(i -> {
            String payload = i.getArgument(0);
            assertEquals("135|" + marker.value, payload);
            assertEquals(Duration.ofSeconds(owner.value == null ? 60 : 1800), marker.ttl);
            event("publish");
            listener.onMessage("channel", payload);
            return 1L;
        });
        var finalized = new AtomicInteger();
        var interrupted = new AtomicInteger();
        UserContext.set(LoginUser.builder().userId(wrong ? "v" : "u").build());
        if (pending) {
            sender.cancelByUser("135");
            event("held");
            event("attempt");
        }
        worker.register("135", "u", () -> {
            event("finalize");
            finalized.incrementAndGet();
        });
        assertEquals("u", owner.value);
        assertEquals(Duration.ofMinutes(30), owner.ttl);
        if (bound) worker.bindHandle("135", interrupted::incrementAndGet);
        if (wrong) {
            listener.onMessage("channel", "135|v");
            assertThrows(ClientException.class, () -> sender.cancelByUser("135"));
            assertFalse(worker.isCancelled("135"));
            assertEquals(0, finalized.get() + interrupted.get());
            event("denied");
            UserContext.set(LoginUser.builder().userId("u").build());
        }
        if (!pending) {
            event("held");
            event("attempt");
        }
        if (!pending || wrong) sender.cancelByUser("135");
        assertEquals(1, finalized.get());
        event("observed");
        if (!bound) worker.bindHandle("135", interrupted::incrementAndGet);
        listener.onMessage("channel", "135|u");
        worker.cancel("135");
        assertEquals(1, interrupted.get());
        assertEquals(1, finalized.get());
        assertTrue(worker.isCancelled("135"));
        worker.unregister("135");
        assertFalse(worker.isCancelled("135"));
        assertEquals(2, deletes.size());
        assertNotNull(owner.value);
        assertNotNull(marker.value);
        deletes.remove().run();
        deletes.remove().run();
        assertNull(owner.value);
        assertNull(marker.value);
        listener.onMessage("channel", "135|u");
        assertEquals(1, finalized.get());
        event("deleted");
    }

    @Test void interruptCases() {
        boolean initial = Thread.interrupted();
        try {
            var fault = new IllegalStateException();
            assertFalse(TaskCancellation.isCancellation(fault));
            var cancel = new CancellationException();
            assertTrue(TaskCancellation.isCancellation(new RuntimeException(cancel)));
            assertSame(cancel, TaskCancellation.asCancellation(cancel));
            assertFalse(Thread.currentThread().isInterrupted());
            var nested = new RuntimeException(new RuntimeException(new InterruptedException()));
            assertTrue(TaskCancellation.isCancellation(nested));
            assertSame(nested, TaskCancellation.asCancellation(nested).getCause());
            assertTrue(Thread.interrupted());
            Thread.currentThread().interrupt();
            assertTrue(TaskCancellation.isCancellation(fault));
            assertTrue(TaskCancellation.isCancelled());
        } finally {
            Thread.interrupted();
            if (initial) Thread.currentThread().interrupt();
        }
        assertEquals(initial, Thread.currentThread().isInterrupted());
        event("restored");
    }
}
