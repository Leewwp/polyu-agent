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

import com.baomidou.mybatisplus.core.toolkit.Wrappers;
import com.nageoffer.ai.ragent.agent.config.ConditionalOnAgentEngine;
import com.nageoffer.ai.ragent.agent.dao.entity.AgentMemoryCursorDO;
import com.nageoffer.ai.ragent.agent.dao.entity.AgentMemoryDO;
import com.nageoffer.ai.ragent.agent.dao.entity.AgentMessageDO;
import com.nageoffer.ai.ragent.agent.dao.mapper.AgentMemoryCursorMapper;
import com.nageoffer.ai.ragent.agent.dao.mapper.AgentMemoryMapper;
import com.nageoffer.ai.ragent.agent.dao.mapper.AgentMessageMapper;
import com.nageoffer.ai.ragent.agent.enums.AgentMemorySourceType;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Component;
import org.springframework.transaction.annotation.Transactional;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.stream.Collectors;

/**
 * 长期记忆持久化层，主动整理与后台学习共用：读当前记忆与对话原文，以及唯一一份记忆写入逻辑
 * 后台消费游标的读写也在这里，但只有后台流程调用
 */
@Slf4j
@Component
@ConditionalOnAgentEngine
@RequiredArgsConstructor
public class AgentMemoryRepository {

    private static final String ROLE_USER = "user";
    private static final String ROLE_ASSISTANT = "assistant";

    private final AgentMemoryMapper memoryMapper;
    private final AgentMemoryCursorMapper cursorMapper;
    private final AgentMessageMapper messageMapper;
    private final AgentMemoryProperties memoryProperties;
    private final AgentMemorySchema memorySchema;

    /**
     * 注入用的记忆视图；开关关闭与读库异常一律回空快照，注入侧据此透传
     */
    public AgentMemorySnapshot loadSnapshot(String userId) {
        if (!memoryProperties.isLongTermEnabled()) {
            return AgentMemorySnapshot.empty();
        }
        try {
            return new AgentMemorySnapshot(listActiveItems(userId));
        } catch (Exception e) {
            log.warn("长期记忆读取失败, 本次不带记忆块, userId: {}，异常类型: {}", userId, e.getClass().getSimpleName());
            return AgentMemorySnapshot.empty();
        }
    }

    /**
     * 当前有效条目，按 create_time、id 升序：注入、仲裁、容量淘汰都按这个顺序
     */
    public List<AgentMemoryItem> listActiveItems(String userId) {
        return memoryMapper.selectList(Wrappers.lambdaQuery(AgentMemoryDO.class)
                        .eq(AgentMemoryDO::getUserId, userId)
                        .isNull(AgentMemoryDO::getInvalidAt)
                        .orderByAsc(AgentMemoryDO::getCreateTime)
                        .orderByAsc(AgentMemoryDO::getId))
                .stream()
                .map(row -> new AgentMemoryItem(row.getId(), row.getContent(), row.getSourceMessageId(), row.getExpressedAt()))
                .toList();
    }

    /**
     * 本轮请求那条用户发言，必须是该用户自己的用户消息，对不上返回 null
     */
    public AgentMessageDO loadUserMessage(String userId, String messageId) {
        return messageMapper.selectOne(Wrappers.lambdaQuery(AgentMessageDO.class)
                .eq(AgentMessageDO::getId, messageId)
                .eq(AgentMessageDO::getUserId, userId)
                .eq(AgentMessageDO::getRole, ROLE_USER));
    }

    /**
     * 同一对话里这条消息之前最近的几条完整消息，按先后返回，给主动整理理解指代
     */
    public List<AgentMessageDO> loadRecentBefore(String userId, String conversationId, String beforeMessageId, int limit) {
        List<AgentMessageDO> recent = new ArrayList<>(messageMapper.selectList(Wrappers.lambdaQuery(AgentMessageDO.class)
                .eq(AgentMessageDO::getUserId, userId)
                .eq(AgentMessageDO::getConversationId, conversationId)
                .in(AgentMessageDO::getRole, ROLE_USER, ROLE_ASSISTANT)
                .lt(AgentMessageDO::getId, beforeMessageId)
                .orderByDesc(AgentMessageDO::getId)
                .last("LIMIT " + limit)));
        Collections.reverse(recent);
        return recent;
    }

