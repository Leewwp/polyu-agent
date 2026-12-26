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

import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.redisson.api.RBucket;
import org.redisson.api.RTopic;
import org.redisson.api.RedissonClient;
import org.redisson.api.listener.MessageListener;

import java.time.Duration;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/**
 * 登记前到达的本机系统取消（SSE 超时/断连）不得丢失，同时不能影响任务所有权与幂等收尾
 */
class StreamTaskPendingCancelTest {

    private static final String TASK_ID = "1234567890123456789";
    private static final String OTHER_TASK_ID = "2234567890123456789";
    private static final String OWNER_ID = "u-1";
    private static final String OTHER_ID = "u-2";
    private static final String CANCEL_TOPIC = "ragent:stream:cancel";

    private final Map<String, RBucket<String>> buckets = new ConcurrentHashMap<>();
    private RBucket<String> cancelBucket;
    private RBucket<String> ownerBucket;
    private RTopic topic;
    private StreamTaskManager taskManager;

    @BeforeEach
    @SuppressWarnings("unchecked")
    void setUp() {
        RedissonClient redissonClient = mock(RedissonClient.class);
        when(redissonClient.<String>getBucket(anyString())).thenAnswer(invocation -> {
            String key = invocation.getArgument(0);
            return buckets.computeIfAbsent(key, ignored -> mock(RBucket.class));
        });
        topic = mock(RTopic.class);
        when(redissonClient.getTopic(anyString())).thenReturn(topic);
        cancelBucket = bucket("ragent:stream:cancel:" + TASK_ID);
        ownerBucket = bucket("ragent:stream:owner:" + TASK_ID);
        taskManager = new StreamTaskManager(redissonClient);
    }

    @AfterEach
    void tearDown() {
        buckets.clear();
    }

    @SuppressWarnings("unchecked")
    private RBucket<String> bucket(String key) {
        return buckets.computeIfAbsent(key, ignored -> mock(RBucket.class));
    }

    @Test
    void shouldRememberLocalCancelBeforeRegisterAndFinalizeOnce() {
        AtomicInteger finalized = new AtomicInteger();

        taskManager.cancel(TASK_ID);
        taskManager.cancel(TASK_ID);
        assertThat(finalized.get()).isZero();
        assertThat(taskManager.isCancelled(TASK_ID)).isFalse();

        taskManager.register(TASK_ID, OWNER_ID, finalized::incrementAndGet);

        assertThat(finalized.get()).isOne();
        assertThat(taskManager.isCancelled(TASK_ID)).isTrue();
        // 本机断连只在本机保留意图，不写 Redis 标记也不广播
        verify(cancelBucket, never()).set(anyString(), any(Duration.class));
        verify(topic, never()).publish(any());

        taskManager.cancel(TASK_ID);
        assertThat(finalized.get()).isOne();
    }

    @Test
    void shouldFinalizeOnceWhenLocalCancelRacesRegisterCheck() throws Exception {
        AtomicInteger finalized = new AtomicInteger();
        CountDownLatch checking = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        when(cancelBucket.get()).thenAnswer(invocation -> {
            checking.countDown();
            assertThat(release.await(5, TimeUnit.SECONDS)).isTrue();
            return null;
        });

        ExecutorService executor = Executors.newSingleThreadExecutor();
        Future<?> registering = executor.submit(
                () -> taskManager.register(TASK_ID, OWNER_ID, finalized::incrementAndGet));
        try {
            assertThat(checking.await(5, TimeUnit.SECONDS)).isTrue();
            // register 已建立任务记录并绑定收尾回调，但尚未完成检查；本机取消此刻命中记录
            taskManager.cancel(TASK_ID);
            assertThat(finalized.get()).isOne();
            release.countDown();
            registering.get(5, TimeUnit.SECONDS);
        } finally {
            release.countDown();
            executor.shutdownNow();
        }

        assertThat(finalized.get()).isOne();
        assertThat(taskManager.isCancelled(TASK_ID)).isTrue();
    }

    @Test
    void shouldDropPendingLocalCancelWhenRegisterAborted() {
        AtomicInteger finalized = new AtomicInteger();

        taskManager.cancel(TASK_ID);
        taskManager.unregister(TASK_ID);
        taskManager.register(TASK_ID, OWNER_ID, finalized::incrementAndGet);

        assertThat(finalized.get()).isZero();
        assertThat(taskManager.isCancelled(TASK_ID)).isFalse();
    }

    @Test
    @SuppressWarnings("unchecked")
    void shouldIgnoreNonOwnerBroadcastBeforeRegister() {
        taskManager.subscribe();
        ArgumentCaptor<MessageListener<String>> receiver =
                ArgumentCaptor.forClass(MessageListener.class);
        verify(topic).addListener(eq(String.class), receiver.capture());

        receiver.getValue().onMessage(CANCEL_TOPIC, TASK_ID + "|" + OTHER_ID);

        AtomicInteger finalized = new AtomicInteger();
        taskManager.register(TASK_ID, OWNER_ID, finalized::incrementAndGet);
        assertThat(finalized.get()).isZero();
        assertThat(taskManager.isCancelled(TASK_ID)).isFalse();
    }

    @Test
    void shouldRunCancelActionOnceWhenBindHandleArrivesAfterLocalCancel() {
        AtomicInteger interrupted = new AtomicInteger();
        AtomicInteger finalized = new AtomicInteger();

        taskManager.register(TASK_ID, OWNER_ID, finalized::incrementAndGet);
        taskManager.cancel(TASK_ID);
        assertThat(finalized.get()).isOne();

        // 登记与上游订阅交接之间到达的取消：绑定中断动作时立即补跑，且只跑一次
        taskManager.bindHandle(TASK_ID, interrupted::incrementAndGet);
        taskManager.cancel(TASK_ID);

        assertThat(interrupted.get()).isOne();
        assertThat(finalized.get()).isOne();
    }

    @Test
    void shouldKeepOldLocalCancelFromCancellingNewTask() {
        AtomicInteger oldFinalized = new AtomicInteger();
        AtomicInteger newFinalized = new AtomicInteger();

        taskManager.register(TASK_ID, OWNER_ID, oldFinalized::incrementAndGet);
        taskManager.unregister(TASK_ID);
        // 旧任务结束之后才执行的本机断连回调
        taskManager.cancel(TASK_ID);

        taskManager.register(OTHER_TASK_ID, OWNER_ID, newFinalized::incrementAndGet);
        assertThat(newFinalized.get()).isZero();
        assertThat(taskManager.isCancelled(OTHER_TASK_ID)).isFalse();

        taskManager.cancel(OTHER_TASK_ID);
        assertThat(newFinalized.get()).isOne();
        assertThat(oldFinalized.get()).isZero();
    }
}
