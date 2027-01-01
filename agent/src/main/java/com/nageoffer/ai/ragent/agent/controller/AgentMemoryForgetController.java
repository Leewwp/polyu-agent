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

package com.nageoffer.ai.ragent.agent.controller;

import com.nageoffer.ai.ragent.agent.config.ConditionalOnAgentEngine;
import com.nageoffer.ai.ragent.agent.memory.AgentMemoryForget;
import com.nageoffer.ai.ragent.agent.memory.AgentMemoryFlusher;
import com.nageoffer.ai.ragent.framework.context.LoginUser;
import com.nageoffer.ai.ragent.framework.context.UserContext;
import com.nageoffer.ai.ragent.framework.convention.Result;
import com.nageoffer.ai.ragent.framework.web.Results;
import com.nageoffer.ai.ragent.framework.exception.ClientException;
import com.nageoffer.ai.ragent.framework.exception.ServiceException;
import jakarta.validation.Valid;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.http.CacheControl;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

import java.util.Set;

@Slf4j
@RestController
@ConditionalOnAgentEngine
@RequiredArgsConstructor
public class AgentMemoryForgetController {

    private static final Set<String> ACCOUNT_ROLES = Set.of("admin", "user");

    private final AgentMemoryFlusher memoryFlusher;

    @GetMapping("/agent/v1/memory/forget/pending")
    public ResponseEntity<Result<AgentMemoryForget.View>> pending(@RequestParam String conversationId,
                                                                 @RequestParam(defaultValue = "false") boolean reveal,
                                                                 @RequestParam(required = false) String revealSource,
                                                                 @RequestParam(required = false) String revealUpdate) {
        String userId = accountId();
        if (conversationId.isBlank() || conversationId.length() > 20
                || (revealSource != null && (revealSource.isBlank() || revealSource.length() > 20 || reveal))
                || (revealUpdate != null && (revealUpdate.isBlank() || revealUpdate.length() > 20 || reveal || revealSource != null))) {
            throw new ClientException("会话参数不完整");
        }
        return ResponseEntity.ok().cacheControl(CacheControl.noStore())
                .body(Results.success(memoryFlusher.pendingForget(userId, conversationId, reveal, revealSource, revealUpdate)));
    }

    @PostMapping("/agent/v1/memory/forget/resolve")
    public ResponseEntity<Result<AgentMemoryForget.Resolution>> resolve(@Valid @RequestBody AgentMemoryForget.Request request) {
        String userId = accountId();
        try {
            var status = memoryFlusher.resolveForget(userId, request);
            return ResponseEntity.ok().cacheControl(CacheControl.noStore())
                    .body(Results.success(new AgentMemoryForget.Resolution(status)));
        } catch (RuntimeException e) {
            log.warn("记忆确认提交失败, action={}, 异常类型: {}", request.action(), e.getClass().getSimpleName());
            throw new ServiceException("无法确认记忆操作结果，请刷新后重试");
        }
    }

    private static String accountId() {
        LoginUser user = UserContext.requireUser();
        if (user.getRole() == null || !ACCOUNT_ROLES.contains(user.getRole()) || user.getUserId() == null) {
            throw new ClientException("请登录后管理长期记忆");
        }
        return user.getUserId();
    }
}