    /**
     * 后台游标：首次纳入时建，已有就不动；调用方须保证在本轮用户发言入库之前调用
     */
    public void ensureCursor(String userId) {
        if (cursorMapper.selectByUserId(userId) != null) {
            return;
        }
        var layout = memorySchema.layoutForWrite();
        if (layout == AgentMemorySchema.Layout.UNSUPPORTED
                || (!memoryProperties.isForgetConfirmationEnabled()
                    && (memoryMapper.hasConfirmedMemory(userId) || (layout == AgentMemorySchema.Layout.READY
                        && hasReviewData(userId))))) {
            return;
        }
        cursorMapper.insertIfAbsent(userId);
    }

    /**
     * 后台游标：只读既定游标，没有就返回 null，不在这里补建
     */
    public AgentMemoryCursorDO loadCursor(String userId) {
        return cursorMapper.selectByUserId(userId);
    }

    /**
     * 某条消息之后该用户的发言，跨会话按 id 升序，最多 limit 条；afterMessageId 为空即从第一条开始
     * 后台拿它取游标之后的待整理发言，主动整理拿它看请求之后用户又说了什么
     * id 是同长度的雪花串，字符串序即时间序
     */
    public List<AgentMessageDO> loadUserMessagesAfter(String userId, String afterMessageId, int limit) {
        return messageMapper.selectList(Wrappers.lambdaQuery(AgentMessageDO.class)
                .eq(AgentMessageDO::getUserId, userId)
                .eq(AgentMessageDO::getRole, ROLE_USER)
                .gt(afterMessageId != null, AgentMessageDO::getId, afterMessageId)
                .orderByAsc(AgentMessageDO::getId)
                .last("LIMIT " + limit));
    }

    /**
     * 理解本批发言所需的背景：各段对话分别取原文，去掉本批自己，再按消息先后合回一条
     * 背景不止于本批之前，本批发言之间的助手回复同样在内，但都不能当决策来源
     */
    public List<AgentMessageDO> loadBackground(String userId, List<AgentMessageDO> batch) {
        Map<String, List<AgentMessageDO>> byConversation = new LinkedHashMap<>();
        for (AgentMessageDO message : batch) {
            byConversation.computeIfAbsent(message.getConversationId(), key -> new ArrayList<>()).add(message);
        }
        List<AgentMessageDO> background = new ArrayList<>();
        for (List<AgentMessageDO> messages : byConversation.values()) {
            background.addAll(loadConversation(userId, messages));
        }
        Set<String> batchIds = new HashSet<>();
        batch.forEach(message -> batchIds.add(message.getId()));
        background.removeIf(message -> batchIds.contains(message.getId()));
        background.sort(Comparator.comparing(AgentMessageDO::getId));
        return background;
    }

    /**
     * 一段对话里的取数范围：从本批之前最近的那条用户发言（已整理过，连同它得到的助手回复作背景）取起，
     * 止于本批最后一条用户发言；那之后的助手回复是对新发言的回应，不拿来当新发言的依据
     */
    private List<AgentMessageDO> loadConversation(String userId, List<AgentMessageDO> batch) {
        String conversationId = batch.get(0).getConversationId();
        AgentMessageDO previousUser = messageMapper.selectOne(Wrappers.lambdaQuery(AgentMessageDO.class)
                .eq(AgentMessageDO::getUserId, userId)
                .eq(AgentMessageDO::getConversationId, conversationId)
                .eq(AgentMessageDO::getRole, ROLE_USER)
                .lt(AgentMessageDO::getId, batch.get(0).getId())
                .orderByDesc(AgentMessageDO::getId)
                .last("LIMIT 1"));
        return messageMapper.selectList(Wrappers.lambdaQuery(AgentMessageDO.class)
                .eq(AgentMessageDO::getUserId, userId)
                .eq(AgentMessageDO::getConversationId, conversationId)
                .in(AgentMessageDO::getRole, ROLE_USER, ROLE_ASSISTANT)
                .ge(previousUser != null, AgentMessageDO::getId, previousUser == null ? null : previousUser.getId())
                .le(AgentMessageDO::getId, batch.get(batch.size() - 1).getId())
                .orderByAsc(AgentMessageDO::getId));
    }

