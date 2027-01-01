import axios from "axios";
import { create } from "zustand";
import { toast } from "sonner";
import { format } from "date-fns";

import type {
  AgentBlockUpdate,
  AgentBlockUI,
  AgentCompletionPayload,
  AgentConfirmPayload,
  AgentHintPayload,
  AgentMessage,
  AgentMessageDelta,
  AgentMetaPayload,
  AgentRawFrame,
  AgentSession
} from "@/types/agent";
import {
  batchDeleteAgentSessions,
  deleteAgentSession,
  listAgentMessages,
  listAgentSessions,
  renameAgentSession,
  stopAgentTask
} from "@/services/agentService";
import type { AgentShareScope } from "@/services/agentShareService";
import { classifyChatError } from "@/utils/chatErrors";
import { errorTextFor, toastErrorUnlessShown } from "@/utils/requestError";
import { createAgentStreamResponse } from "@/hooks/useAgentStream";
import {
  applyConfirmStatus,
  applyTextBlockSeal,
  applyToolFrame,
  replayBlock,
  settleToolBlocks,
  toHms
} from "@/lib/agentTimeline";

type ExampleDraft = { text: string };

interface AgentChatState {
  sessions: AgentSession[];
  currentViewKey: string;
  conversationStates: Record<string, AgentConversationState>;
  currentSessionId: string | null;
  messages: AgentMessage[];
  composerDraft: string;
  // #140 旧内容清零（N6）：messages 归属的会话——与 messages 同一 set 原子同置；
  // 页面只在 messagesSessionId===URL sessionId 时渲染消息列，深链归属确认前
  // 与切换加载期间都不再闪现上一会话正文
  messagesSessionId: string | null;
  // 消息加载态（loadMessages 专用；L33 与会话列表加载拆分）
  isLoading: boolean;
  sessionsLoaded: boolean;
  // 会话列表加载态（L33 拆分面）：loadSessions 专用，不再染指 isLoading
  sessionsLoading: boolean;
  // 会话列表加载失败文案（L32：null=无错误；非空=列表不可信——深链不得据此判「会话不存在」踢回）
  sessionsError: string | null;
  inputFocusKey: number;
  // 欢迎页示例问题点击后预填输入框 key 保证同文重复点击也能触发
  draft: ExampleDraft | null;
  isStreaming: boolean;
  isCreatingNew: boolean;
  streamTaskId: string | null;
  streamAbort: (() => void) | null;
  streamingMessageId: string | null;
  // 当前接收增量的文本块 工具事件与换段都会将其封口
  streamOpenBlockId: number | null;
  cancelRequested: boolean;
  // 原始帧抽屉：本次连接收到的全部 SSE 帧 换会话即清
  frames: AgentRawFrame[];
  // 游客配额超限（agent 链 guard 拒绝走 SSE error 事件→onError 分类 quota）——
  // AgentChatPage 据此弹 LoginPromptModal（与 workflow 链 ChatQuotaModal 同语义）
  quotaError: string | null;
  dismissQuotaError: () => void;
  // #311 分享弹窗两档：null=关。defaultScope 由入口决定（顶栏=full /
  // 答案 Turn footer=selection）；anchorAssistantMessageId 答案入口自带（String，
  // 预勾种子——弹窗内可取消可加选）。换会话即关（挂旧会话的分享窗不可留）
  shareDialog: { defaultScope: AgentShareScope; anchorAssistantMessageId?: string } | null;
  openShareDialog: (init: { defaultScope: AgentShareScope; anchorAssistantMessageId?: string }) => void;
  closeShareDialog: () => void;
  loadSessions: () => Promise<void>;
  // force 用于回查：绕开「已在本会话且有消息就不拉」的早退，拿服务端的说法覆盖本地
  loadMessages: (sessionId: string, force?: boolean, activate?: boolean) => Promise<void>;
  renameSession: (sessionId: string, title: string) => Promise<void>;
  deleteSession: (sessionId: string) => Promise<void>;
  batchDeleteSessions: (sessionIds: string[]) => Promise<void>;
  startNewChat: () => void;
  updateSessionTitle: (sessionId: string, title: string) => void;
  setDraft: (text: string) => void;
  consumeDraft: (draft: ExampleDraft, sessionId?: string) => boolean;
  setComposerDraft: (value: string, sessionId?: string) => void;
  toggleBlockOpen: (messageId: string, blockId: number) => void;
  sendMessage: (question: string) => Promise<void>;
  confirmPendingTool: (messageId: string, blockId: number, approved: boolean) => Promise<void>;
  cancelGeneration: () => void;
  reset: () => void;
}

const VIEW_FIELDS = [
  "currentSessionId", "messages", "composerDraft", "isLoading", "isCreatingNew", "isStreaming",
  "streamTaskId", "streamAbort", "streamingMessageId", "streamOpenBlockId",
  "cancelRequested", "frames"
] as const;
type AgentConversationState = Pick<AgentChatState, (typeof VIEW_FIELDS)[number]>;
let viewSeq = 0;
const newViewKey = () => `draft:${++viewSeq}`;

