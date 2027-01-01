import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";

import type { AgentMessage } from "@/types/agent";

import { AgentMemorySourceSelection } from "@/components/agent/AgentMemorySourceSelection";
import { contentLangOf, useFeedLang } from "@/components/feed/feedLang";
import {
  listForgetMessagePositions,
  listPendingForget,
  resolveForget,
  type ForgetStatus,
  type HeldSource,
  type MemoryTarget,
  type SourceRange,
  type PendingForget
} from "@/services/agentMemoryForgetService";

const copy = {
  zh: {
    requestAction: "请求遗忘",
    reopen: "重开并重新选择",
    expiredPending: "先前的记忆请求已过期",
    expiredHelp: "重开后，你需要再次查看、选择并确认。",
    expiredDecline: "拒绝本次过期请求",
    requestExpiredRemember: (turn: number) => `第 ${turn} 轮提问 · 已过期的记忆片段`,
    requestExpiredReplace: (turn: number) => `第 ${turn} 轮提问 · 已过期的替换`,
    forgetFirst: "请先处理待确认的遗忘，再保存或替换记忆。",
    goToForget: "前往待确认的遗忘会话",
    FORGET_PENDING: "请先处理待确认的遗忘。本次记忆更改尚未完成。",
    FORGET_REQUESTED: "已发起遗忘请求。请查看并选择要遗忘的记忆。",
    WRITE_REOPENED: "已重开请求。请重新查看、选择并确认。",
    EXPIRED_DECLINED: "已拒绝过期的记忆请求。",
    REOPEN_STALE: "请求或旧记忆已有变化，无法重开。你可以拒绝，或另发消息重述。",
    REQUEST_STALE: "这条提问已变化，无法发起遗忘请求。",
    REQUEST_BUSY: "暂时无法发起遗忘请求，请稍后重试。",
    replacePending: "有一条记忆替换需要确认",
    replaceView: "查看旧记忆并选择替换片段",
    replaceDecline: "拒绝本次替换",
    conflictPending: "这条提问包含无法一起处理的记忆操作",
    conflictHelp: "你可以拒绝本次请求，或另发消息分开说明要记住和要替换的内容。",
    conflictDecline: "拒绝本次混合请求",
    requestReplace: (turn: number) => `第 ${turn} 轮提问 · 替换记忆`,
    requestConflict: (turn: number) => `第 ${turn} 轮提问 · 混合请求`,
    noReplaceTarget: "当前没有可以替换的旧记忆。你可以拒绝本次请求，或另发消息重述。",
    REPLACED: "已用所选片段替换整条旧记忆。",
    CONFLICT: "另一条记忆已有相同内容，本次替换尚未完成。",
    REPLACE_DECLINED: "已拒绝本次记忆替换。",
    CONFLICT_DECLINED: "已拒绝本次混合请求。",
    REPLACE_STALE: "原提问或旧记忆已有变动。请重新查看并选择。",
    REPLACE_BUSY: "记忆正在更新，替换尚未完成。请稍后重新查看。",
    REPLACE_INVALID: "无法使用本次选择。请重新查看旧记忆和原提问。",
    REPLACE_CAPACITY: "长期记忆已满，本次替换尚未完成。",
    rememberPending: "有一条记忆需要你确认",
    rememberView: "在原提问中选取要记住的片段",
    rememberHide: "关闭原提问选择",
    rememberLoading: "正在读取原提问…",
    rememberDecline: "拒绝记住本次提问的片段",
    requestRemember: (turn: number) => `第 ${turn} 轮提问 · 记忆片段`,
    requestForget: (turn: number) => `第 ${turn} 轮提问 · 遗忘记忆`,
    REMEMBERED: "所选片段已存入长期记忆。",
    REMEMBER_DECLINED: "已拒绝记住本次提问的片段。",
    REMEMBER_BUSY: "记忆正在更新，所选片段尚未保存。请稍后重新查看。",
    REMEMBER_STALE: "原提问或请求状态已变化，请重新打开确认。",
    INVALID_SELECTION: "未能保存片段。请重新打开并选择。",
    CAPACITY_EXCEEDED: "长期记忆已满，所选片段未保存。",
    pending: "遗忘尚未完成",
    view: "查看可遗忘的记忆",
    hide: "隐藏记忆",
    request: "原提问",
    requestTurn: (number: number) => `第 ${number} 轮提问`,
    loading: "正在读取可遗忘的记忆…",
    choose: "请选择要遗忘的记忆",
    whole: "确认后，所选条目的整条内容都会从长期记忆中删除，包括其中的其他信息。聊天记录会保留。",
    empty: "当前没有可选的记忆条目。",
    forget: "确认遗忘所选整条记忆",
    decline: "拒绝本次请求",
    submitting: "正在提交，请稍候…",
    FORGOTTEN: "所选整条记忆已删除。",
    DECLINED: "已拒绝本次遗忘请求。",
    STALE: "记忆已有变动，遗忘尚未完成。请重新查看并选择。",
    NOT_PENDING: "本次请求已不再待确认。",
    BUSY: "记忆正在更新，遗忘尚未完成。请稍后重新查看。",
    LOAD_ERROR: "暂时无法读取记忆，请重试。",
    UNKNOWN: "暂时无法确认提交结果。若请求仍待确认，可重新查看。"
  },
  en: {
    requestAction: "Request forgetting",
    reopen: "Reopen and select again",
    expiredPending: "An earlier memory request expired",
    expiredHelp: "After reopening, review the request, make a new selection, and confirm again.",
    expiredDecline: "Decline this expired request",
    requestExpiredRemember: (turn: number) => `Turn ${turn} question · expired passage request`,
    requestExpiredReplace: (turn: number) => `Turn ${turn} question · expired replacement`,
    forgetFirst: "Handle the pending forget request before saving or replacing memories.",
    goToForget: "Go to the conversation with the pending forget request",
    FORGET_PENDING: "Handle the pending forget request first. This memory change has not been completed.",
    FORGET_REQUESTED: "Forget request opened. Review memories and choose which to forget.",
    WRITE_REOPENED: "Request reopened. Review it, make a new selection, and confirm again.",
    EXPIRED_DECLINED: "You declined the expired memory request.",
    REOPEN_STALE: "The request or old memory changed and cannot be reopened. You can decline or restate it in a new message.",
    REQUEST_STALE: "This question changed. A forget request could not be opened.",
    REQUEST_BUSY: "A forget request could not be opened right now. Try again shortly.",
    replacePending: "A memory replacement needs your confirmation",
    replaceView: "Review old memories and select a replacement",
    replaceDecline: "Decline this replacement",
    conflictPending: "This question contains memory actions that cannot be handled together",
    conflictHelp: "You can decline this request or send new messages that state separately what to remember and what to replace.",
    conflictDecline: "Decline this mixed request",
    requestReplace: (turn: number) => `Turn ${turn} question · replace a memory`,
    requestConflict: (turn: number) => `Turn ${turn} question · mixed request`,
    noReplaceTarget: "There is no old memory available to replace. You can decline this request or restate it in a new message.",
    REPLACED: "The selected passage replaced the entire old memory.",
    CONFLICT: "Another memory already contains this exact passage. The replacement is still pending.",
    REPLACE_DECLINED: "You declined this memory replacement.",
    CONFLICT_DECLINED: "You declined this mixed request.",
    REPLACE_STALE: "The original question or old memory changed. Open the request again and make a new selection.",
    REPLACE_BUSY: "Memories are being updated. The replacement is still pending. Review it again shortly.",
    REPLACE_INVALID: "The selection could not be used. Review the old memory and original question again.",
    REPLACE_CAPACITY: "Long-term memory is full. The replacement is still pending.",
    rememberPending: "A memory needs your confirmation",
    rememberView: "Select a passage from your original question",
    rememberHide: "Close passage selection",
    rememberLoading: "Loading your original question…",
    rememberDecline: "Decline to remember from this question",
    requestRemember: (turn: number) => `Turn ${turn} question · remember a passage`,
    requestForget: (turn: number) => `Turn ${turn} question · forget memories`,
    REMEMBERED: "The selected passage was saved in long-term memory.",
    REMEMBER_DECLINED: "You declined to remember from this question.",
    REMEMBER_BUSY: "Memories are being updated. The passage was not saved. Review the question again shortly.",
    REMEMBER_STALE: "The original question or request changed. Open it again to make a new selection.",
    INVALID_SELECTION: "The passage could not be saved. Open the question again and select a passage.",
    CAPACITY_EXCEEDED: "Long-term memory is full. The selected passage was not saved.",
    pending: "Forgetting is still pending",
    view: "Review memories to forget",
    hide: "Hide memories",
    request: "Original question",
    requestTurn: (number: number) => `Turn ${number} question`,
    loading: "Loading memories to review…",
    choose: "Select memories to forget",
    whole: "Confirming deletes each selected entry in full from long-term memory, including any other details it contains. Your chat history stays.",
    empty: "There are no memories available to select.",
    forget: "Forget the selected entries in full",
    decline: "Decline this request",
    submitting: "Submitting…",
    FORGOTTEN: "The selected memory entries were deleted in full.",
    DECLINED: "This forget request was declined.",
    STALE: "The memories changed. Forgetting is still pending. Review the memories and select again.",
    NOT_PENDING: "This request is no longer pending.",
    BUSY: "Memories are being updated. Forgetting is still pending. Review them again shortly.",
    LOAD_ERROR: "Could not load memories. Try again.",
    UNKNOWN: "The result could not be confirmed. If the request is still pending, you can review it again."
  }
};