    /**
     * 主动整理的提交：只写本次记忆变更，不碰后台游标
     */
    @Transactional(rollbackFor = Exception.class)
    public boolean commitFlush(String userId, AgentMemoryEdit edit) {
        if (!lockForLegacyWrite(userId)) {
            return false;
        }
        applyEdit(userId, AgentMemorySourceType.FLUSH, edit);
        return true;
    }

    /**
     * 后台学习的提交：游标还停在 expectedCursor 才推进到 nextCursor，再写本批变更，两件事同一个事务
     * 游标没推动返回 false 且什么都没写
     */
    @Transactional(rollbackFor = Exception.class)
    public boolean commitBackground(String userId, String expectedCursor, String nextCursor, AgentMemoryEdit edit) {
        if (!lockForLegacyWrite(userId) || cursorMapper.advance(userId, expectedCursor, nextCursor) != 1) {
            return false;
        }
        applyEdit(userId, AgentMemorySourceType.BACKGROUND, edit);
        return true;
    }

    boolean legacyWriteBlocked(String userId) {
        return (memorySchema.reviewColumnsKnown() && hasReviewData(userId)) || memoryMapper.hasConfirmedMemory(userId);
    }

    private boolean lockForLegacyWrite(String userId) {
        if (!memoryProperties.isLongTermEnabled() || memoryProperties.isForgetConfirmationEnabled()) {
            return false;
        }
        // The row lock is shared with reviewed writes and confirmation on every instance.
        if (cursorMapper.lockUser(userId) == null) {
            // Normally created by the chat entry point; never seed an advanced cursor during a write.
            return false;
        }
        return switch (memorySchema.layoutForWrite()) {
            case LEGACY -> !memoryMapper.hasConfirmedMemory(userId);
            case READY -> !hasReviewData(userId) && !memoryMapper.hasConfirmedMemory(userId);
            case UNSUPPORTED -> false;
        };
    }

    private boolean hasReviewData(String userId) {
        return cursorMapper.forgetBoundary(userId) != null || messageMapper.hasMemoryReview(userId);
    }

    static final String PENDING = "PENDING";
    static final String HELD_WRITE = "HELD_WRITE";
    static final String HELD_ADD = "HELD_ADD";
    static final String HELD_REPLACE = "HELD_REPLACE";
    static final String HELD_CONFLICT = "HELD_CONFLICT";
    static final String REOPENED_ADD = "REOPENED_ADD";
    static final String REOPENED_REPLACE = "REOPENED_REPLACE";
    static final String EXPIRED_ADD = "EXPIRED_ADD";
    static final String EXPIRED_REPLACE = "EXPIRED_REPLACE";
    private static final String REPLACED = "REPLACED";
    private static final String REMEMBERED = "REMEMBERED";
    private static final String WRITE_DECLINED = "WRITE_DECLINED";
    private static final String FORGOTTEN = "FORGOTTEN";
    private static final String DECLINED = "DECLINED";