function pickView(state: AgentChatState): AgentConversationState {
  return Object.fromEntries(VIEW_FIELDS.map((field) => [field, state[field]])) as AgentConversationState;
}

function emptyView(currentSessionId: string | null = null): AgentConversationState {
  return {
    currentSessionId, messages: [], composerDraft: "", isLoading: false, isCreatingNew: !currentSessionId,
    isStreaming: false, streamTaskId: null, streamAbort: null, streamingMessageId: null,
    streamOpenBlockId: null, cancelRequested: false, frames: []
  };
}

// 挂起中的会话只有确认与取消两条出路 新提问会被后端挡下 前端先自查免得白跑一趟
export function awaitingConfirm(messages: AgentMessage[]): boolean {
  const last = messages[messages.length - 1];
  return last?.role === "assistant" && last.messageStatus === "AWAITING_CONFIRM";
}

let blockSeq = 0;
const nextBlockId = () => ++blockSeq;

let frameSeq = 0;
// 原始帧上限：超长会话防内存膨胀 抽屉是调试面 截尾可接受
const MAX_FRAMES = 2000;

function nowHms() {
  return format(new Date(), "HH:mm:ss");
}

function upsertSession(sessions: AgentSession[], next: AgentSession) {
  const index = sessions.findIndex((session) => session.id === next.id);
  const updated = [...sessions];
  if (index >= 0) {
    updated[index] = { ...sessions[index], ...next };
  } else {
    updated.unshift(next);
  }
  return updated.sort((a, b) => {
    const timeA = a.lastTime ? new Date(a.lastTime).getTime() : 0;
    const timeB = b.lastTime ? new Date(b.lastTime).getTime() : 0;
    return timeB - timeA;
  });
}

// 封口敞开的文本块 思考块闭合即自动折叠
function sealOpenBlock(blocks: AgentBlockUI[], openBlockId: number | null) {
  if (openBlockId == null) return blocks;
  return blocks.map((block) =>
    block.id === openBlockId && block.kind === "reasoning" ? { ...block, open: false } : block
  );
}

// 收尾：工具块落定 + 思考块折叠
function settleBlocks(blocks: AgentBlockUI[] | undefined, toolStatus: "interrupted" | "awaiting") {
  return settleToolBlocks(blocks, toolStatus)?.map((block) =>
    block.kind === "reasoning" && block.open ? { ...block, open: false } : block
  );
}

// 一次流跑完要归零的全部流态 少归零一个字段 下一次提问就会被当成上一次的续播
const STREAM_IDLE = {
  isStreaming: false,
  streamTaskId: null,
  streamAbort: null,
  streamingMessageId: null,
  streamOpenBlockId: null,
  cancelRequested: false
} as const;

// 对外清场基线（M15/M17/L38）：换号清场、切换会话、删除流式会话共用（与 chatStore 的 WORKFLOW_STREAM_RESET 对称）
export const AGENT_STREAM_RESET = STREAM_IDLE;

// 起流前先摆好的空助手消息 流式增量随后逐块落进它的 blocks
function newAssistantMessage(assistantId: string): AgentMessage {
  return {
    id: assistantId,
    role: "assistant",
    content: "",
    blocks: [],
    status: "streaming",
    createdAt: new Date().toISOString()
  };
}

// 与 STREAM_IDLE 对称的起流置位 少置一个字段 新流就会带着上一次的残态跑
function streamStartPatch(assistantId: string) {
  return {
    isStreaming: true,
    streamingMessageId: assistantId,
    streamOpenBlockId: null,
    streamTaskId: null,
    cancelRequested: false
  } as const;
}

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || "").replace(/\/$/, "");

