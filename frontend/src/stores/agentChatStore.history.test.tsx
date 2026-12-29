import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AgentChatInput } from "@/components/agent/AgentChatInput";
import { groupTurns } from "@/components/agent/AgentMessageList";
import { AgentTurnItem } from "@/components/agent/AgentTurn";
import { api } from "@/services/api";
import type { AgentMessageVO } from "@/services/agentService";
import { useAgentChatStore } from "@/stores/agentChatStore";
import type { AgentBlock } from "@/types/agent";

const session = "library";
const otherSession = "canteen";
const question = "图书馆和自习室开放时间？";
const oldQuestion = "之前的问题";
const otherQuestion = "食堂几点关门？";
const answer = "可以先参考图书馆时间。";
const safeFailure = "知识库检索异常，请稍后重试";
const successResult = "图书馆开放至晚上十点。";
const createTime = "2026-12-30T00:30:00";
const toolBlocks: AgentBlock[] = [
  {
    kind: "tool", at: "00:30:00", name: "search_knowledge", displayName: "知识库检索",
    toolCallId: "call-library", batchId: "batch-1", callIndex: 0, status: "done", result: successResult
  },
  {
    kind: "tool", at: "00:30:00", name: "search_knowledge", displayName: "知识库检索",
    toolCallId: "call-study", batchId: "batch-1", callIndex: 1, status: "failed", result: safeFailure
  }
];

function message(id: string, role: "user" | "assistant", content: string): AgentMessageVO {
  return { id, role, content, createTime, messageStatus: "NORMAL" };
}

const olderHistory = [message("11", "user", oldQuestion), message("12", "assistant", "之前的回答")];
const completeHistory = [
  ...olderHistory,
  message("13", "user", question),
  {
    ...message("14", "assistant", answer),
    blocks: [...toolBlocks, { kind: "answer", at: "00:30:01", text: answer } satisfies AgentBlock]
  }
];

function Transcript() {
  const messages = useAgentChatStore((state) => state.messages);
  return (
    <>
      {groupTurns(messages).map((turn) => <AgentTurnItem key={turn.id} turn={turn} />)}
      <AgentChatInput />
    </>
  );
}