    public AgentMemoryForget.View pendingForget(String userId, String conversationId, boolean reveal,
                                                String revealSource, String revealUpdate) {
        if (revealSource != null) {
            return new AgentMemoryForget.View(true, List.of(), List.of(), List.of(), List.of(), List.of(),
                    heldSource(userId, conversationId, revealSource, HELD_ADD, REOPENED_ADD), null, List.of());
        }
        if (revealUpdate != null) {
            var source = heldSource(userId, conversationId, revealUpdate, HELD_REPLACE, REOPENED_REPLACE);
            if (source != null) {
                return new AgentMemoryForget.View(true, List.of(), replacementTargets(userId, conversationId, revealUpdate),
                        List.of(), List.of(), List.of(), source, null, List.of());
            }
            return new AgentMemoryForget.View(true, List.of(), List.of(), List.of(), List.of(), List.of(),
                    messageMapper.heldSource(userId, conversationId, revealUpdate, HELD_CONFLICT), null, List.of());
        }
        List<AgentMemoryForget.Pending> requests = messageMapper.pendingForgetIds(userId, conversationId)
                .stream().map(AgentMemoryForget.Pending::new).toList();
        var heldWrites = new ArrayList<>(messageMapper.heldWriteIds(userId, conversationId, HELD_ADD));
        heldWrites.addAll(messageMapper.heldWriteIds(userId, conversationId, REOPENED_ADD));
        var heldUpdates = new ArrayList<>(messageMapper.heldWriteIds(userId, conversationId, HELD_REPLACE));
        heldUpdates.addAll(messageMapper.heldWriteIds(userId, conversationId, REOPENED_REPLACE));
        var heldConflicts = messageMapper.heldWriteIds(userId, conversationId, HELD_CONFLICT);
        AgentMemoryForget.BlockingForget blocking = null;
        if (!heldWrites.isEmpty() || !heldUpdates.isEmpty()) {
            var active = messageMapper.activeForgetRequests(userId);
            if (!active.isEmpty()) {
                var first = active.get(0);
                blocking = new AgentMemoryForget.BlockingForget(first.conversationId(), first.messageId());
            }
        }
        return new AgentMemoryForget.View(true, requests,
                reveal && !requests.isEmpty() ? memoryMapper.forgetTargets(userId) : List.of(),
                heldWrites, heldUpdates, heldConflicts, null, blocking, messageMapper.expiredWrites(userId, conversationId));
    }

    private AgentMemoryForget.Source heldSource(String userId, String conversationId, String messageId,
                                               String initialState, String reopenedState) {
        var source = messageMapper.heldSource(userId, conversationId, messageId, initialState);
        return source != null ? source : messageMapper.heldSource(userId, conversationId, messageId, reopenedState);
    }

    private List<AgentMemoryForget.Target> replacementTargets(String userId, String conversationId, String messageId) {
        Set<String> candidateIds = new HashSet<>(messageMapper.replacementTargets(userId, conversationId, messageId));
        Set<String> protectedIds = forgetProtection(userId).targetIds();
        Set<String> eligible = listActiveItems(userId).stream()
                .filter(item -> candidateIds.contains(item.id()) && !protectedIds.contains(item.id())
                        && AgentMemoryReviewPlan.after(messageId, item.sourceMessageId()))
                .map(AgentMemoryItem::id)
                .collect(Collectors.toSet());
        return memoryMapper.forgetTargets(userId).stream().filter(target -> eligible.contains(target.id())).toList();
    }