type PendingRequest =
  | { kind: "forget"; messageId: string }
  | { kind: "remember" | "replace" | "conflict"; messageId: string; version: string }
  | ({ kind: "expired" } & PendingForget["expiredWrites"][number]);
type VisibleRequest = PendingRequest & { turn: number };
type Panel =
  | { kind: "closed" }
  | { kind: "loading"; request: VisibleRequest }
  | { kind: "submitting" }
  | { kind: "review"; request: VisibleRequest; targets: PendingForget["targets"]; selected: Set<string> }
  | { kind: "select"; request: VisibleRequest; source: HeldSource; targets: MemoryTarget[] };

type Notice = ForgetStatus | "LOAD_ERROR" | "UNKNOWN" | "REMEMBER_DECLINED" | "REMEMBER_STALE" | "REMEMBER_BUSY"
  | "REPLACE_DECLINED" | "REPLACE_STALE" | "REPLACE_BUSY" | "REPLACE_INVALID" | "REPLACE_CAPACITY" | "CONFLICT_DECLINED" | "EXPIRED_DECLINED" | "REOPEN_STALE" | "REQUEST_STALE" | "REQUEST_BUSY";

const notices: Record<PendingRequest["kind"], Partial<Record<ForgetStatus, Notice>>> = {
  forget: {},
  remember: { DECLINED: "REMEMBER_DECLINED", STALE: "REMEMBER_STALE", BUSY: "REMEMBER_BUSY" },
  replace: {
    DECLINED: "REPLACE_DECLINED", STALE: "REPLACE_STALE", BUSY: "REPLACE_BUSY",
    INVALID_SELECTION: "REPLACE_INVALID", CAPACITY_EXCEEDED: "REPLACE_CAPACITY"
  },
  conflict: { DECLINED: "CONFLICT_DECLINED", STALE: "REPLACE_STALE", BUSY: "REPLACE_BUSY" },
  expired: { DECLINED: "EXPIRED_DECLINED", STALE: "REOPEN_STALE", BUSY: "REPLACE_BUSY" }
};
type View = {
  requests: VisibleRequest[];
  panel: Panel;
  notice?: Notice;
  enabled?: boolean;
  blockingForget?: PendingForget["blockingForget"];
};