export const useAgentChatStore = create<AgentChatState>((set, get) => {
  let accountEpoch = 0;
  // 顶层字段是当前页面的视图，后台连接始终更新其所属会话
  const getView = (key: string): AgentConversationState => {
    const state = get();
    return state.currentViewKey === key ? pickView(state) : state.conversationStates[key] ?? emptyView(key);
  };
  const bindView = (keyOf: () => string) => ({
    get: (): AgentChatState => ({ ...get(), ...getView(keyOf()) }),
    set: (update: Partial<AgentChatState> | ((state: AgentChatState) => Partial<AgentChatState>)) => {
      set((state) => {
        const key = keyOf();
        const view = state.currentViewKey === key ? pickView(state) : state.conversationStates[key] ?? emptyView(key);
        const patch = typeof update === "function" ? update({ ...state, ...view }) : update;
        const globalPatch = { ...patch };
        const viewPatch: Partial<AgentConversationState> = {};
        for (const field of VIEW_FIELDS) {
          if (field in patch) {
            Object.assign(viewPatch, { [field]: patch[field] });
            delete globalPatch[field];
          }
        }
        const nextView = { ...view, ...viewPatch };
        return {
          ...globalPatch,
          conversationStates: { ...state.conversationStates, [key]: nextView },
          ...(state.currentViewKey === key ? nextView : {})
        };
      });
    }
  });
  const selectView = (key: string, view = getView(key)) => {
    set((state) => ({
      conversationStates: { ...state.conversationStates, [state.currentViewKey]: pickView(state), [key]: view },
      currentViewKey: key, ...view, draft: null, inputFocusKey: Date.now(),
      // #140：视图激活即换消息归属（messages 与归属同槽原子落位，加载期间不闪旧会话正文）
      messagesSessionId: view.currentSessionId
    }));
  };
  const moveView = (from: string, to: string) => {
    set((state) => {
      const view = from === state.currentViewKey ? pickView(state) : state.conversationStates[from];
      if (!view) return {};
      const next = { ...view, currentSessionId: to, isCreatingNew: false };
      const conversationStates = { ...state.conversationStates, [to]: next };
      delete conversationStates[from];
      return { conversationStates, ...(state.currentViewKey === from ? { currentViewKey: to, ...next, messagesSessionId: to } : {}) };
    });
  };

  // 文本增量按块规则落位：敞开块同类则追加 否则封口旧块并新开
  const appendText = (viewKey: string, kind: AgentMessageDelta["type"], delta: string) => {
    const { set } = bindView(() => viewKey);
    if (!delta) return;
    set((state) => {
      let nextOpenId = state.streamOpenBlockId;
      const messages = state.messages.map((message) => {
        if (message.id !== state.streamingMessageId) return message;
        if (message.status === "cancelled" || message.status === "error") return message;
        let blocks = [...(message.blocks ?? [])];
        const idx = nextOpenId != null ? blocks.findIndex((b) => b.id === nextOpenId) : -1;
        if (idx >= 0 && blocks[idx].kind === kind) {
          blocks[idx] = { ...blocks[idx], text: (blocks[idx].text ?? "") + delta };
        } else {
          blocks = sealOpenBlock(blocks, nextOpenId);
          const created: AgentBlockUI = {
            id: nextBlockId(),
            kind,
            // 占位时刻 服务端封口时校正
            at: nowHms(),
            text: delta
            // #137 reasoning open 重定义：block.open 只代表用户显式展开，新建流式
            // 思考块不再预置 open:true——实际展开是 ReasoningRow 的派生值
            // （block.open || (streaming && !isMobile)），mobile 流式默认真折叠
          };
          blocks.push(created);
          nextOpenId = created.id;
        }
        return {
          ...message,
          blocks,
          content: kind === "answer" ? message.content + delta : message.content,
          thinking: kind === "reasoning" ? `${message.thinking ?? ""}${delta}` : message.thinking
        };
      });
      return { messages, streamOpenBlockId: nextOpenId };
    });
  };

  // 结算确认卡及其关联的拒绝调用；带上 messageStatus 时一并解除消息挂起态
  const setConfirmStatus = (
    messageId: string,
    blockId: number,
    status: "submitting" | "approved" | "denied",
    messageStatus?: "NORMAL",
    viewKey = get().currentViewKey
  ) => {
    const { set } = bindView(() => viewKey);
    set((state) => ({
      messages: state.messages.map((message) =>
        message.id === messageId && message.blocks
          ? {
              ...message,
              ...(messageStatus ? { messageStatus } : {}),
              blocks: applyConfirmStatus(message.blocks, blockId, status)
            }
          : message
      )
    }));
  };

  // 停止失败时恢复按钮；流若已收尾则保持安静，避免迟到的网络错误覆盖成功状态
  const requestStop = (taskId: string, viewKey: string) => {
    const { get, set } = bindView(() => viewKey);
    void stopAgentTask(taskId).catch((error: unknown) => {
      const state = get();
      if (!state.isStreaming || !state.cancelRequested || state.streamTaskId !== taskId) {
        return;
      }
      set({ cancelRequested: false });
      // HTTP / 网络错误已由全局拦截器提示；业务 code 异常是普通 Error，由这里补提示
      if (!axios.isAxiosError(error)) {
        toast.error("停止请求未确认，请重试");
      }
    });
  };

  /**
   * 首问与确认续跑共用，返回是否收到过 meta（后端是否受理）
   */
  const runStream = async (params: {
    url: string;
    body?: unknown;
    assistantId: string;
    viewKey: string;
    /** 本流发出时所属会话：M17 迟到 meta 防御用（null=新会话首问）；视图架构下迟到帧只落本视图槽位 */
    originConversationId?: string | null;
  }) => {
    const { url, body, assistantId, originConversationId = null } = params;
    let viewKey = params.viewKey;
    const { get, set } = bindView(() => viewKey);
    // cookie 化后凭证由浏览器同源自动携带（sa-token HttpOnly cookie），不再手取 token 拼 Authorization 头
    // meta 是后端受理这一轮的第一帧：收到它才算请求确实送达，没收到就不知道断在哪一侧
    let delivered = false;

    const handlers = {
      // 每一条 SSE 帧原样进抽屉 供深度核对
      onEvent: (event: string, payload: unknown) => {
        if (get().streamingMessageId !== assistantId) return;
        set((state) => ({
          frames: [
            ...(state.frames.length >= MAX_FRAMES ? state.frames.slice(1) : state.frames),
            { id: ++frameSeq, ts: format(new Date(), "HH:mm:ss"), name: event, data: payload }
          ]
        }));
      },
      onMeta: (payload: AgentMetaPayload) => {
        delivered = true;
        if (get().streamingMessageId !== assistantId) return;
        // M17 迟到 meta 防御（与 chatStore 同款）：仅在尚未落会话或仍停在本流所属会话时采纳
        if (get().currentSessionId != null && get().currentSessionId !== originConversationId) {
          return;
        }
        const nextId = payload.conversationId || get().currentSessionId;
        if (!nextId) return;
        if (nextId !== viewKey) {
          moveView(viewKey, nextId);
          viewKey = nextId;
        }
        const lastTime = new Date().toISOString();
        const existing = get().sessions.find((session) => session.id === nextId);
        set((state) => ({
          currentSessionId: nextId,
          isCreatingNew: false,
          streamTaskId: payload.taskId,
          sessions: upsertSession(state.sessions, {
            id: nextId,
            title: existing?.title || "新对话",
            lastTime
          })
        }));
        // meta 前用户已点停止：此刻才拿到 taskId 补发停止指令
        if (get().cancelRequested) {
          requestStop(payload.taskId, viewKey);
        }
      },
      onMessage: (payload: AgentMessageDelta) => {
        if (!payload || typeof payload !== "object") return;
        // 中断提示单开 error 块，跟模型说的话不是一个身份，样式与刷新后回放都按块走
        if (payload.type !== "answer" && payload.type !== "error") return;
        if (get().streamingMessageId !== assistantId) return;
        appendText(viewKey, payload.type, payload.delta);
      },
      onThinking: (payload: AgentMessageDelta) => {
        if (!payload || typeof payload !== "object") return;
        if (payload.type !== "reasoning") return;
        if (get().streamingMessageId !== assistantId) return;
        appendText(viewKey, payload.type, payload.delta);
      },
      // 块更新：工具更新状态和结果，文本只补齐时间
      onBlock: (payload: AgentBlockUpdate) => {
        if (!payload || typeof payload !== "object" || !payload.kind) return;
        if (get().streamingMessageId !== assistantId) return;
        if (payload.kind === "tool") {
          if (!payload.name || !payload.status) return;
        } else if (payload.kind !== "answer" && payload.kind !== "reasoning" && payload.kind !== "error") {
          return;
        }
        set((state) => ({
          // 只有工具更新会结束当前文本块；文本计时可能晚于下一段文字到达
          streamOpenBlockId: payload.kind === "tool" ? null : state.streamOpenBlockId,
          messages: state.messages.map((message) => {
            if (message.id !== state.streamingMessageId) return message;
            if (message.status === "cancelled" || message.status === "error") return message;
            if (payload.kind !== "tool") {
              return { ...message, blocks: applyTextBlockSeal(message.blocks ?? [], payload) };
            }
            const sealed = sealOpenBlock([...(message.blocks ?? [])], state.streamOpenBlockId);
            return {
              ...message,
              blocks: applyToolFrame(sealed, payload, { allocId: nextBlockId, fallbackAt: nowHms() })
            };
          })
        }));
      },
      // 运行提示（如迭代熔断预告）单独成行 不落库 回放自然消失
      onHint: (payload: AgentHintPayload) => {
        if (!payload?.text) return;
        if (get().streamingMessageId !== assistantId) return;
        set((state) => ({
          streamOpenBlockId: null,
          messages: state.messages.map((message) => {
            if (message.id !== state.streamingMessageId) return message;
            if (message.status === "cancelled" || message.status === "error") return message;
            const blocks = sealOpenBlock([...(message.blocks ?? [])], state.streamOpenBlockId);
            blocks.push({ id: nextBlockId(), kind: "hint", at: nowHms(), text: payload.text });
            return { ...message, blocks };
          })
        }));
      },
      // 挂起在写操作确认上：这轮没有终答 卡片带着落库 id 等用户裁决
      onConfirm: (payload: AgentConfirmPayload) => {
        if (get().streamingMessageId !== assistantId) return;
        if (!payload?.calls?.length) return;
        const currentId = get().currentSessionId;
        if (currentId && payload.title) {
          get().updateSessionTitle(currentId, payload.title);
        }
        set((state) => ({
          streamOpenBlockId: null,
          messages: state.messages.map((message) => {
            if (message.id !== state.streamingMessageId) return message;
            // 停在卡片上的这个工具正是还没跑的那个：说完成是在用户点头前就宣布办完了
            // 说中断也不对，用户什么都还没做；它只是没执行，与后端挂起时的落库口径一致
            const blocks = settleBlocks(message.blocks, "awaiting") ?? [];
            blocks.push({
              id: nextBlockId(),
              kind: "confirm",
              at: nowHms(),
              status: "pending",
              calls: payload.calls
            });
            return {
              ...message,
              id: payload.messageId ? String(payload.messageId) : message.id,
              status: "done" as const,
              blocks,
              elapsedMs: payload.durationMs ?? undefined,
              messageStatus: "AWAITING_CONFIRM" as const
            };
          })
        }));
      },
      onFinish: (payload: AgentCompletionPayload) => {
        if (get().streamingMessageId !== assistantId) return;
        if (!payload) return;
        const currentId = get().currentSessionId;
        if (currentId) {
          const lastTime = new Date().toISOString();
          const existingTitle =
            get().sessions.find((session) => session.id === currentId)?.title || "新对话";
          const nextTitle = payload.title || existingTitle;
          // 本地即时更新轮数徽标 与服务端 user 消息计数同口径
          const turns = get().messages.filter((message) => message.role === "user").length;
          set((state) => ({
            sessions: upsertSession(state.sessions, {
              id: currentId,
              title: nextTitle,
              lastTime,
              turns
            })
          }));
        }
        set((state) => ({
          streamOpenBlockId: null,
          messages: state.messages.map((message) =>
            message.id === state.streamingMessageId
              ? {
                  ...message,
                  id: payload.messageId ? String(payload.messageId) : message.id,
                  status: "done",
                  // 未到终态的工具按中断落定 与后端 settledBlocks 同规则
                  blocks: settleBlocks(message.blocks, "interrupted"),
                  elapsedMs: payload.durationMs ?? undefined,
                  messageStatus: payload.messageStatus ?? "NORMAL"
                }
              : message
          )
        }));
      },
      onCancel: (payload: AgentCompletionPayload) => {
        if (get().streamingMessageId !== assistantId) return;
        if (payload?.title && get().currentSessionId) {
          get().updateSessionTitle(get().currentSessionId as string, payload.title);
        }
        set((state) => ({
          messages: state.messages.map((message) => {
            if (message.id !== state.streamingMessageId) return message;
            const suffix = message.content.includes("（已停止生成）") ? "" : "\n\n（已停止生成）";
            const nextId = payload?.messageId ? String(payload.messageId) : message.id;
            let blocks = settleBlocks(message.blocks, "interrupted") ?? [];
            if (suffix) {
              let appended = false;
              for (let i = blocks.length - 1; i >= 0; i -= 1) {
                if (blocks[i].kind === "answer") {
                  blocks = [...blocks];
                  blocks[i] = { ...blocks[i], text: (blocks[i].text ?? "") + suffix };
                  appended = true;
                  break;
                }
              }
              if (!appended) {
                blocks = [
                  ...blocks,
                  { id: nextBlockId(), kind: "answer", at: nowHms(), text: "（已停止生成）" }
                ];
              }
            }
            return {
              ...message,
              id: nextId,
              content: message.content + suffix,
              blocks,
              status: "cancelled" as const,
              elapsedMs: payload?.durationMs ?? undefined,
              messageStatus: payload?.messageStatus ?? "INTERRUPTED"
            };
          }),
          ...STREAM_IDLE
        }));
      },
      onDone: () => {
        if (get().streamingMessageId !== assistantId) return;
        set({ ...STREAM_IDLE });
      },
      onError: (error: Error) => {
        if (get().streamingMessageId !== assistantId) return;
        // 游客配额超限（agent 链 guard 拒绝）单独升维为 quota 弹窗状态，
        // 不走下方通用失败 toast——与 workflow 链 ChatQuotaModal 同语义
        const quotaError = classifyChatError(error.message) === "quota" ? error.message : null;
        set((state) => ({
          ...STREAM_IDLE,
          ...(quotaError ? { quotaError } : {}),
          // 只剩带外断连会走到这里 流内失败由服务端的 error 块与 finish 讲清楚了
          // 那时页面上没有任何失败痕迹 得由这行补出来
          // 这里读的是本次更新前的旧值 与上面清空 streamingMessageId 不冲突
          messages: state.messages.map((message) =>
            message.id === state.streamingMessageId
              ? {
                  ...message,
                  status: "error" as const,
                  blocks: settleBlocks(message.blocks, "interrupted")
                }
              : message
          )
        }));
        if (quotaError) return;
        toastErrorUnlessShown(error, "生成失败");
      }
    };

    const { start, cancel } = createAgentStreamResponse(
      {
        url,
        body
      },
      handlers
    );

    set({ streamAbort: cancel });

    try {
      await start();
    } catch (error) {
      if ((error as Error).name !== "AbortError") {
        handlers.onError?.(error as Error);
      }
    } finally {
      if (get().streamingMessageId === assistantId) {
        set({ ...STREAM_IDLE });
      }
    }
    return delivered;
  };

  return {
    sessions: [],
    currentViewKey: "draft:initial",
    conversationStates: {},
    currentSessionId: null,
    messages: [],
    composerDraft: "",
    isLoading: false,
    sessionsLoaded: false,
    sessionsLoading: false,
    sessionsError: null,
    inputFocusKey: 0,
    draft: null,
    isStreaming: false,
    isCreatingNew: false,
    streamTaskId: null,
    streamAbort: null,
    streamingMessageId: null,
    streamOpenBlockId: null,
    cancelRequested: false,
    frames: [],
    quotaError: null,
    messagesSessionId: null,
    dismissQuotaError: () => set({ quotaError: null }),
    shareDialog: null,
    openShareDialog: (init) => set({ shareDialog: init }),
    closeShareDialog: () => set({ shareDialog: null }),
    loadSessions: async () => {
      // L33：列表加载走独立态，不再碰 isLoading（消息加载专用）
      const epoch = accountEpoch;
      set({ sessionsLoading: true });
      try {
        const data = await listAgentSessions();
        if (epoch !== accountEpoch) return;
        const sessions = data
          .map((item) => ({
            id: item.conversationId,
            title: item.title || "新对话",
            lastTime: item.lastTime,
            turns: item.turns
          }))
          .sort((a, b) => {
            const timeA = a.lastTime ? new Date(a.lastTime).getTime() : 0;
            const timeB = b.lastTime ? new Date(b.lastTime).getTime() : 0;
            return timeB - timeA;
          });
        // L32：成功才清错误；失败置错误文案（深链消费方据此保深链给重试、不误踢）
        // 流式中的会话以本地增量为准合入（视图架构：活跃连接不被历史快照覆盖）
        set((state) => ({
          sessions: state.sessions
            .filter((session) => state.conversationStates[session.id]?.isStreaming)
            .reduce<AgentSession[]>((result, session) => upsertSession(result, session), sessions),
          sessionsError: null
        }));
      } catch (error) {
        if (epoch === accountEpoch) {
          toastErrorUnlessShown(error, "加载会话失败");
          set({ sessionsError: errorTextFor(error, "加载会话失败") });
        }
      } finally {
        if (epoch === accountEpoch) set({ sessionsLoading: false, sessionsLoaded: true });
      }
    },
    loadMessages: async (sessionId, force = false, activate = true) => {
      if (!sessionId) return;
      const epoch = accountEpoch;
      const wasCurrent = get().currentSessionId === sessionId;
      const cached = wasCurrent ? pickView(get()) : get().conversationStates[sessionId];
      if (activate) {
        selectView(sessionId, cached ?? emptyView(sessionId));
        // #139：换会话关分享窗（挂旧会话的分享上下文不可跨会话存活）
        set({ shareDialog: null });
      }
      // 活跃连接以本地增量为准；切回来不会重拉历史覆盖它。
      // 视图架构下切走不断流：旧会话在后台继续写自己的视图槽位（并发运行位由服务端闸门治理），
      // 旧版「切会话先 cancelGeneration+硬断 fetch」随单流世界退役
      if (cached?.isStreaming || (!force && (cached?.isLoading || (wasCurrent && cached?.messages.length)))) {
        return;
      }
      const { set: setConversation, get: getConversation } = bindView(() => sessionId);
      const initialMessages = getConversation().messages;
      const lastMessageId = initialMessages[initialMessages.length - 1]?.id;
      setConversation({ isLoading: true });
      try {
        const data = await listAgentMessages(sessionId);
        const current = getConversation();
        // 读取期间可能已经开始并完成一轮，迟到的历史不能覆盖新结果。
        const currentLastId = current.messages[current.messages.length - 1]?.id;
        if (epoch !== accountEpoch || current.isStreaming || currentLastId !== lastMessageId) {
          return;
        }
        const mapped: AgentMessage[] = data.map((item) => {
          const isAssistant = item.role === "assistant";
          let blocks: AgentBlockUI[] | undefined;
          if (isAssistant) {
            if (Array.isArray(item.blocks) && item.blocks.length > 0) {
              // 与流式同一组字段
              blocks = item.blocks.map((block) => replayBlock(block, nextBlockId()));
            } else {
              // 旧数据无块结构 由持久化字段合成
              const at = toHms(item.createTime);
              blocks = [];
              if (item.thinkingContent) {
                blocks.push({
                  id: nextBlockId(),
                  kind: "reasoning",
                  at,
                  text: item.thinkingContent,
                  open: false
                });
              }
              if (item.content) {
                blocks.push({ id: nextBlockId(), kind: "answer", at, text: item.content });
              }
            }
          }
          return {
            id: item.id,
            persisted: true,
            role: isAssistant ? ("assistant" as const) : ("user" as const),
            content: item.content,
            thinking: item.thinkingContent || undefined,
            blocks,
            createdAt: item.createTime,
            // 服务端耗时 旧数据为空则不显示
            elapsedMs: item.durationMs ?? undefined,
            status: "done" as const,
            messageStatus: item.messageStatus ?? "NORMAL"
          };
        });
        // #140 原子换绑在视图架构下结构性成立：messages 落进 sessionId 绑定的视图槽位，
        // 加载成功那一刻才覆盖，旧会话消息不串台
        setConversation({ messages: mapped });
      } catch (error) {
        if (epoch !== accountEpoch) return;
        // 回查失败要让调用方接住：那边正等着服务端表态，吞掉就只能一直「提交中」
        if (force) {
          throw error;
        }
        toastErrorUnlessShown(error, "加载消息失败");
      } finally {
        if (epoch === accountEpoch) setConversation({ isLoading: false });
      }
    },
    renameSession: async (sessionId, title) => {
      const trimmed = title.trim();
      if (!trimmed) return;
      try {
        await renameAgentSession(sessionId, trimmed);
        get().updateSessionTitle(sessionId, trimmed);
      } catch (error) {
        toastErrorUnlessShown(error, "重命名失败");
      }
    },
    deleteSession: async (sessionId) => {
      // L39：删除正则流式中的当前会话先取消并断流，迟到 onMeta 不致复活僵尸条目
      if (get().isStreaming && get().currentSessionId === sessionId) {
        get().cancelGeneration();
        get().streamAbort?.();
        set({ ...STREAM_IDLE });
      }
      try {
        await deleteAgentSession(sessionId);
        set((state) => ({
          sessions: state.sessions.filter((session) => session.id !== sessionId),
          conversationStates: Object.fromEntries(Object.entries(state.conversationStates).filter(([key]) => key !== sessionId)),
          ...(state.currentSessionId === sessionId ? { currentViewKey: newViewKey(), ...emptyView(), draft: null } : {})
        }));
        toast.success("删除成功");
      } catch (error) {
        toastErrorUnlessShown(error, "删除会话失败");
        throw error;
      }
    },
    batchDeleteSessions: async (sessionIds) => {
      if (sessionIds.length === 0) return;
      // L39：含当前流式会话时先取消并断流（同单条删除口径）
      if (
        get().isStreaming &&
        get().currentSessionId &&
        sessionIds.includes(get().currentSessionId as string)
      ) {
        get().cancelGeneration();
        get().streamAbort?.();
        set({ ...STREAM_IDLE });
      }
      try {
        await batchDeleteAgentSessions(sessionIds);
        const removed = new Set(sessionIds);
        set((state) => ({
          sessions: state.sessions.filter((session) => !removed.has(session.id)),
          conversationStates: Object.fromEntries(Object.entries(state.conversationStates).filter(([key]) => !removed.has(key))),
          ...(state.currentSessionId && removed.has(state.currentSessionId)
            ? { currentViewKey: newViewKey(), ...emptyView(), draft: null } : {})
        }));
        toast.success(`已删除 ${sessionIds.length} 条会话`);
      } catch (error) {
        toastErrorUnlessShown(error, "批量删除失败");
        throw error;
      }
    },
    startNewChat: () => {
      const state = get();
      if (state.messages.length === 0 && !state.currentSessionId) {
        set({ isCreatingNew: true, isLoading: false });
        return;
      }
      // 视图架构：新开对话=切到全新 draft 视图；旧会话在途流不杀（后台写自己的槽位），
      // 与切会话同一语义（并发运行位由服务端闸门治理）
      selectView(newViewKey(), emptyView());
      set({
        isCreatingNew: true,
        isLoading: false,
        messagesSessionId: null,
        // #139：新开对话同样关分享窗
        shareDialog: null
      });
    },
    updateSessionTitle: (sessionId, title) => {
      set((state) => ({
        sessions: state.sessions.map((session) =>
          session.id === sessionId ? { ...session, title } : session
        )
      }));
    },
    setDraft: (text) => {
      set({ draft: { text } });
    },
    consumeDraft: (draft, sessionId) => {
      const { currentViewKey, draft: pending } = get();
      if (pending !== draft || (sessionId && sessionId !== currentViewKey)) return false;
      bindView(() => currentViewKey).set({ composerDraft: draft.text, draft: null });
      return true;
    },
    setComposerDraft: (value, sessionId) => {
      bindView(() => sessionId ?? get().currentViewKey).set({ composerDraft: value });
    },
    toggleBlockOpen: (messageId, blockId) => {
      set((state) => ({
        messages: state.messages.map((message) =>
          message.id === messageId && message.blocks
            ? {
                ...message,
                blocks: message.blocks.map((block) =>
                  block.id === blockId ? { ...block, open: !block.open } : block
                )
              }
            : message
        )
      }));
    },
    sendMessage: async (question) => {
      const trimmed = question.trim();
      if (!trimmed) return;
      const { isStreaming, isLoading, messages } = get();
      // 首次读取等已有历史落定；有缓存的会话可以继续提问。
      if (isStreaming || (isLoading && messages.length === 0)) return;
      if (awaitingConfirm(messages)) {
        toast.error("上一步操作还在等你确认，请先确认或取消");
        return;
      }
      const inputFocusKey = Date.now();
      const existingId = get().currentSessionId;
      if (existingId && existingId !== get().currentViewKey) moveView(get().currentViewKey, existingId);

      const viewKey = get().currentViewKey;
      const userMessage: AgentMessage = {
        id: `user-${++viewSeq}`,
        role: "user",
        content: trimmed,
        status: "done",
        createdAt: new Date().toISOString()
      };
      const assistantId = `assistant-${++viewSeq}`;

      set((state) => ({
        messages: [...state.messages, userMessage, newAssistantMessage(assistantId)],
        inputFocusKey,
        ...streamStartPatch(assistantId)
      }));

      const conversationId = get().currentSessionId;
      // L34（#95 扩展面）：agent 链首问与 workflow 链同病（问题全文进 GET 查询串）——
      // 一并切 POST body，与 /agent/v1/chat/confirm 的既有 POST 形态对齐
      await runStream({
        url: `${API_BASE_URL}/agent/v1/chat`,
        body: {
          question: trimmed,
          conversationId: conversationId || undefined
        },
        assistantId,
        viewKey,
        originConversationId: conversationId
      });
    },
    confirmPendingTool: async (messageId, blockId, approved) => {
      const epoch = accountEpoch;
      const conversationId = get().currentSessionId;
      if (conversationId && conversationId !== get().currentViewKey) moveView(get().currentViewKey, conversationId);
      const viewKey = get().currentViewKey;
      if (!conversationId || get().isStreaming) return;
      // 先只标「提交中」：这一刻我们只知道自己点了，还不知道后端收没收到
      // 直接落成已同意，断网时页面会替后端说一句它没说过的话，而工具到底跑没跑用户无从得知
      setConfirmStatus(messageId, blockId, "submitting");

      const assistantId = `assistant-${++viewSeq}`;
      set((state) => ({
        messages: [...state.messages, newAssistantMessage(assistantId)],
        ...streamStartPatch(assistantId)
      }));

      const delivered = await runStream({
        url: `${API_BASE_URL}/agent/v1/chat/confirm`,
        body: { conversationId, messageId, approved },
        assistantId,
        viewKey,
        originConversationId: conversationId
      });

      if (epoch !== accountEpoch) return;
      if (delivered) {
        // 后端已受理，卡片这才落定；此后即使流中途断了，裁决在库里也是实的
        setConfirmStatus(messageId, blockId, approved ? "approved" : "denied", "NORMAL", conversationId);
        return;
      }
      // 没收到 meta：可能压根没发出去，也可能发出去了只是回程断了，猜不得——回查一次以服务端为准
      try {
        await get().loadMessages(conversationId, true, false);
      } catch {
        toast.error("网络不通，这一步是否已提交无法确认，恢复后请刷新页面");
        return;
      }
      // 回查回来仍是待批，说明这一次点击后端没收到；按钮已随之复原，明说一句免得用户干等
      const refreshed = getView(conversationId).messages.find((message) => message.id === messageId);
      const confirmBlock = refreshed?.blocks?.find((block) => block.kind === "confirm");
      if (confirmBlock?.status === "pending") {
        toast.error("网络不稳，这一步没提交成功，请重新确认");
      }
    },
    cancelGeneration: () => {
      const { isStreaming, streamTaskId, cancelRequested } = get();
      if (!isStreaming || cancelRequested) return;
      // 不中断 fetch：后端落库部分内容后回发 cancel + done 完成收尾
      set({ cancelRequested: true });
      if (streamTaskId) {
        requestStop(streamTaskId, get().currentViewKey);
      }
    },
    reset: () => {
      accountEpoch++;
      const state = get();
      const views = { ...state.conversationStates, [state.currentViewKey]: pickView(state) };
      // 账号切换时关闭全部连接；迟到回调以 streamingMessageId 校验，不会写回新账号
      set({ sessions: [], sessionsLoaded: false, currentViewKey: newViewKey(), conversationStates: {},
        sessionsLoading: false, sessionsError: null, quotaError: null, shareDialog: null,
        messagesSessionId: null, draft: null, ...emptyView() });
      Object.values(views).forEach((view) => view.streamAbort?.());
    }
  };
});