    @Transactional(rollbackFor = Exception.class)
    public AgentMemoryForget.Status resolveForget(String userId, AgentMemoryForget.Request request) {
        lockMemoryWriter(userId);
        String state = messageMapper.lockForgetStatus(userId, request.conversationId(), request.messageId());
        if (request.action() == AgentMemoryForget.Action.REQUEST_FORGET) {
            return requestForget(userId, request.messageId(), state);
        }
        if (request.selection() != null) {
            return resolveHeldWrite(userId, request, state);
        }
        if (DECLINED.equals(state) && request.action() == AgentMemoryForget.Action.DECLINE) {
            return AgentMemoryForget.Status.DECLINED;
        }
        if (!PENDING.equals(state)) {
            return AgentMemoryForget.Status.NOT_PENDING;
        }
        if (request.action() == AgentMemoryForget.Action.DECLINE) {
            requireHit(messageMapper.markMemoryReview(userId, request.messageId(), PENDING, DECLINED, null), "取消待确认");
            return AgentMemoryForget.Status.DECLINED;
        }

        Map<String, String> versions = new LinkedHashMap<>();
        memoryMapper.forgetTargets(userId).forEach(target -> versions.put(target.id(), target.version()));
        if (request.targets().stream().anyMatch(target -> !Objects.equals(versions.get(target.id()), target.version()))) {
            return AgentMemoryForget.Status.STALE;
        }
        for (AgentMemoryForget.Selection target : request.targets()) {
            requireHit(memoryMapper.erase(userId, target.id(), target.version()), "确认遗忘");
        }
        requireHit(cursorMapper.advanceForgetBoundary(userId), "保存遗忘界线");
        messageMapper.expireHeldWrites(userId);
        requireHit(messageMapper.markMemoryReview(userId, request.messageId(), PENDING, FORGOTTEN, null), "结算待确认");
        return AgentMemoryForget.Status.FORGOTTEN;
    }

    private AgentMemoryForget.Status requestForget(String userId, String messageId, String state) {
        if (PENDING.equals(state)) {
            return AgentMemoryForget.Status.FORGET_REQUESTED;
        }
        if (!"".equals(state)) {
            return AgentMemoryForget.Status.NOT_PENDING;
        }
        if (!AgentMemoryReviewPlan.after(messageId, cursorMapper.forgetBoundary(userId))) {
            return AgentMemoryForget.Status.STALE;
        }
        requireHit(messageMapper.markMemoryReview(userId, messageId, null, PENDING, null), "请求确认遗忘");
        return AgentMemoryForget.Status.FORGET_REQUESTED;
    }

    private AgentMemoryForget.Status resolveHeldWrite(String userId, AgentMemoryForget.Request request, String state) {
        boolean expired = EXPIRED_ADD.equals(state) || EXPIRED_REPLACE.equals(state);
        if (expired) {
            return settleExpiredWrite(userId, request, state);
        }
        boolean supported = switch (request.action()) {
            case REMEMBER -> HELD_ADD.equals(state) || REOPENED_ADD.equals(state);
            case REPLACE -> HELD_REPLACE.equals(state) || REOPENED_REPLACE.equals(state);
            case DECLINE -> HELD_ADD.equals(state) || HELD_REPLACE.equals(state) || HELD_CONFLICT.equals(state)
                    || REOPENED_ADD.equals(state) || REOPENED_REPLACE.equals(state);
            case FORGET, REQUEST_FORGET, REOPEN_WRITE -> false;
        };
        if (!supported) {
            return AgentMemoryForget.Status.NOT_PENDING;
        }
        if (HELD_CONFLICT.equals(state)) {
            String version = messageMapper.heldVersion(userId, request.conversationId(), request.messageId(), HELD_CONFLICT);
            if (!request.selection().version().equals(version)) {
                return AgentMemoryForget.Status.STALE;
            }
            requireHit(messageMapper.markMemoryReview(userId, request.messageId(), HELD_CONFLICT, WRITE_DECLINED, null), "拒绝冲突记忆");
            return AgentMemoryForget.Status.DECLINED;
        }
        var source = messageMapper.heldSource(userId, request.conversationId(), request.messageId(), state);
        if (source == null || !source.version().equals(request.selection().version())) {
            return AgentMemoryForget.Status.STALE;
        }
        if (request.action() == AgentMemoryForget.Action.DECLINE) {
            requireHit(messageMapper.markMemoryReview(userId, source.messageId(), state, WRITE_DECLINED, null), "拒绝记忆选段");
            return AgentMemoryForget.Status.DECLINED;
        }
        if (!messageMapper.activeForgetRequests(userId).isEmpty()) {
            return AgentMemoryForget.Status.FORGET_PENDING;
        }
        String selected = request.selection().extract(source.content());
        if (selected == null) {
            return AgentMemoryForget.Status.INVALID_SELECTION;
        }
        if (request.action() == AgentMemoryForget.Action.REPLACE) {
            return replaceHeldItem(userId, request, source, selected, state);
        }
        List<String> contents = new ArrayList<>(listActiveItems(userId).stream().map(AgentMemoryItem::content).toList());
        if (!contents.contains(selected)) {
            contents.add(selected);
            if (AgentMemoryBlock.render(contents).length() > memoryProperties.resolveMemoryMaxChars()) {
                return AgentMemoryForget.Status.CAPACITY_EXCEEDED;
            }
            AgentMessageDO original = loadUserMessage(userId, source.messageId());
            insert(userId, new AgentMemoryEdit.Addition(selected, source.messageId(), original.getCreateTime()),
                    AgentMemorySourceType.CONFIRMED);
        }
        requireHit(messageMapper.markMemoryReview(userId, source.messageId(), state, REMEMBERED, null), "结算记忆选段");
        return AgentMemoryForget.Status.REMEMBERED;
    }

