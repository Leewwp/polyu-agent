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
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.stream.IntStream;

import static org.assertj.core.api.Assertions.assertThat;

class AgentToolSourceStashTest {

    private final AgentToolSourceStash stash = new AgentToolSourceStash();

    @Test
    void putThenTakeReturnsSourcesAndRemovesEntry() {
        List<AgentBlockSource> sources = List.of(AgentBlockSource.builder().docId("doc-1").docName("图书馆指南").excerpt("开放时间…").build());
        stash.put("call-1", sources);

        assertThat(stash.take("call-1")).isEqualTo(sources);
        // 取出即移除：第二次取为空
        assertThat(stash.take("call-1")).isNull();
    }

    @Test
    void blankKeyOrEmptySourcesIsIgnored() {
        stash.put(null, List.of(AgentBlockSource.builder().docId("doc-1").docName("n").excerpt("e").build()));
        stash.put(" ", List.of(AgentBlockSource.builder().docId("doc-1").docName("n").excerpt("e").build()));
        stash.put("call-2", List.of());

        assertThat(stash.take(null)).isNull();
        assertThat(stash.take(" ")).isNull();
        assertThat(stash.take("call-2")).isNull();
    }

    @Test
    void takeUnknownKeyReturnsNull() {
        assertThat(stash.take("no-such-call")).isNull();
    }

    @Test
    void overflowClearsAllEntries() {
        List<AgentBlockSource> sources = List.of(AgentBlockSource.builder().docId("doc-1").docName("n").excerpt("e").build());
        IntStream.rangeClosed(1, 512).forEach(i -> stash.put("call-" + i, sources));

        // 第 513 次 put 触顶清空：连最早那条也一起没了，只留新放进来的
        stash.put("call-513", sources);

        assertThat(stash.take("call-1")).isNull();
        assertThat(stash.take("call-513")).isEqualTo(sources);
    }

    @Test
    void lateSourcesWithTheSameCallIdStayInTheirOriginalRun() {
        AgentToolSourceStash laterRun = new AgentToolSourceStash();
        List<AgentBlockSource> oldSources = List.of(AgentBlockSource.builder().docId("old-doc").build());
        List<AgentBlockSource> newSources = List.of(AgentBlockSource.builder().docId("new-doc").build());
        laterRun.put("same-call", newSources);
        stash.put("same-call", oldSources);

        assertThat(laterRun.take("same-call")).isEqualTo(newSources);
        assertThat(laterRun.take("same-call")).isNull();
        assertThat(stash.take("same-call")).isEqualTo(oldSources);
    }

    @Test
    void overflowIsConfinedToTheRunAtCapacity() {
        AgentToolSourceStash other = new AgentToolSourceStash();
        List<AgentBlockSource> current = List.of(AgentBlockSource.builder().docId("current").build());
        List<AgentBlockSource> separate = List.of(AgentBlockSource.builder().docId("other").build());
        other.put("call-1", separate);
        IntStream.rangeClosed(1, 512).forEach(i -> stash.put("call-" + i, current));
        assertThat(stash.take("call-1")).isEqualTo(current);
        stash.put("call-1", current);
        stash.put("call-513", current);
        IntStream.rangeClosed(1, 512).forEach(i -> assertThat(stash.take("call-" + i)).isNull());
        assertThat(stash.take("call-513")).isEqualTo(current);
        assertThat(other.take("call-1")).isEqualTo(separate);
    }
}
