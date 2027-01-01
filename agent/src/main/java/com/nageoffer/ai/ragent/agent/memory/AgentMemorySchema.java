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

import com.nageoffer.ai.ragent.agent.config.ConditionalOnAgentEngine;
import jakarta.annotation.PostConstruct;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.dao.DataAccessException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Component;

import java.util.List;

@Slf4j
@Component
@ConditionalOnAgentEngine
@RequiredArgsConstructor
class AgentMemorySchema {

    enum Layout {
        LEGACY, READY, UNSUPPORTED
    }

    private final JdbcTemplate jdbcTemplate;
    private final AgentMemoryProperties properties;
    private volatile boolean ready;

    @PostConstruct
    void verifyAtStartup() {
        if (!properties.isLongTermEnabled()) {
            return;
        }
        try {
            Inspection inspection = inspect();
            ready = inspection.layout() == Layout.READY;
            if (properties.isForgetConfirmationEnabled() && !ready) {
                throw new IllegalStateException("Memory confirmation requires the PostgreSQL memory review schema. Missing: "
                        + String.join(", ", inspection.missing()));
            }
            if (inspection.layout() == Layout.UNSUPPORTED) {
                log.warn("Long-term memory writes paused because the PostgreSQL memory schema is incomplete. Missing: {}",
                        inspection.missing());
            }
        } catch (DataAccessException e) {
            if (properties.isForgetConfirmationEnabled()) {
                throw new IllegalStateException("Cannot verify the PostgreSQL memory review schema", e);
            }
            log.warn("Could not verify the PostgreSQL memory schema at startup");
        }
    }

    boolean reviewColumnsKnown() {
        return ready;
    }

    Layout layoutForWrite() {
        if (ready) {
            return Layout.READY;
        }
        Layout layout = inspect().layout();
        ready = layout == Layout.READY;
        return layout;
    }

    private Inspection inspect() {
        List<String> missing = jdbcTemplate.queryForList("""
                SELECT requirement.relation_name || '.' || requirement.column_name
                       || CASE WHEN a.attname IS NOT NULL THEN ' (incompatible definition)' ELSE '' END
                FROM (VALUES
                    ('t_agent_message', 'id', NULL),
                    ('t_agent_message', 'user_id', NULL),
                    ('t_agent_message', 'conversation_id', NULL),
                    ('t_agent_message', 'role', NULL),
                    ('t_agent_message', 'content', NULL),
                    ('t_agent_message', 'deleted', NULL),
                    ('t_agent_message', 'create_time', NULL),
                    ('t_agent_message', 'update_time', NULL),
                    ('t_agent_message', 'memory_review', 'character varying(16)'),
                    ('t_agent_message', 'memory_review_targets', 'text'),
                    ('t_agent_memory_cursor', 'user_id', NULL),
                    ('t_agent_memory_cursor', 'last_message_id', NULL),
                    ('t_agent_memory_cursor', 'create_time', NULL),
                    ('t_agent_memory_cursor', 'update_time', NULL),
                    ('t_agent_memory_cursor', 'forget_message_id', 'character varying(20)'),
                    ('t_agent_conversation', 'conversation_id', NULL),
                    ('t_agent_conversation', 'user_id', NULL),
                    ('t_agent_conversation', 'deleted', NULL),
                    ('t_agent_memory', 'id', NULL),
                    ('t_agent_memory', 'user_id', NULL),
                    ('t_agent_memory', 'content', NULL),
                    ('t_agent_memory', 'source_type', NULL),
                    ('t_agent_memory', 'source_message_id', NULL),
                    ('t_agent_memory', 'expressed_at', NULL),
                    ('t_agent_memory', 'invalid_at', NULL),
                    ('t_agent_memory', 'create_time', NULL),
                    ('t_agent_memory', 'update_time', NULL)
                ) AS requirement(relation_name, column_name, column_type)
                LEFT JOIN pg_catalog.pg_attribute a
                  ON a.attrelid = pg_catalog.to_regclass(requirement.relation_name)
                  AND a.attname = requirement.column_name AND a.attnum > 0 AND NOT a.attisdropped
                LEFT JOIN pg_catalog.pg_type t ON t.oid = a.atttypid
                WHERE a.attname IS NULL OR (requirement.column_type IS NOT NULL
                    AND (pg_catalog.format_type(a.atttypid, a.atttypmod) <> requirement.column_type
                         OR a.attnotnull OR a.atthasdef OR a.attcollation <> t.typcollation))
                ORDER BY 1
                """, String.class);
        Layout layout = missing.isEmpty() ? Layout.READY : missing.equals(List.of(
                "t_agent_memory_cursor.forget_message_id", "t_agent_message.memory_review", "t_agent_message.memory_review_targets"))
                ? Layout.LEGACY : Layout.UNSUPPORTED;
        return new Inspection(layout, missing);
    }

    private record Inspection(Layout layout, List<String> missing) {
    }
}