function mockStream() {
  const frames = [
    ["meta", { conversationId: session, taskId: "task-1" }],
    ...toolBlocks.map((block) => ["block", { ...block, result: undefined, status: "pending" }]),
    ...toolBlocks.map((block) => ["block", { ...block, result: undefined, status: "running" }]),
    ...toolBlocks.map((block) => ["block", { ...block, ok: block.status === "done" }]),
    ["message", { type: "answer", delta: answer }],
    ["finish", { messageId: "14", messageStatus: "NORMAL" }],
    ["done", "[DONE]"]
  ];
  const fetch = vi.fn<(url: string, init: RequestInit) => Promise<Response>>(async () => new Response(
    frames.map(([event, data]) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`).join(""),
    { headers: { "content-type": "text/event-stream" } }
  ));
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

function mockHistory(history: () => AgentMessageVO[] | Promise<AgentMessageVO[]>) {
  api.defaults.adapter = async (config) => {
    expect(config.method).toBe("get");
    const id = config.url?.split("/").slice(-2)[0];
    expect([session, otherSession]).toContain(id);
    const data = id === session ? await history() : [message("20", "user", otherQuestion)];
    return { config, status: 200, statusText: "OK", headers: {}, data: JSON.stringify({ code: "0", data }) };
  };
}

function assertMixedOutcome() {
  const failedRow = screen.getByText(safeFailure).closest(".agent-row") as HTMLElement;
  const successfulRow = screen.getByText(successResult).closest(".agent-row") as HTMLElement;
  expect(within(failedRow).getByText("失败")).toBeTruthy();
  expect(within(successfulRow).getByText("完成")).toBeTruthy();
  expect(screen.getAllByText(safeFailure)).toHaveLength(1);
  expect(screen.getAllByText(successResult)).toHaveLength(1);
  expect(screen.getByText(answer)).toBeTruthy();
  expect(screen.queryByText(otherQuestion)).not.toBeTruthy();
}

const loadHistory = (id: string) => useAgentChatStore.getState().loadMessages(id);

describe("Agent chat tool results across history loads", () => {
  const originalAdapter = api.defaults.adapter;

  beforeEach(() => {
    useAgentChatStore.getState().reset();
    vi.stubGlobal("matchMedia", () => ({
      matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn()
    }));
  });

  afterEach(() => {
    cleanup();
    api.defaults.adapter = originalAdapter;
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("keeps a mixed tool outcome consistent through a switch and a fresh history load", async () => {
    const fetch = mockStream();
    let history = olderHistory;
    mockHistory(() => history);
    render(<Transcript />);
    await act(() => loadHistory(session));
    fireEvent.change(screen.getByRole("textbox", { name: "消息" }), { target: { value: question } });
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "发送" })));
    assertMixedOutcome();

    history = completeHistory;
    await act(() => loadHistory(otherSession));
    expect(screen.getByText(otherQuestion)).toBeTruthy();
    expect(screen.queryByText(safeFailure)).not.toBeTruthy();
    await act(() => loadHistory(session));
    assertMixedOutcome();

    await act(async () => {
      useAgentChatStore.getState().reset();
      await loadHistory(session);
    });
    assertMixedOutcome();
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0]).toEqual([
      expect.stringMatching(/\/agent\/v1\/chat$/),
      expect.objectContaining({ method: "POST", body: JSON.stringify({ question, conversationId: session }) })
    ]);
  });

  it("keeps a finished tool outcome when an older history response reaches a revisited session", async () => {
    const fetch = mockStream();
    let releaseHistory: (history: AgentMessageVO[]) => void = () => undefined;
    const pendingHistory = new Promise<AgentMessageVO[]>((resolve) => { releaseHistory = resolve; });
    let history: AgentMessageVO[] | Promise<AgentMessageVO[]> = olderHistory;
    mockHistory(() => history);
    render(<Transcript />);
    await act(() => loadHistory(session));
    await act(() => loadHistory(otherSession));

    history = pendingHistory;
    let loading: Promise<void> | undefined;
    act(() => { loading = loadHistory(session); });
    expect(screen.getByText(oldQuestion)).toBeTruthy();
    fireEvent.change(screen.getByRole("textbox", { name: "消息" }), { target: { value: question } });
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "发送" })));
    assertMixedOutcome();

    await act(async () => {
      releaseHistory(olderHistory);
      await loading;
    });
    expect(screen.getByText(oldQuestion)).toBeTruthy();
    assertMixedOutcome();
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("keeps a draft and resumes sending after the session history settles", async () => {
    const fetch = mockStream();
    let releaseHistory: (history: AgentMessageVO[]) => void = () => undefined;
    const pendingHistory = new Promise<AgentMessageVO[]>((resolve) => { releaseHistory = resolve; });
    const history = vi.fn(() => pendingHistory);
    mockHistory(history);
    render(<Transcript />);

    let loading: Promise<void> | undefined;
    act(() => { loading = loadHistory(session); });
    const input = screen.getByRole<HTMLInputElement>("textbox", { name: "消息" });
    const send = screen.getByRole<HTMLButtonElement>("button", { name: "发送" });
    fireEvent.change(input, { target: { value: question } });
    expect(send.disabled).toBe(true);
    fireEvent.keyDown(input, { key: "Enter" });
    await act(() => useAgentChatStore.getState().sendMessage(question));
    expect(input.value).toBe(question);
    expect(fetch).not.toHaveBeenCalled();

    // Revisiting a session with a pending response keeps its original history load.
    await act(() => loadHistory(otherSession));
    await act(() => loadHistory(session));
    expect(history).toHaveBeenCalledTimes(1);
    expect(send.disabled).toBe(true);

    await act(async () => {
      releaseHistory(olderHistory);
      await loading;
    });
    expect(screen.getByText(oldQuestion)).toBeTruthy();
    expect(send.disabled).toBe(false);
    await act(async () => fireEvent.click(send));
    assertMixedOutcome();
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("retains the draft when history fails and retries the history on return", async () => {
    const fetch = mockStream();
    const showError = vi.spyOn(toast, "error").mockImplementation(() => "");
    let rejectHistory: (error: Error) => void = () => undefined;
    let history: AgentMessageVO[] | Promise<AgentMessageVO[]> = new Promise<AgentMessageVO[]>((_resolve, reject) => {
      rejectHistory = reject;
    });
    mockHistory(() => history);
    render(<Transcript />);

    let loading: Promise<void> | undefined;
    act(() => { loading = loadHistory(session); });
    const input = screen.getByRole<HTMLInputElement>("textbox", { name: "消息" });
    const send = screen.getByRole<HTMLButtonElement>("button", { name: "发送" });
    fireEvent.change(input, { target: { value: question } });
    expect(screen.getByText("正在加载会话历史…")).toBeTruthy();

    await act(async () => {
      rejectHistory(new Error("历史暂不可用"));
      await loading;
    });
    expect(showError).toHaveBeenCalled();
    expect(send.disabled).toBe(false);
    expect(input.value).toBe(question);
    expect(fetch).not.toHaveBeenCalled();

    history = olderHistory;
    await act(() => loadHistory(otherSession));
    await act(() => loadHistory(session));
    expect(screen.getByText(oldQuestion)).toBeTruthy();
    expect(input.value).toBe(question);
    await act(async () => fireEvent.keyDown(input, { key: "Enter" }));
    assertMixedOutcome();
    expect(fetch).toHaveBeenCalledTimes(1);
  });
});
