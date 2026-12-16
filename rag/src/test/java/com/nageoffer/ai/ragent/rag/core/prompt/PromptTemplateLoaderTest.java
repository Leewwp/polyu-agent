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

package com.nageoffer.ai.ragent.rag.core.prompt;

import org.junit.jupiter.api.Test;
import org.springframework.core.io.DefaultResourceLoader;

import java.net.URL;
import java.net.URLClassLoader;
import java.util.Map;
import java.util.concurrent.atomic.AtomicReference;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertSame;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class PromptTemplateLoaderTest {

    private static final String TEMPLATE = "prompt/user-question-rewrite.st";
    private static final String SECTIONS = "prompt/context-format.st";

    /**
     * 线程上下文类加载器看不到模板时仍能读到：fat JAR 下由 ForkJoinPool.commonPool 派生的线程，
     * 上下文类加载器是系统类加载器，看不到嵌套 jar 里的模板
     */
    @Test
    void loadsTemplateWhenContextClassLoaderCannotSeeIt() throws Exception {
        AtomicReference<Boolean> visibleToContext = new AtomicReference<>();
        AtomicReference<String> content = new AtomicReference<>();
        AtomicReference<Throwable> failure = new AtomicReference<>();
        try (URLClassLoader blind = new URLClassLoader(new URL[0], null)) {
            Thread thread = new Thread(() -> {
                try {
                    visibleToContext.set(new DefaultResourceLoader().getResource("classpath:" + TEMPLATE).exists());
                    content.set(new PromptTemplateLoader().load(TEMPLATE));
                } catch (Throwable e) {
                    failure.set(e);
                }
            });
            thread.setContextClassLoader(blind);
            thread.start();
            thread.join();
        }
        assertNull(failure.get());
        assertFalse(visibleToContext.get());
        assertFalse(content.get().isBlank());
    }

    @Test
    void acceptsPlainPathAndClasspathPrefix() {
        PromptTemplateLoader loader = new PromptTemplateLoader();
        String plain = loader.load(TEMPLATE);
        String prefixed = loader.load("classpath:" + TEMPLATE);

        assertEquals(plain, prefixed);
        assertFalse(prefixed.isBlank());
    }

    @Test
    void readsUtf8ContentWithoutMojibake() {
        String content = new PromptTemplateLoader().load(TEMPLATE);

        assertTrue(content.contains("查询改写助手"));
        assertTrue(content.contains("sub_questions"));
    }

    @Test
    void loadsAndRendersSections() {
        PromptTemplateLoader loader = new PromptTemplateLoader();

        String section = loader.loadSection(SECTIONS, "sub-question-kb-wrapper");
        assertTrue(section.contains("<document index=\"{index}\">"));
        assertTrue(section.contains("{context}"));

        String rendered = loader.renderSection(SECTIONS, "single-question", Map.of("question", "什么时候开学？"));
        assertEquals("<question>什么时候开学？</question>", rendered);
    }

    @Test
    void cachesLoadedTemplate() {
        PromptTemplateLoader loader = new PromptTemplateLoader();

        assertSame(loader.load(TEMPLATE), loader.load(TEMPLATE));
        assertSame(loader.loadSection(SECTIONS, "kb-doc-block"), loader.loadSection(SECTIONS, "kb-doc-block"));
    }

    @Test
    void reportsMissingTemplateAndMissingSection() {
        PromptTemplateLoader loader = new PromptTemplateLoader();

        IllegalStateException missing = assertThrows(IllegalStateException.class,
                () -> loader.load("prompt/no-such-template.st"));
        assertTrue(missing.getMessage().contains("prompt/no-such-template.st"));
        assertThrows(IllegalArgumentException.class, () -> loader.load("  "));
        assertThrows(IllegalStateException.class, () -> loader.loadSection(SECTIONS, "no-such-section"));
    }
}
