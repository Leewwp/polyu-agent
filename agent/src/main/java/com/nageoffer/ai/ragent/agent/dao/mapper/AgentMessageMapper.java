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

package com.nageoffer.ai.ragent.agent.dao.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.nageoffer.ai.ragent.agent.dao.entity.AgentMessageDO;
import com.nageoffer.ai.ragent.agent.memory.AgentMemoryForget;
import org.apache.ibatis.annotations.Arg;
import org.apache.ibatis.annotations.ConstructorArgs;
import org.apache.ibatis.annotations.Options;
import org.apache.ibatis.annotations.Param;
import org.apache.ibatis.annotations.Select;
import org.apache.ibatis.annotations.Update;

import java.util.List;

public interface AgentMessageMapper extends BaseMapper<AgentMessageDO> {

    @Select("""
            SELECT m.id FROM t_agent_message m
            JOIN t_agent_conversation c ON c.conversation_id = m.conversation_id AND c.user_id = m.user_id
            WHERE m.user_id = #{userId} AND m.conversation_id = #{conversationId}
              AND m.role = 'user' AND m.deleted = 0 AND c.deleted = 0 AND m.memory_review = 'PENDING'
            ORDER BY m.id
            """)
    List<String> pendingForgetIds(@Param("userId") String userId, @Param("conversationId") String conversationId);

    String HELD_SOURCE_VERSION = "concat(m.xmin::text, ':', cursor_row.forget_message_id, ':', m.update_time::text)";
    String HELD_SOURCE_SCOPE = """
            FROM t_agent_message m
            JOIN t_agent_conversation c ON c.conversation_id = m.conversation_id AND c.user_id = m.user_id
            JOIN t_agent_memory_cursor cursor_row ON cursor_row.user_id = m.user_id
            WHERE m.user_id = #{userId} AND m.conversation_id = #{conversationId}
              AND m.role = 'user' AND m.deleted = 0 AND c.deleted = 0
              AND m.content IS NOT NULL
            """;
    String HELD_SOURCE_ACTIVE = """
              AND (cursor_row.forget_message_id IS NULL OR m.id > cursor_row.forget_message_id
                   OR m.memory_review IN ('REOPENED_ADD', 'REOPENED_REPLACE'))
            """;

    @ConstructorArgs({
            @Arg(column = "id", javaType = String.class),
            @Arg(column = "version", javaType = String.class)
    })
    @Select("SELECT m.id, " + HELD_SOURCE_VERSION + " AS version " + HELD_SOURCE_SCOPE + """
              AND m.memory_review = #{reviewType}
              AND (m.memory_review = 'HELD_CONFLICT' OR cursor_row.forget_message_id IS NULL
                   OR m.id > cursor_row.forget_message_id OR m.memory_review IN ('REOPENED_ADD', 'REOPENED_REPLACE'))
            ORDER BY m.id
            """)
    List<AgentMemoryForget.HeldWrite> heldWriteIds(@Param("userId") String userId,
                                               @Param("conversationId") String conversationId,
                                               @Param("reviewType") String reviewType);

    @ConstructorArgs({
            @Arg(column = "id", javaType = String.class),
            @Arg(column = "version", javaType = String.class),
            @Arg(column = "content", javaType = String.class)
    })
    @Select("SELECT m.id, " + HELD_SOURCE_VERSION + " AS version, m.content "
            + HELD_SOURCE_SCOPE + HELD_SOURCE_ACTIVE + " AND m.id = #{messageId} AND m.memory_review = #{reviewType}")
    AgentMemoryForget.Source heldSource(@Param("userId") String userId, @Param("conversationId") String conversationId,
                                       @Param("messageId") String messageId, @Param("reviewType") String reviewType);

    @Select("""
            SELECT unnest(string_to_array(m.memory_review_targets, ','))
            """ + HELD_SOURCE_SCOPE + """
              AND m.id = #{messageId} AND m.memory_review IN ('HELD_REPLACE','REOPENED_REPLACE','EXPIRED_REPLACE')
            """)
    List<String> replacementTargets(@Param("userId") String userId, @Param("conversationId") String conversationId,
                                    @Param("messageId") String messageId);

