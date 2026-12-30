import { StrictMode, type ReactNode } from "react";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { FeedLangProvider } from "@/components/feed/feedLang";
import { api } from "@/services/api";
import { useAgentChatStore } from "@/stores/agentChatStore";
import { AgentChatPage } from "./AgentChatPage";

vi.mock("@/components/feed/FeedShell", () => ({
  FeedShell: ({ children }: { children: ReactNode }) => <>{children}</>
}));

vi.mock("@/components/agent/AgentMessageList", () => ({
  AgentMessageList: () => null
}));

const question = "图书馆开放时间？";
const sessions = [
  { conversationId: "A", title: "会话 A" },
  { conversationId: "B", title: "会话 B" }
];

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((settle) => { resolve = settle; });
  return { promise, resolve };
}

function renderRoute(entry: string, strict = false) {
  function ChatRoute() {
    const location = useLocation();
    return (
      <>
        <output aria-label="当前地址">{location.pathname}</output>
        <Link to="/chat/A">切换至会话 A</Link>
        <Link to="/chat/B">切换至会话 B</Link>
        <AgentChatPage />
      </>
    );
  }
  const router = (
    <MemoryRouter initialEntries={[entry]}>
      <FeedLangProvider>
        <Routes>
          <Route path="/chat" element={<ChatRoute />} />
          <Route path="/chat/:sessionId" element={<ChatRoute />} />
        </Routes>
      </FeedLangProvider>
    </MemoryRouter>
  );
  render(strict ? <StrictMode>{router}</StrictMode> : router);
}

function installTransport(
  list: () => Promise<{ code: string; data?: typeof sessions; message?: string }>,
  history: () => Promise<unknown[]> = async () => []
) {
  const requested: string[] = [];
  api.defaults.adapter = async (config) => {
    const url = config.url ?? "";
    requested.push(url);
    const data = url === "/agent/v1/conversations"
      ? await list()
      : { code: "0", data: await history() };
    return { config, status: 200, statusText: "OK", headers: {}, data: JSON.stringify(data) };
  };
  const fetch = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(async () =>
    new Response('event: done\ndata: "[DONE]"\n\n', { headers: { "content-type": "text/event-stream" } })
  );
  vi.stubGlobal("fetch", fetch);
  return { fetch, requested };
}

const composerInput = () => screen.getByRole<HTMLTextAreaElement>("textbox", { name: "消息" });
const submit = async () => act(async () => fireEvent.keyDown(composerInput(), { key: "Enter" }));
const compose = (value: string) => fireEvent.change(composerInput(), { target: { value } });

function assertSent(fetch: ReturnType<typeof installTransport>["fetch"], conversationId?: string) {
  expect(fetch).toHaveBeenCalledTimes(1);
  expect(fetch.mock.calls[0]).toEqual([
    expect.stringMatching(/\/agent\/v1\/chat$/),
    expect.objectContaining({ method: "POST", body: JSON.stringify({ question, conversationId }) })
  ]);
}

