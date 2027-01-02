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

import java.util.List;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ConcurrentMap;

/**
 * 工具执行线程 -> 流事件桥的来源旁路：agentscope ToolResultBlock 只承载文本，
 * 结构化来源按工具调用 ID 暂存在本轮，流收尾工具块时取走挂到 AgentBlock.sources。
 * 工具调用 ID 由模型提供，允许跨轮重复；暂存随本轮事实一起释放。
 */
public final class AgentToolSourceStash {

    /**
     * 触顶清空阈值：按异常中断缓慢积压的兜底量级，正常流量到不了这里
     */
    private static final int MAX_ENTRIES = 512;

    private final ConcurrentMap<String, List<AgentBlockSource>> stashedSources = new ConcurrentHashMap<>();

    public void put(String toolCallId, List<AgentBlockSource> sources) {
        if (toolCallId == null || toolCallId.isBlank() || sources == null || sources.isEmpty()) {
            return;
        }
        if (stashedSources.size() >= MAX_ENTRIES) {
            stashedSources.clear();
        }
        stashedSources.putIfAbsent(toolCallId, sources);
    }

    /**
     * 取出即移除：来源只被消费一次，取走的挂块，没取走的（流异常中断）就地作废
     */
    public List<AgentBlockSource> take(String toolCallId) {
        if (toolCallId == null || toolCallId.isBlank()) {
            return null;
        }
        List<AgentBlockSource> sources = stashedSources.remove(toolCallId);
        return sources == null || sources.isEmpty() ? null : sources;
    }
}