    private AgentMemoryForget.Status settleExpiredWrite(String userId, AgentMemoryForget.Request request, String state) {
        if (request.action() != AgentMemoryForget.Action.DECLINE && request.action() != AgentMemoryForget.Action.REOPEN_WRITE) {
            return AgentMemoryForget.Status.STALE;
        }
        String currentVersion = messageMapper.heldVersion(userId, request.conversationId(), request.messageId(), state);
        if (currentVersion == null || !currentVersion.equals(request.selection().version())) {
            return AgentMemoryForget.Status.STALE;
        }
        if (request.action() == AgentMemoryForget.Action.DECLINE) {
            requireHit(messageMapper.markMemoryReview(userId, request.messageId(), state, WRITE_DECLINED, null), "拒绝过期候选");
            return AgentMemoryForget.Status.DECLINED;
        }
        if (!messageMapper.activeForgetRequests(userId).isEmpty()) {
            return AgentMemoryForget.Status.FORGET_PENDING;
        }
        if (EXPIRED_REPLACE.equals(state) && replacementTargets(userId, request.conversationId(), request.messageId()).isEmpty()) {
            return AgentMemoryForget.Status.STALE;
        }
        requireHit(messageMapper.reopenWrite(userId, request.messageId(), state,
                EXPIRED_ADD.equals(state) ? REOPENED_ADD : REOPENED_REPLACE), "重新打开待确认候选");
        return AgentMemoryForget.Status.WRITE_REOPENED;
    }

    private AgentMemoryForget.Status replaceHeldItem(String userId, AgentMemoryForget.Request request,
                                                    AgentMemoryForget.Source source, String selected, String state) {
        var choice = request.targets().get(0);
        boolean matches = replacementTargets(userId, request.conversationId(), source.messageId()).stream()
                .anyMatch(target -> target.id().equals(choice.id()) && target.version().equals(choice.version()));
        if (!matches) {
            return AgentMemoryForget.Status.STALE;
        }
        List<String> others = new ArrayList<>(listActiveItems(userId).stream()
                .filter(item -> !item.id().equals(choice.id())).map(AgentMemoryItem::content).toList());
        if (others.contains(selected)) {
            return AgentMemoryForget.Status.CONFLICT;
        }
        others.add(selected);
        if (AgentMemoryBlock.render(others).length() > memoryProperties.resolveMemoryMaxChars()) {
            return AgentMemoryForget.Status.CAPACITY_EXCEEDED;
        }
        AgentMessageDO original = loadUserMessage(userId, source.messageId());
        if (memoryMapper.replace(userId, choice.id(), choice.version(), selected, source.messageId(), original.getCreateTime()) != 1) {
            return AgentMemoryForget.Status.STALE;
        }
        requireHit(messageMapper.markMemoryReview(userId, source.messageId(), state, REPLACED, null), "结算替换记忆");
        return AgentMemoryForget.Status.REPLACED;
    }

    record Review(String messageId, String status, List<String> targetIds) {
    }

    String memoryReviewStatus(String userId, String messageId) {
        return messageMapper.memoryReviewStatus(userId, messageId);
    }

