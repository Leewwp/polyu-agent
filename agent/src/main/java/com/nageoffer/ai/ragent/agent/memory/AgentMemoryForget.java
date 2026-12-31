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

package com.nageoffer.ai.ragent.agent.memory;

import jakarta.validation.Valid;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Size;

import java.util.List;

public final class AgentMemoryForget {

    private AgentMemoryForget() {
    }

    public record Request(@NotBlank @Size(max = 20) String conversationId,
                          @NotBlank @Size(max = 20) String messageId,
                          @NotNull Action action,
                          @NotNull @Size(max = 500) List<@NotNull @Valid Selection> targets,
                          @Valid Passage selection) {

        public Request(String conversationId, String messageId, Action action, List<Selection> targets) {
            this(conversationId, messageId, action, targets, null);
        }
    }

    public enum Action {
        FORGET, DECLINE, REMEMBER, REPLACE, REQUEST_FORGET, REOPEN_WRITE
    }

    public record Selection(@NotBlank @Size(max = 20) String id, @NotBlank @Size(max = 64) String version) {
    }

    public record Passage(@NotBlank @Size(max = 96) String version, Object start, Object end) {

        boolean hasOffsets() {
            return start instanceof Integer && end instanceof Integer;
        }

        String extract(String content) {
            if (content == null || !hasOffsets()) {
                return null;
            }
            int from = (int) start;
            int to = (int) end;
            if (from < 0 || to > content.length() || from >= to || to - from > 500
                    || splitsSurrogate(content, from) || splitsSurrogate(content, to)) {
                return null;
            }
            String value = content.substring(from, to);
            return value.codePoints().allMatch(cp -> Character.isWhitespace(cp) || Character.isSpaceChar(cp)) ? null : value;
        }

        private static boolean splitsSurrogate(String content, int index) {
            return index > 0 && index < content.length()
                    && Character.isHighSurrogate(content.charAt(index - 1))
                    && Character.isLowSurrogate(content.charAt(index));
        }
    }

    public record BlockingForget(String conversationId, String messageId) {
    }

    public record ExpiredWrite(String messageId, String version, Action action) {
    }

    public record HeldWrite(String messageId, String version) {
    }

    public record Source(String messageId, String version, String content) {
    }

    public record Pending(String messageId) {
    }

    public record Target(String id, String version, String content) {
    }

    public record View(boolean enabled, List<Pending> requests, List<Target> targets,
                       List<HeldWrite> heldWrites, List<HeldWrite> heldUpdates, List<HeldWrite> heldConflicts, Source source, BlockingForget blockingForget, List<ExpiredWrite> expiredWrites) {
    }

    public enum Status {
        FORGOTTEN, DECLINED, STALE, NOT_PENDING, BUSY, REMEMBERED, REPLACED, CONFLICT, FORGET_PENDING, FORGET_REQUESTED, WRITE_REOPENED, INVALID_SELECTION, CAPACITY_EXCEEDED
    }

    public record Resolution(Status status) {
    }
}