function sameRequest(a: PendingRequest, b: PendingRequest) {
  return a.kind === b.kind && a.messageId === b.messageId;
}

function requestKey(request: PendingRequest) {
  return `${request.kind}:${request.messageId}`;
}

function pendingRequests({ requests, heldWrites, heldUpdates, heldConflicts, expiredWrites }: PendingForget): PendingRequest[] {
  return [
    ...requests.map((request) => ({ ...request, kind: "forget" as const })),
    ...heldWrites.map((request) => ({ ...request, kind: "remember" as const })),
    ...heldUpdates.map((request) => ({ ...request, kind: "replace" as const })),
    ...heldConflicts.map((request) => ({ ...request, kind: "conflict" as const })),
    ...expiredWrites.map((request) => ({ ...request, kind: "expired" as const }))
  ];
}

const closed: Panel = { kind: "closed" };
const button = "min-h-9 rounded-md border border-[var(--feed-line)] px-3 py-1.5 font-semibold hover:bg-[var(--feed-bg)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--polyu-red)] disabled:opacity-50";

function messagePositions(messages: Pick<AgentMessage, "id" | "role">[]) {
  const userTurns = new Map<string, number>();
  let turn = 0;
  for (const message of messages) {
    if (message.role === "user") userTurns.set(message.id, ++turn);
    else if (turn === 0) turn++;
  }
  return userTurns;
}