    record ForgetProtection(String boundary, List<AgentMessageMapper.PendingForgetRow> pending) {

        Set<String> targetIds() {
            return pending.stream()
                    .filter(request -> request.targets() != null)
                    .flatMap(request -> Arrays.stream(request.targets().split(",")))
                    .collect(Collectors.toSet());
        }
    }

    ForgetProtection forgetProtection(String userId) {
        return new ForgetProtection(cursorMapper.forgetBoundary(userId), messageMapper.activeForgetRequests(userId));
    }

    @Transactional(rollbackFor = Exception.class)
    public boolean commitReviewedFlush(String userId, AgentMemoryEdit edit, List<Review> reviews,
                                       ForgetProtection expectedProtection) {
        lockMemoryWriter(userId);
        if (!expectedProtection.equals(forgetProtection(userId))) {
            return false;
        }
        String consumed = loadCursor(userId).getLastMessageId();
        if (reviews.stream().anyMatch(review -> (EXPIRED_ADD.equals(review.status()) || EXPIRED_REPLACE.equals(review.status()))
                && !AgentMemoryReviewPlan.after(review.messageId(), consumed))) {
            return false;
        }
        saveReviews(userId, reviews);
        applyEdit(userId, AgentMemorySourceType.FLUSH, edit);
        return true;
    }

    @Transactional(rollbackFor = Exception.class)
    public boolean commitReviewedBackground(String userId, String expectedCursor, String nextCursor,
                                             AgentMemoryEdit edit, List<Review> reviews, ForgetProtection expectedProtection) {
        lockMemoryWriter(userId);
        if (!expectedProtection.equals(forgetProtection(userId)) || cursorMapper.advance(userId, expectedCursor, nextCursor) != 1) {
            return false;
        }
        saveReviews(userId, reviews);
        applyEdit(userId, AgentMemorySourceType.BACKGROUND, edit);
        return true;
    }

    private void lockMemoryWriter(String userId) {
        cursorMapper.insertIfAbsent(userId);
        if (cursorMapper.lockUser(userId) == null) {
            throw new IllegalStateException("长期记忆游标不可用");
        }
    }

    private void saveReviews(String userId, List<Review> reviews) {
        for (Review review : reviews) {
            requireHit(messageMapper.markMemoryReview(userId, review.messageId(), null, review.status(),
                    review.targetIds().isEmpty() ? null : String.join(",", review.targetIds())), "记录待确认");
        }
    }

    /**
     * 记忆写入只有这一份，运行在调用方的事务里；任何一步落空都抛出，整批回滚
     */
    private void applyEdit(String userId, AgentMemorySourceType sourceType, AgentMemoryEdit edit) {
        for (String id : edit.deleteIds()) {
            requireHit(memoryMapper.invalidate(userId, id), "删除 " + id);
        }
        for (AgentMemoryEdit.Update update : edit.updates()) {
            requireHit(memoryMapper.updateContent(userId, update.id(), update.content(), sourceType.name(),
                    update.sourceMessageId(), update.expressedAt()), "修改 " + update.id());
        }
        for (AgentMemoryEdit.Addition addition : edit.additions()) {
            insert(userId, addition, sourceType);
        }
    }

    private void insert(String userId, AgentMemoryEdit.Addition addition, AgentMemorySourceType sourceType) {
        int insert = memoryMapper.insert(AgentMemoryDO.builder()
                .userId(userId)
                .content(addition.content())
                .sourceType(sourceType.name())
                .sourceMessageId(addition.sourceMessageId())
                .expressedAt(addition.expressedAt())
                .build());
        requireHit(insert, "新增");
    }

    /**
     * 条件更新没命中，说明目标不存在、不属于该用户或已经失效，这批不能只写一半
     */
    private static void requireHit(int actual, String what) {
        if (actual != 1) {
            throw new IllegalStateException("长期记忆" + what + "影响行数 " + actual + ", 预期 1");
        }
    }
}
