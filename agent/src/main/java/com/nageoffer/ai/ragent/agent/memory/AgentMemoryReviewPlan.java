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

import com.nageoffer.ai.ragent.agent.dao.entity.AgentMessageDO;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.stream.Collectors;

record AgentMemoryReviewPlan(AgentMemoryEdit edit, List<AgentMemoryRepository.Review> reviews) {

    static AgentMemoryReviewPlan build(List<AgentMemoryItem> active, List<AgentMessageDO> sources,
                                        AgentMemoryJudgement judgement, AgentMemoryRepository.ForgetProtection protection,
                                        String consumedCursor, int maxChars) {
        Map<String, AgentMemoryItem> byId = active.stream()
                .collect(Collectors.toMap(AgentMemoryItem::id, item -> item));
        Set<String> sourceIds = sources.stream().map(AgentMessageDO::getId).collect(Collectors.toSet());
        Map<String, Set<String>> forget = new LinkedHashMap<>();
        for (String id : judgement.forgetMessageIds()) {
            if (sourceIds.contains(id)) {
                forget.computeIfAbsent(id, key -> new HashSet<>());
            }
        }
        for (AgentMemoryDecision decision : judgement.decisions()) {
            if (decision.action() == AgentMemoryDecision.Action.DELETE && sourceIds.contains(decision.sourceMessageId())) {
                Set<String> candidates = forget.computeIfAbsent(decision.sourceMessageId(), key -> new HashSet<>());
                if (byId.containsKey(decision.targetId())) {
                    candidates.add(decision.targetId());
                }
            }
        }
        String boundary = protection.boundary();
        boolean requireReview = boundary != null || !protection.pending().isEmpty() || !forget.isEmpty();
        Set<String> protectedTargets = new HashSet<>(protection.targetIds());
        forget.values().forEach(protectedTargets::addAll);
        Set<String> protectedFromEviction = requireReview ? byId.keySet() : Set.of();

        List<AgentMemoryDecision> writable = new ArrayList<>();
        Set<String> held = new HashSet<>();
        Set<String> selectable = new HashSet<>();
        Set<String> conflicts = new HashSet<>();
        Map<String, Set<String>> replacements = new LinkedHashMap<>();
        Set<String> addingSources = judgement.decisions().stream()
                .filter(decision -> decision.action() == AgentMemoryDecision.Action.ADD)
                .map(AgentMemoryDecision::sourceMessageId)
                .collect(Collectors.toSet());
        Set<String> modifyingSources = judgement.decisions().stream()
                .filter(decision -> decision.action() != AgentMemoryDecision.Action.ADD)
                .map(AgentMemoryDecision::sourceMessageId)
                .collect(Collectors.toSet());
        for (AgentMemoryDecision decision : judgement.decisions()) {
            String source = decision.sourceMessageId();
            if (!sourceIds.contains(source) || forget.containsKey(source) || decision.action() == AgentMemoryDecision.Action.DELETE) {
                continue;
            }
            boolean mixed = addingSources.contains(source) && modifyingSources.contains(source);
            boolean newerThanForget = after(source, boundary);
            boolean unprocessedAtForget = !newerThanForget && after(source, consumedCursor);
            if (requireReview && (newerThanForget || unprocessedAtForget) && mixed) {
                conflicts.add(source);
                continue;
            }
            AgentMemoryItem target = byId.get(decision.targetId());
            if (decision.action() == AgentMemoryDecision.Action.ADD) {
                if (!requireReview) {
                    writable.add(decision);
                } else if ((newerThanForget || unprocessedAtForget) && !modifyingSources.contains(source)) {
                    selectable.add(source);
                } else {
                    held.add(source);
                }
            } else if (target != null && !protectedTargets.contains(target.id())
                    && after(source, target.sourceMessageId()) && newerThanForget
                    && (!requireReview || target.content().equals(decision.content()))) {
                writable.add(decision);
            } else if (requireReview && (newerThanForget || unprocessedAtForget)) {
                if (target != null && !protectedTargets.contains(target.id()) && after(source, target.sourceMessageId())) {
                    replacements.computeIfAbsent(source, key -> new HashSet<>()).add(target.id());
                } else {
                    conflicts.add(source);
                }
            } else {
                held.add(source);
            }
        }

        writable.removeIf(decision -> conflicts.contains(decision.sourceMessageId())
                || replacements.containsKey(decision.sourceMessageId()));
        List<AgentMemoryRepository.Review> reviews = new ArrayList<>();
        forget.forEach((source, targets) -> reviews.add(new AgentMemoryRepository.Review(
                source, AgentMemoryRepository.PENDING, targets.stream().sorted().toList())));
        held.forEach(source -> reviews.add(new AgentMemoryRepository.Review(
                source, AgentMemoryRepository.HELD_WRITE, List.of())));
        selectable.forEach(source -> reviews.add(new AgentMemoryRepository.Review(
                source, after(source, boundary) ? AgentMemoryRepository.HELD_ADD : AgentMemoryRepository.EXPIRED_ADD,
                List.of())));
        replacements.forEach((source, targets) -> {
            if (!conflicts.contains(source)) {
                reviews.add(new AgentMemoryRepository.Review(
                        source, after(source, boundary) ? AgentMemoryRepository.HELD_REPLACE : AgentMemoryRepository.EXPIRED_REPLACE,
                        targets.stream().sorted().toList()));
            }
        });
        conflicts.forEach(source -> reviews.add(new AgentMemoryRepository.Review(
                source, AgentMemoryRepository.HELD_CONFLICT, List.of())));
        AgentMemoryEdit edit = AgentMemoryEdit.plan(active, writable, maxChars, protectedFromEviction);
        return new AgentMemoryReviewPlan(edit, List.copyOf(reviews));
    }

    boolean needsConfirmation() {
        return reviews.stream().anyMatch(review -> AgentMemoryRepository.PENDING.equals(review.status()));
    }

    boolean needsPassageSelection() {
        return reviews.stream().anyMatch(review -> AgentMemoryRepository.HELD_ADD.equals(review.status())
                || AgentMemoryRepository.EXPIRED_ADD.equals(review.status()));
    }

    boolean needsUpdateReview() {
        return reviews.stream().anyMatch(review -> AgentMemoryRepository.HELD_REPLACE.equals(review.status())
                || AgentMemoryRepository.EXPIRED_REPLACE.equals(review.status())
                || AgentMemoryRepository.HELD_CONFLICT.equals(review.status()));
    }

    static boolean after(String source, String boundary) {
        return boundary == null || source.compareTo(boundary) > 0;
    }
}