describe("Agent chat route send ownership", () => {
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
  });

  it("keeps a B draft through list and history confirmation and only sends it explicitly to B", async () => {
    const list = deferred<{ code: string; data: typeof sessions }>();
    const history = deferred<unknown[]>();
    const { fetch, requested } = installTransport(() => list.promise, () => history.promise);
    renderRoute("/chat/B");
    compose(question);
    await submit();
    expect(fetch).not.toHaveBeenCalled();
    expect(requested).toEqual(["/agent/v1/conversations"]);
    expect(composerInput().value).toBe(question);

    await act(async () => list.resolve({ code: "0", data: sessions }));
    expect(requested).toContain("/agent/v1/conversations/B/messages");
    expect(screen.getByText("正在加载会话历史…")).toBeTruthy();
    await submit();
    expect(fetch).not.toHaveBeenCalled();

    await act(async () => history.resolve([]));
    expect(fetch).not.toHaveBeenCalled();
    expect(composerInput().value).toBe(question);
    await submit();
    assertSent(fetch, "B");
  });

  it("keeps a failed deep link in place and does not send while retrying ownership", async () => {
    const first = deferred<{ code: string; message: string }>();
    let list = () => first.promise as Promise<{ code: string; data?: typeof sessions; message?: string }>;
    const { fetch, requested } = installTransport(() => list());
    renderRoute("/chat/unknown");
    compose(question);
    await act(async () => first.resolve({ code: "1", message: "暂时无法加载会话" }));
    expect(screen.getByLabelText("当前地址").textContent).toBe("/chat/unknown");
    await submit();
    expect(composerInput().value).toBe(question);
    expect(fetch).not.toHaveBeenCalled();
    list = async () => ({ code: "0", data: sessions });
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "重试" })));
    expect(screen.getByText("无法打开此会话")).toBeTruthy();
    expect(screen.queryByRole("textbox", { name: "消息" })).toBeNull();
    expect(requested).toEqual(["/agent/v1/conversations", "/agent/v1/conversations"]);
    expect(fetch).not.toHaveBeenCalled();
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "开始新对话" })));
    expect(screen.getByLabelText("当前地址").textContent).toBe("/chat");
    expect(composerInput().value).toBe("");
    compose(question);
    await submit();
    assertSent(fetch);
  });

  it("does not transfer a deferred B draft to A when switching sessions", async () => {
    const list = deferred<{ code: string; data: typeof sessions }>();
    const { fetch, requested } = installTransport(() => list.promise);
    renderRoute("/chat/B");
    compose(question);
    await act(async () => fireEvent.click(screen.getByRole("link", { name: "切换至会话 A" })));
    await act(async () => list.resolve({ code: "0", data: sessions }));
    expect(screen.getByLabelText("当前地址").textContent).toBe("/chat/A");
    expect(requested).not.toContain("/agent/v1/conversations/B/messages");
    expect(composerInput().value).toBe("");
    await submit();
    expect(fetch).not.toHaveBeenCalled();
    compose(question);
    await submit();
    assertSent(fetch, "A");
    await act(async () => fireEvent.click(screen.getByRole("link", { name: "切换至会话 B" })));
    expect(composerInput().value).toBe(question);
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("opens B while A is still selected in the store", async () => {
    const list = deferred<{ code: string; data: typeof sessions }>();
    const { fetch, requested } = installTransport(() => list.promise);
    await useAgentChatStore.getState().loadMessages("A");
    renderRoute("/chat/B");
    compose(question);
    await submit();
    expect(screen.getByLabelText("当前地址").textContent).toBe("/chat/B");
    expect(fetch).not.toHaveBeenCalled();
    await act(async () => list.resolve({ code: "0", data: sessions }));
    expect(requested).toContain("/agent/v1/conversations/B/messages");
    await submit();
    assertSent(fetch, "B");
  });

  it.each([
    { source: "typed question", fromExample: false },
    { source: "welcome example in StrictMode", fromExample: true }
  ])("keeps the follow-up draft when meta changes the URL after a $source", async ({ fromExample }) => {
    const { fetch } = installTransport(async () => ({ code: "0", data: sessions }));
    const stream = new TransformStream<Uint8Array, Uint8Array>();
    const writer = stream.writable.getWriter();
    fetch.mockResolvedValueOnce(new Response(stream.readable, {
      headers: { "content-type": "text/event-stream" }
    }));
    await act(async () => renderRoute("/chat", fromExample));
    if (fromExample) {
      act(() => useAgentChatStore.getState().setDraft(question));
      expect(composerInput().value).toBe(question);
      expect(document.activeElement).toBe(composerInput());

      compose("不发送的编辑");
      act(() => useAgentChatStore.getState().setDraft(question));
      expect(composerInput().value).toBe(question);
    } else {
      compose(question);
    }
    await submit();
    assertSent(fetch);
    expect(composerInput().value).toBe("");

    const followup = "图书馆周末也开放吗？";
    compose(followup);
    await act(async () => {
      await writer.write(new TextEncoder().encode(
        'event: meta\ndata: {"conversationId":"created","taskId":"task-1"}\n\n' +
        'event: finish\ndata: {"messageId":"new-message","messageStatus":"NORMAL"}\n\n' +
        'event: done\ndata: "[DONE]"\n\n'
      ));
      await writer.close();
    });
    expect(screen.getByLabelText("当前地址").textContent).toBe("/chat/created");
    expect(composerInput().value).toBe(followup);
    expect(fetch).toHaveBeenCalledTimes(1);

    act(() => useAgentChatStore.getState().reset());
    expect(useAgentChatStore.getState().composerDraft).toBe("");
    expect(useAgentChatStore.getState().conversationStates).toEqual({});
  });

  it("can send from a native new conversation without waiting for a list", async () => {
    const list = deferred<{ code: string; data: typeof sessions }>();
    const { fetch, requested } = installTransport(() => list.promise);
    renderRoute("/chat");
    compose(question);
    await submit();
    expect(requested).toEqual(["/agent/v1/conversations"]);
    assertSent(fetch);
  });
});