    @ConstructorArgs({
            @Arg(column = "id", javaType = String.class),
            @Arg(column = "version", javaType = String.class),
            @Arg(column = "action", javaType = AgentMemoryForget.Action.class)
    })
    @Select("SELECT m.id, " + HELD_SOURCE_VERSION + " AS version, "
            + "CASE WHEN m.memory_review = 'EXPIRED_ADD' THEN 'REMEMBER' ELSE 'REPLACE' END AS action "
            + HELD_SOURCE_SCOPE + " AND m.memory_review IN ('EXPIRED_ADD','EXPIRED_REPLACE') ORDER BY m.id")
    List<AgentMemoryForget.ExpiredWrite> expiredWrites(@Param("userId") String userId,
                                                     @Param("conversationId") String conversationId);

    @Select("SELECT " + HELD_SOURCE_VERSION + HELD_SOURCE_SCOPE
            + " AND m.id = #{messageId} AND m.memory_review = #{reviewType}")
    String heldVersion(@Param("userId") String userId, @Param("conversationId") String conversationId,
                       @Param("messageId") String messageId, @Param("reviewType") String reviewType);

    @Update("""
            UPDATE t_agent_message
            SET memory_review = CASE
                WHEN memory_review IN ('HELD_ADD','REOPENED_ADD') THEN 'EXPIRED_ADD'
                ELSE 'EXPIRED_REPLACE' END
            WHERE user_id = #{userId} AND role = 'user' AND deleted = 0
              AND memory_review IN ('HELD_ADD','HELD_REPLACE','REOPENED_ADD','REOPENED_REPLACE')
              AND id <= (SELECT forget_message_id FROM t_agent_memory_cursor WHERE user_id = #{userId})
            """)
    int expireHeldWrites(@Param("userId") String userId);

    @Select("""
            SELECT COALESCE(m.memory_review, '') FROM t_agent_message m
            JOIN t_agent_conversation c ON c.conversation_id = m.conversation_id AND c.user_id = m.user_id
            WHERE m.user_id = #{userId} AND m.conversation_id = #{conversationId}
              AND m.id = #{messageId} AND m.role = 'user' AND m.deleted = 0 AND c.deleted = 0
            FOR UPDATE OF m, c
            """)
    String lockForgetStatus(@Param("userId") String userId, @Param("conversationId") String conversationId,
                            @Param("messageId") String messageId);

    @Select("""
            SELECT memory_review FROM t_agent_message
            WHERE user_id = #{userId} AND id = #{messageId} AND role = 'user' AND deleted = 0
            """)
    String memoryReviewStatus(@Param("userId") String userId, @Param("messageId") String messageId);

    @Select("""
            SELECT EXISTS (
                SELECT 1 FROM t_agent_message
                WHERE user_id = #{userId} AND (memory_review IS NOT NULL OR memory_review_targets IS NOT NULL)
            )
            """)
    @Options(useCache = false, flushCache = Options.FlushCachePolicy.TRUE)
    boolean hasMemoryReview(@Param("userId") String userId);

    record PendingForgetRow(String conversationId, String messageId, String targets) {
    }

    @ConstructorArgs({
            @Arg(column = "conversation_id", javaType = String.class),
            @Arg(column = "id", javaType = String.class),
            @Arg(column = "memory_review_targets", javaType = String.class)
    })
    @Select("""
            SELECT m.conversation_id, m.id, m.memory_review_targets
            FROM t_agent_message m
            JOIN t_agent_conversation c ON c.conversation_id = m.conversation_id AND c.user_id = m.user_id
            WHERE m.user_id = #{userId} AND m.role = 'user'
              AND m.deleted = 0 AND c.deleted = 0 AND m.memory_review = 'PENDING'
            ORDER BY m.id
            """)
    List<PendingForgetRow> activeForgetRequests(@Param("userId") String userId);

    @Update("""
            UPDATE t_agent_message
            SET memory_review = #{status}
            WHERE user_id = #{userId} AND id = #{messageId} AND role = 'user' AND deleted = 0
              AND memory_review = #{expected}
            """)
    int reopenWrite(@Param("userId") String userId, @Param("messageId") String messageId,
                    @Param("expected") String expected, @Param("status") String status);

    @Update("""
            UPDATE t_agent_message
            SET memory_review = #{status}, memory_review_targets = #{targets,jdbcType=VARCHAR}
            WHERE user_id = #{userId} AND id = #{messageId} AND role = 'user' AND deleted = 0
              AND memory_review IS NOT DISTINCT FROM #{expected,jdbcType=VARCHAR}
            """)
    int markMemoryReview(@Param("userId") String userId, @Param("messageId") String messageId,
                         @Param("expected") String expected, @Param("status") String status, @Param("targets") String targets);
}