function visibleRequests(requests: PendingRequest[], positions: Map<string, number>) {
  return requests.flatMap((request) => {
    const turn = positions.get(request.messageId);
    return turn ? [{ ...request, turn }] : [];
  }).sort((a, b) => a.turn - b.turn);
}

export function AgentMemoryForget({ conversationId, messages, ownedSessionIds, isStreaming, loadMessages, children }: {
  conversationId: string;
  messages: AgentMessage[];
  ownedSessionIds: string[];
  isStreaming: boolean;
  loadMessages: (conversationId: string, force: boolean, activate: boolean) => Promise<void>;
  children: (panel: ReactNode, renderUserAction: (message: AgentMessage) => ReactNode) => ReactNode;
}) {
  const { lang } = useFeedLang();
  const t = copy[lang];
  const panelId = useId();
  const warningId = useId();
  const [view, setView] = useState<View>({ requests: [], panel: closed });
  const [selectedRequest, setSelectedRequest] = useState<string>();
  const positions = useRef(new Map<string, number>());
  const historyPositions = useRef(new Map<string, number>());
  useEffect(() => {
    positions.current = messagePositions(messages);
  }, [messages]);

  const hasUnpersistedQuestions = messages.some((message) => message.role === "user" && !message.persisted);
  useEffect(() => {
    if (view.enabled && !isStreaming && hasUnpersistedQuestions) {
      void loadMessages(conversationId, true, false).catch(() => undefined);
    }
  }, [conversationId, hasUnpersistedQuestions, isStreaming, loadMessages, view.enabled]);

  const disabled = useRef(false);
  const metadata = useRef<AbortController>();
  const action = useRef<AbortController>();

  const refresh = useCallback(async () => {
    if (disabled.current || document.hidden || metadata.current || action.current) return;
    const controller = new AbortController();
    metadata.current = controller;
    try {
      const pending = await listPendingForget(conversationId, undefined, controller.signal);
      const requests = pendingRequests(pending);
      if (controller.signal.aborted) return;
      if (pending.enabled === false) {
        disabled.current = true;
        setView({ requests: [], panel: closed });
        return;
      }
      const getPositions = () => new Map([...historyPositions.current, ...positions.current]);
      const known = getPositions();
      if (requests.some(({ messageId }) => !known.has(messageId))) {
        try {
          const history = await listForgetMessagePositions(conversationId, controller.signal);
          if (controller.signal.aborted) return;
          historyPositions.current = messagePositions(history);
        } catch {
          if (controller.signal.aborted) return;
        }
      }
      const visible = visibleRequests(requests, getPositions());
      setView((previous) => {
        const panel = previous.panel;
        const next = { ...previous, enabled: pending.enabled === true, requests: visible, blockingForget: pending.blockingForget };
        if (panel.kind === "closed" || panel.kind === "submitting") return next;
        const current = visible.find((entry) => sameRequest(entry, panel.request));
        if (!current) return { ...next, panel: closed, notice: "NOT_PENDING" };
        if (panel.kind === "select" && pending.blockingForget) {
          return { ...next, panel: closed, notice: "FORGET_PENDING" };
        }
        if (panel.kind === "select" && current.kind !== "forget" && current.version !== panel.source.version) {
          return { ...next, panel: closed, notice: notices[current.kind].STALE };
        }
        return next;
      });
    } catch {
      if (!controller.signal.aborted) {
        setView((previous) => (previous.panel.kind === "review" || previous.panel.kind === "select")
          ? { ...previous, panel: closed, notice: "LOAD_ERROR" }
          : previous);
      }
    } finally {
      if (metadata.current === controller) metadata.current = undefined;
    }
  }, [conversationId]);

  useEffect(() => {
    void refresh();
    const timer = window.setInterval(refresh, 8000);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", refresh);
      metadata.current?.abort();
      metadata.current = undefined;
      action.current?.abort();
      action.current = undefined;
    };
  }, [refresh]);

  function closePanel() {
    action.current?.abort();
    action.current = undefined;
    setView((previous) => ({ ...previous, panel: closed, notice: undefined }));
  }

  function startAction() {
    metadata.current?.abort();
    metadata.current = undefined;
    const controller = new AbortController();
    action.current = controller;
    return controller;
  }

  async function reveal(request: VisibleRequest) {
    if (action.current || request.kind === "conflict" || request.kind === "expired") return;
    const controller = startAction();
    setView((previous) => ({ ...previous, panel: { kind: "loading", request }, notice: undefined }));
    try {
      const data = await listPendingForget(
        conversationId,
        request.kind === "forget" ? { kind: "forget" } : { kind: request.kind, messageId: request.messageId },
        controller.signal
      );
      if (controller.signal.aborted) return;
      if (data.enabled === false) {
        disabled.current = true;
        setView({ requests: [], panel: closed });
        return;
      }
      if (request.kind !== "forget") {
        const { source } = data;
        if (source?.messageId === request.messageId) {
          const updated = { ...request, version: source.version };
          setView((previous) => ({
            ...previous,
            requests: previous.requests.map((entry) => sameRequest(entry, request) ? updated : entry),
            panel: { kind: "select", request: updated, source, targets: request.kind === "replace" ? data.targets : [] }
          }));
        } else {
          setView((previous) => ({
            ...previous,
            requests: previous.requests.filter((entry) => !sameRequest(entry, request)),
            panel: closed,
            notice: "NOT_PENDING"
          }));
        }
      } else {
        const active = data.requests.some(({ messageId }) => messageId === request.messageId);
        setView((previous) => ({
          ...previous,
          requests: previous.requests.filter((entry) =>
            entry.kind !== "forget" || data.requests.some(({ messageId }) => entry.messageId === messageId)
          ),
          ...(active
            ? { panel: { kind: "review", request, targets: data.targets, selected: new Set<string>() } }
            : { panel: closed, notice: "NOT_PENDING" })
        }));
      }
    } catch {
      if (!controller.signal.aborted) {
        setView((previous) => ({ ...previous, panel: closed, notice: "LOAD_ERROR" }));
      }
    } finally {
      if (action.current === controller) action.current = undefined;
    }
  }

  async function submit(request: PendingRequest, decision: Parameters<typeof resolveForget>[2]) {
    if (action.current) return;
    const controller = startAction();
    setView((previous) => ({ ...previous, panel: { kind: "submitting" }, notice: undefined }));
    try {
      const { status } = await resolveForget(conversationId, request.messageId, decision, controller.signal);
      if (controller.signal.aborted) return;
      const completed = status === "FORGOTTEN" || status === "REMEMBERED" || status === "REPLACED"
        || status === "DECLINED" || status === "NOT_PENDING" || status === "WRITE_REOPENED";
      const notice = decision.action === "REQUEST_FORGET" && status === "STALE" ? "REQUEST_STALE"
        : decision.action === "REQUEST_FORGET" && status === "BUSY" ? "REQUEST_BUSY"
        : notices[request.kind][status] ?? status;
      if (status === "FORGET_REQUESTED") setSelectedRequest(requestKey(request));
      if (status === "WRITE_REOPENED" && request.kind === "expired") {
        setSelectedRequest(requestKey({ ...request, kind: request.action === "REMEMBER" ? "remember" : "replace" }));
      }
      setView((previous) => ({
        ...previous,
        requests: completed ? previous.requests.filter((entry) => !sameRequest(entry, request)) : previous.requests,
        panel: closed,
        notice
      }));
    } catch {
      if (!controller.signal.aborted) {
        setView((previous) => ({ ...previous, panel: closed, notice: "UNKNOWN" }));
      }
    } finally {
      if (action.current === controller) {
        action.current = undefined;
        void refresh();
      }
    }
  }

  function decline(request: VisibleRequest) {
    return submit(request, request.kind !== "forget"
      ? { action: "DECLINE", targets: [], selection: { version: request.version } }
      : { action: "DECLINE", targets: [] });
  }

  function remember(range: SourceRange) {
    if (view.panel.kind !== "select" || view.panel.request.kind !== "remember") return;
    const { request, source } = view.panel;
    return submit(request, { action: "REMEMBER", targets: [], selection: { version: source.version, ...range } });
  }

  function replace(target: MemoryTarget, range: SourceRange) {
    if (view.panel.kind !== "select" || view.panel.request.kind !== "replace") return;
    const { request, source } = view.panel;
    void submit(request, {
      action: "REPLACE",
      targets: [{ id: target.id, version: target.version }],
      selection: { version: source.version, ...range }
    });
  }

  function selectTarget(id: string, checked: boolean) {
    setView((previous) => {
      if (previous.panel.kind !== "review") return previous;
      const selected = new Set(previous.panel.selected);
      if (checked) selected.add(id);
      else selected.delete(id);
      return { ...previous, panel: { ...previous.panel, selected } };
    });
  }

  const { panel, requests, notice } = view;
  const current = panel.kind === "closed"
    ? requests.find((request) => requestKey(request) === selectedRequest)
      ?? requests.find((request) => request.kind === "forget" && request.messageId === view.blockingForget?.messageId)
      ?? requests[0]
    : panel.kind === "submitting" ? undefined : panel.request;
  const kind = current?.kind ?? "forget";
  const pendingTurns = new Set(requests.map(({ messageId }) => messageId));
  const labels = {
    forget: { title: t.pending, view: t.view, hide: t.hide, decline: t.decline, turn: t.requestForget },
    remember: { title: t.rememberPending, view: t.rememberView, hide: t.rememberHide, decline: t.rememberDecline, turn: t.requestRemember },
    replace: { title: t.replacePending, view: t.replaceView, hide: t.rememberHide, decline: t.replaceDecline, turn: t.requestReplace },
    conflict: { title: t.conflictPending, view: "", hide: "", decline: t.conflictDecline, turn: t.requestConflict },
    expired: { title: t.expiredPending, view: t.reopen, hide: "", decline: t.expiredDecline, turn: t.requestTurn }
  };
  const { title, view: openLabel, hide, decline: declineLabel } = labels[kind];
  const reviewing = panel.kind === "loading" || panel.kind === "review" || panel.kind === "select";
  const mixed = requests.some((request) => request.kind !== requests[0]?.kind);
  const blocker = view.blockingForget;
  const blockerIsHere = blocker?.conversationId === conversationId;
  const showBlocker = Boolean(blocker);
  const showPanel = current || notice || showBlocker || panel.kind === "submitting";
  const memoryPanel = (
    <div className={showPanel ? "relative z-[1] mx-auto w-full max-w-[944px] px-[var(--agent-s4)] pt-2 min-[861px]:px-[var(--agent-s6)]" : undefined}>
      <div className={showPanel ? "rounded-xl border border-[var(--feed-line)] bg-[var(--feed-card)] px-3 py-2 text-sm text-[var(--feed-text)] sm:px-4" : undefined}>
        {showBlocker && <div className="mb-2 flex flex-wrap items-center gap-2">
          <p>{t.forgetFirst}</p>
          {!blockerIsHere && blocker && ownedSessionIds.includes(blocker.conversationId) && (
            <Link className={button} to={`/chat/${encodeURIComponent(blocker.conversationId)}`}>{t.goToForget}</Link>
          )}
        </div>}
        {current && (
          <div className="flex flex-wrap items-center gap-2">
            <p className="mr-auto font-semibold">{title}</p>
            {requests.length === 1 && <p>{current.kind === "expired"
              ? current.action === "REMEMBER" ? t.requestExpiredRemember(current.turn) : t.requestExpiredReplace(current.turn)
              : t.requestTurn(current.turn)}</p>}
            {requests.length > 1 && (
              <label className="flex items-center gap-2">
                {t.request}
                <select
                  className={button}
                  value={requestKey(current)}
                  disabled={panel.kind === "submitting"}
                  onChange={(event) => {
                    closePanel();
                    setSelectedRequest(event.currentTarget.value);
                  }}
                >
                  {requests.map((item) => (
                    <option key={requestKey(item)} value={requestKey(item)}>
                      {item.kind === "expired" ? (
                        item.action === "REMEMBER" ? t.requestExpiredRemember(item.turn) : t.requestExpiredReplace(item.turn)
                      ) : mixed ? labels[item.kind].turn(item.turn) : t.requestTurn(item.turn)}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {current.kind === "expired" ? <button
              type="button"
              className={button}
              disabled={showBlocker}
              onClick={() => void submit(current, {
                action: "REOPEN_WRITE", targets: [], selection: { version: current.version }
              })}
            >{t.reopen}</button> : kind !== "conflict" && <button
              type="button"
              className={button}
              aria-expanded={reviewing}
              aria-controls={panelId}
              disabled={showBlocker && (kind === "remember" || kind === "replace") && !reviewing}
              onClick={() => reviewing ? closePanel() : void reveal(current)}
            >
              {reviewing ? hide : openLabel}
            </button>}
            <button
              type="button"
              className={button}
              disabled={panel.kind === "submitting" || panel.kind === "loading"}
              onClick={() => void decline(current)}
            >
              {declineLabel}
            </button>
          </div>
        )}
        {kind === "expired" && <p className="mt-1 text-[var(--feed-text-secondary)]">{t.expiredHelp}</p>}
        {kind === "conflict" && <p className="mt-1 text-[var(--feed-text-secondary)]">{t.conflictHelp}</p>}
        <div id={panelId} hidden={!reviewing}>
          {panel.kind === "select" && (panel.request.kind === "replace" ? (
            panel.targets.length ? (
              <AgentMemorySourceSelection
                source={panel.source}
                replacement={{ targets: panel.targets, onReplace: replace }}
                buttonClass={button}
              />
            ) : <p className="mt-2">{t.noReplaceTarget}</p>
          ) : <AgentMemorySourceSelection source={panel.source} onRemember={remember} buttonClass={button} />)}
          {panel.kind === "review" && (panel.targets.length ? (
            <fieldset className="mt-2 min-w-0 space-y-2">
              <legend className="font-semibold">{t.choose}</legend>
              <p id={warningId} className="text-[var(--feed-text-secondary)]">{t.whole}</p>
              <ul className="max-h-[min(24dvh,14rem)] overflow-auto rounded-md border border-[var(--feed-line)]">
                {panel.targets.map(({ id, content }) => (
                  <li key={id} className="border-b border-[var(--feed-line)] last:border-0">
                    <label className="flex cursor-pointer items-start gap-2 px-3 py-2">
                      <input
                        type="checkbox"
                        className="mt-1 size-4 shrink-0 accent-[var(--polyu-red)]"
                        checked={panel.selected.has(id)}
                        onChange={(event) => selectTarget(id, event.currentTarget.checked)}
                      />
                      <span className="whitespace-pre-wrap break-words [overflow-wrap:anywhere]" lang={contentLangOf(content)}>
                        {content}
                      </span>
                    </label>
                  </li>
                ))}
              </ul>
              <button
                type="button"
                className={button}
                aria-describedby={warningId}
                disabled={panel.selected.size === 0}
                onClick={() => void submit(panel.request, {
                  action: "FORGET",
                  targets: panel.targets.filter(({ id }) => panel.selected.has(id)).map(({ id, version }) => ({ id, version }))
                })}
              >
                {t.forget}
              </button>
            </fieldset>
          ) : <p className="mt-2">{t.empty}</p>)}
        </div>
        <p role="status" className="text-[var(--feed-text-secondary)] [&:not(:empty)]:mt-1">
          {panel.kind === "loading" ? kind === "forget" ? t.loading : t.rememberLoading : panel.kind === "submitting" ? t.submitting : notice && t[notice]}
        </p>
      </div>
    </div>
  );
  return children(memoryPanel, (message) => {
    if (!view.enabled || message.role !== "user" || !message.persisted) return null;
    return (
      <button
        type="button"
        className={button}
        disabled={panel.kind === "submitting" || panel.kind === "loading" || pendingTurns.has(message.id)}
        onClick={() => void submit({ kind: "forget", messageId: message.id }, { action: "REQUEST_FORGET", targets: [] })}
      >
        {t.requestAction}
      </button>
    );
  });
}
