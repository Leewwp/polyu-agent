import * as React from "react";

import { ArrowUp, Loader2, Square } from "lucide-react";

import { useOptionalFeedLang } from "@/components/feed/feedLang";
import { useIsMobile } from "@/hooks/useIsMobile";
import { awaitingConfirm, useAgentChatStore } from "@/stores/agentChatStore";

// 无深度思考开关：Agent 自主规划是否思考
export function AgentChatInput({
  sessionId,
  sessionReady = true
}: {
  sessionId?: string;
  sessionReady?: boolean;
}) {
  const { lang } = useOptionalFeedLang();
  const zh = lang === "zh";
  const isComposingRef = React.useRef(false);
  const textareaRef = React.useRef<HTMLTextAreaElement | null>(null);
  // #136：增高封顶双档——mobile 约 120 / desktop 160；断点切换时 isMobile 翻转
  // 重建 adjustHeight 并经下方效应重跑，已展开的框立即按新档收放
  const isMobile = useIsMobile();
  const {
    sendMessage,
    setComposerDraft,
    consumeDraft,
    composerDraft,
    conversationStates,
    currentViewKey,
    isStreaming,
    isLoading,
    cancelRequested,
    cancelGeneration,
    inputFocusKey,
    draft,
    messages
  } = useAgentChatStore();
  const value = sessionId && sessionId !== currentViewKey
    ? conversationStates[sessionId]?.composerDraft ?? ""
    : composerDraft;
  // 挂起在写操作确认上时输入条让位：这会儿只有卡片上那两枚钮是有效的下一步
  const awaiting = awaitingConfirm(messages);
  const loadingHistory = isLoading && messages.length === 0;

  const focusInput = React.useCallback(() => {
    textareaRef.current?.focus({ preventScroll: true });
  }, []);

  const adjustHeight = React.useCallback(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, isMobile ? 120 : 160)}px`;
  }, [isMobile]);

  React.useEffect(() => {
    adjustHeight();
  }, [value, adjustHeight]);

  React.useEffect(() => {
    if (!inputFocusKey) return;
    focusInput();
  }, [inputFocusKey, focusInput]);

  // 空态示例问题：预填并聚焦 不直接发送
  React.useEffect(() => {
    if (sessionReady && draft && consumeDraft(draft, sessionId)) {
      focusInput();
    }
  }, [consumeDraft, draft, focusInput, sessionId, sessionReady]);

  const submit = async () => {
    if (!value.trim() || !sessionReady || loadingHistory || isStreaming || awaiting) return;
    const next = value;
    setComposerDraft("", sessionId);
    focusInput();
    await sendMessage(next);
    focusInput();
  };

  return (
    <div className="agent-composer">
      {/* 框内一行：文字弹性 钮贴底不跟着长 排布见 globals.css */}
      {/* 键位提示不常驻：Enter 发送试一次就会 不值框里一行 想找的人在钮上悬停能看到 */}
      <div className="agent-composer-box">
        <textarea
          ref={textareaRef}
          className="agent-composer-input"
          value={value}
          rows={1}
          placeholder={
            awaiting
              ? zh
                ? "请先在上方确认或取消该操作"
                : "Confirm or cancel the action above first"
              : zh
                ? "给 PolyUGuide 发送消息"
                : "Message PolyUGuide"
          }
          onChange={(event) => setComposerDraft(event.target.value, sessionId)}
          onCompositionStart={() => {
            isComposingRef.current = true;
          }}
          onCompositionEnd={() => {
            isComposingRef.current = false;
          }}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey) {
              const nativeEvent = event.nativeEvent as KeyboardEvent;
              if (nativeEvent.isComposing || isComposingRef.current || nativeEvent.keyCode === 229) {
                return;
              }
              event.preventDefault();
              void submit();
            }
          }}
          aria-label={zh ? "消息" : "Message"}
        />
        {/* 两态共用一枚圆钮：图标换 位置与尺寸不动 换态时框内不跳
            字换成图形后标签只剩无障碍名 title 顺带把上一轮删掉的键位提示接回来（只在悬停时占位） */}
        {sessionReady && isStreaming ? (
          <button
            type="button"
            className="agent-composer-btn"
            data-stop="true"
            data-stopping={cancelRequested ? "true" : undefined}
            aria-label={cancelRequested
              ? zh ? "正在停止" : "Stopping"
              : zh ? "停止生成" : "Stop generating"}
            aria-busy={cancelRequested}
            title={cancelRequested
              ? zh ? "正在停止…" : "Stopping…"
              : zh ? "停止生成" : "Stop generating"}
            disabled={cancelRequested}
            onClick={() => {
              cancelGeneration();
              focusInput();
            }}
          >
            {cancelRequested ? (
              <Loader2 className="h-4 w-4 motion-safe:animate-spin" />
            ) : (
              <Square className="h-3 w-3" fill="currentColor" strokeWidth={0} />
            )}
          </button>
        ) : (
          <button
            type="button"
            className="agent-composer-btn"
            aria-label={zh ? "发送" : "Send"}
            title={zh ? "发送（Enter）" : "Send (Enter)"}
            onClick={() => void submit()}
            aria-busy={loadingHistory}
            disabled={!sessionReady || loadingHistory || value.trim() === "" || awaiting}
          >
            <ArrowUp className="h-4 w-4" strokeWidth={2.5} />
          </button>
        )}
      </div>
      {/* 免责一行在框外：框里不摆第二行是因为没有真控件 这句有真职责 */}
      <p className="agent-composer-note" aria-live="polite">
        {!sessionReady
          ? zh ? "请等待会话确认后再发送" : "Wait for the conversation to be verified before sending"
          : cancelRequested
          ? zh ? "正在停止并保存已生成内容…" : "Stopping and saving generated content…"
          : loadingHistory
            ? zh ? "正在加载会话历史…" : "Loading conversation history…"
            : zh ? "内容由 AI 生成，请仔细甄别" : "AI-generated — verify important details"}
      </p>
    </div>
  );
}
