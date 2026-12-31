import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { FeedLangProvider } from "@/components/feed/feedLang";
import { api } from "@/services/api";
import { useAgentChatStore } from "@/stores/agentChatStore";
import { useAuthStore } from "@/stores/authStore";
import { AgentChatPage } from "./AgentChatPage";

vi.mock("@/components/feed/FeedShell", () => ({
  FeedShell: ({ children }: { children: ReactNode }) => <>{children}</>
}));

vi.mock("@/components/agent/AgentMessageList", () => ({
  AgentMessageList: ({ messages, renderUserAction }: {
    messages: import("@/types/agent").AgentMessage[];
    renderUserAction?: (message: import("@/types/agent").AgentMessage) => ReactNode;
  }) => <>{messages.map((message) => <div key={message.id}>{renderUserAction?.(message)}</div>)}</>
}));

const base = "/api/ragent/agent/v1/memory/forget";
const pending = (conversationId: string, reveal = false) =>
  `${base}/pending?conversationId=${conversationId}${reveal ? "&reveal=true" : ""}`;
const first = { messageId: "user-question-1" };
const second = { messageId: "user-question-2" };
const item = { id: "test-1", version: "2026-12-31T11:13:15.123456", content: "Synthetic preference and extra detail" };
const history = [
  { id: first.messageId, role: "user", content: "Synthetic original A1" },
  { id: "synthetic-answer-1", role: "assistant", content: "Synthetic answer" },
  { id: second.messageId, role: "user", content: "Synthetic original A2" }
];
const other = { id: "test-2", version: "opaque-v2", content: "Synthetic other memory" };
const result = (data: unknown) => Response.json({ code: "0", data });
const metadata = (requests = [first], targets: typeof item[] = []) => result({ requests, targets });
const account = (userId: string, role = "user") => {
  useAuthStore.setState({ user: { userId, role }, isAuthenticated: true, isGuest: role === "guest" });
};

function deferred() {
  let resolve!: (value: Response) => void;
  const promise = new Promise<Response>((finish) => { resolve = finish; });
  return { promise, resolve };
}

function openPage(entry = "/chat/A") {
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <FeedLangProvider>
        <Link to="/chat/B">Open conversation B</Link>
        <Routes>
          <Route path="/chat/:sessionId" element={<AgentChatPage />} />
        </Routes>
      </FeedLangProvider>
    </MemoryRouter>
  );
}

type Transport = (url: string, init?: RequestInit) => Response | Promise<Response>;

function installTransport(handle: Transport, fallbackHistory = history) {
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    if (url === "/api/ragent/agent/v1/chat") {
      return new Response('event: done\ndata: "[DONE]"\n\n', { headers: { "content-type": "text/event-stream" } });
    }
    if (url.endsWith("/conversations/A/messages")) return result(fallbackHistory);
    return handle(url, init);
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

const click = (name: string) => act(async () => fireEvent.click(screen.getByRole("button", { name })));
const reveal = () => click("Review memories to forget");
const confirm = () => click("Forget the selected entries in full");

describe("Forget pending requests in a signed-in Agent chat", () => {
  const originalAdapter = api.defaults.adapter;
  const originalAuth = useAuthStore.getState();

  beforeEach(() => {
    useAgentChatStore.getState().reset();
    account("member-a");
    localStorage.setItem("polyu.feed.lang", "en");
    vi.stubGlobal("matchMedia", () => ({
      matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn()
    }));
    api.defaults.adapter = async (config) => ({
      config,
      status: 200,
      statusText: "OK",
      headers: {},
      data: JSON.stringify({
        code: "0",
        data: config.url === "/agent/v1/conversations"
          ? [{ conversationId: "A", title: "First" }, { conversationId: "B", title: "Second" }]
          : config.url === "/agent/v1/conversations/A/messages" ? [
              { id: first.messageId, role: "user", content: "Synthetic original A1" },
              { id: "synthetic-answer-1", role: "assistant", content: "Synthetic answer" },
              { id: second.messageId, role: "user", content: "Synthetic original A2" }
            ] : []
      })
    });
  });

  afterEach(() => {
    cleanup();
    api.defaults.adapter = originalAdapter;
    useAuthStore.setState(originalAuth);
    localStorage.removeItem("polyu.feed.lang");
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it("reveals on demand, sends only selected versions, and waits for confirmed deletion without blocking chat", async () => {
    const submitted = deferred();
    let requests = [first];
    const fetch = installTransport((url) => {
      if (url === pending("A")) return metadata(requests);
      if (url === pending("A", true)) return metadata(requests, [item, other]);
      if (url === `${base}/resolve`) return submitted.promise;
      throw new Error("Unexpected URL");
    });

    await act(async () => openPage());
    expect(screen.getByText("Forgetting is still pending")).toBeTruthy();
    expect(screen.queryByText(item.content)).toBeNull();
    expect(fetch.mock.calls.filter(([url]) => url.includes("/memory/forget")).map(([url]) => url)).toEqual([pending("A")]);

    await reveal();
    expect(fetch.mock.calls.find(([url]) => url === pending("A", true))).toEqual([pending("A", true), expect.objectContaining({ method: "GET", cache: "no-store" })]);
    expect(screen.getByText(/each selected entry in full.*other details.*chat history stays/i)).toBeTruthy();
    const submit = screen.getByRole<HTMLButtonElement>("button", { name: "Forget the selected entries in full" });
    expect(submit.disabled).toBe(true);
    fireEvent.click(screen.getByRole("checkbox", { name: item.content }));
    await act(async () => {
      fireEvent.click(submit);
      fireEvent.click(submit);
    });

    const expected = { conversationId: "A", messageId: first.messageId, action: "FORGET", targets: [{ id: item.id, version: item.version }] };
    expect(fetch.mock.calls.filter(([url]) => url.endsWith("/resolve"))).toEqual([
      [`${base}/resolve`, expect.objectContaining({ method: "POST", body: JSON.stringify(expected), cache: "no-store" })]
    ]);
    expect(screen.queryByText(item.content)).toBeNull();
    expect(screen.getByText("Submitting…")).toBeTruthy();
    expect(screen.queryByText("The selected memory entries were deleted in full.")).toBeNull();

    const composer = screen.getByRole("textbox", { name: "Message" });
    fireEvent.change(composer, { target: { value: "Synthetic unrelated question?" } });
    await act(async () => fireEvent.keyDown(composer, { key: "Enter" }));
    expect(fetch.mock.calls).toContainEqual([
      "/api/ragent/agent/v1/chat",
      expect.objectContaining({ body: JSON.stringify({ question: "Synthetic unrelated question?", conversationId: "A" }) })
    ]);

    requests = [];
    await act(async () => submitted.resolve(result({ status: "FORGOTTEN" })));
    expect(screen.getByText("The selected memory entries were deleted in full.")).toBeTruthy();
    expect(screen.queryByText("Forgetting is still pending")).toBeNull();
    expect(screen.queryByText(other.content)).toBeNull();
    expect(Object.values(localStorage).join()).not.toContain(item.content);
    expect(Object.values(sessionStorage).join()).not.toContain(item.content);
  });

  it("discovers asynchronous requests, closes expired review, and restores metadata only on page refresh", async () => {
    vi.useFakeTimers();
    let requests: typeof first[] = [];
    const fetch = installTransport((url) =>
      metadata(requests, url === pending("A", true) ? [item] : []));
    const rendered = await act(async () => openPage());
    expect(screen.queryByText("Forgetting is still pending")).toBeNull();

    requests = [first];
    await act(async () => vi.advanceTimersByTimeAsync(8000));
    await reveal();
    expect(screen.getByRole("checkbox", { name: item.content })).toBeTruthy();
    requests = [];
    await act(async () => vi.advanceTimersByTimeAsync(8000));
    expect(screen.getByText("This request is no longer pending.")).toBeTruthy();
    expect(screen.queryByText(item.content)).toBeNull();
    expect(screen.queryByText("The selected memory entries were deleted in full.")).toBeNull();

    requests = [first];
    rendered.unmount();
    await act(async () => openPage());
    expect(screen.getByText("Forgetting is still pending")).toBeTruthy();
    expect(screen.queryByText(item.content)).toBeNull();
    expect(fetch.mock.calls.filter(([url]) => url === pending("A", true))).toHaveLength(1);
  });

  it("declines the chosen request without revealing content and submits an empty selection", async () => {
    let requests = [first, second];
    const fetch = installTransport((url) => {
      if (url !== `${base}/resolve`) return metadata(requests);
      requests = [first];
      return result({ status: "DECLINED" });
    });
    await act(async () => openPage());
    const selector = screen.getByRole("combobox", { name: "Original question" });
    expect(screen.getByRole("option", { name: "Turn 1 question" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "Turn 2 question" })).toBeTruthy();
    expect(screen.queryByText("Synthetic original A2")).toBeNull();
    fireEvent.change(selector, { target: { value: `forget:${second.messageId}` } });
    await click("Decline this request");
    expect(fetch.mock.calls.filter(([url]) => url === pending("A", true))).toEqual([]);
    expect(fetch.mock.calls.find(([url]) => url === `${base}/resolve`)?.[1]?.body).toBe(JSON.stringify({
      conversationId: "A", messageId: second.messageId, action: "DECLINE", targets: []
    }));
    expect(screen.getByText("This forget request was declined.")).toBeTruthy();
    expect(screen.getByText("Forgetting is still pending")).toBeTruthy();
  });

  it.each([
    { status: "STALE", text: /The memories changed/ },
    { status: "BUSY", text: /Memories are being updated/ },
    { status: "unknown", text: /The result could not be confirmed/ }
  ])("clears the old selection after $status and lets the user review again", async ({ status, text }) => {
    let fresh = false;
    const fetch = installTransport((url) => {
      if (url === pending("A", true)) return metadata([first], [{ ...item, version: fresh ? "fresh" : item.version }]);
      if (url === `${base}/resolve`) {
        fresh = true;
        if (status === "unknown") throw new TypeError("Synthetic offline error");
        return result({ status });
      }
      return metadata();
    });
    await act(async () => openPage());
    await reveal();
    fireEvent.click(screen.getByRole("checkbox", { name: item.content }));
    await confirm();
    expect(screen.getByText(text)).toBeTruthy();
    expect(screen.queryByText(item.content)).toBeNull();
    expect(fetch.mock.calls.filter(([url]) => url === `${base}/resolve`)).toHaveLength(1);
    await reveal();
    expect(screen.getByRole<HTMLInputElement>("checkbox", { name: item.content }).checked).toBe(false);
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Forget the selected entries in full" }).disabled).toBe(true);
  });

  it("does not show the old conversation's delayed body after switching sessions", async () => {
    const response = deferred();
    const fetch = installTransport((url) => {
      if (url === pending("A", true)) return response.promise;
      return metadata(url === pending("A") ? [first] : []);
    });
    await act(async () => openPage());
    await reveal();
    expect(screen.getByText("Loading memories to review…")).toBeTruthy();

    await act(async () => fireEvent.click(screen.getByRole("link", { name: "Open conversation B" })));
    expect(fetch.mock.calls.find(([url]) => url === pending("A", true))?.[1]?.signal?.aborted).toBe(true);
    await act(async () => response.resolve(metadata([first], [item])));
    expect(screen.queryByText(item.content)).toBeNull();
    expect(screen.queryByText("Forgetting is still pending")).toBeNull();
  });

  it("drops sensitive state on account change and ignores a delayed result", async () => {
    const submitted = deferred();
    let previousAccount = true;
    const fetch = installTransport((url) => {
      if (url === `${base}/resolve`) return submitted.promise;
      if (url === pending("A", true)) return metadata([first], [item]);
      return metadata(previousAccount ? [first] : []);
    });
    await act(async () => openPage());
    await reveal();
    fireEvent.click(screen.getByRole("checkbox", { name: item.content }));
    await confirm();

    previousAccount = false;
    await act(async () => account("member-b"));
    expect(fetch.mock.calls.find(([url]) => url === `${base}/resolve`)?.[1]?.signal?.aborted).toBe(true);
    await act(async () => submitted.resolve(result({ status: "FORGOTTEN" })));
    expect(screen.queryByText("The selected memory entries were deleted in full.")).toBeNull();
    expect(screen.queryByText(item.content)).toBeNull();
  });

  it("matches a newly arrived server ID to its actual turn without copying original content", async () => {
    const latest = { messageId: "persisted-live-message" };
    const original = "Synthetic request content that belongs in the transcript only";
    const fetch = installTransport(() => metadata([latest]), [
      ...history,
      { id: latest.messageId, role: "user", content: original }
    ]);
    await act(async () => openPage());
    expect(screen.getByText("Turn 3 question")).toBeTruthy();
    expect(screen.queryByText(original)).toBeNull();
    expect(fetch.mock.calls.some(([url]) => url.endsWith("/conversations/A/messages"))).toBe(true);
  });

  it("keeps unmatched pending IDs out of the review controls", async () => {
    installTransport(() => metadata([{ messageId: "unmatched-id" }]));
    await act(async () => openPage());
    expect(screen.queryByText("Forgetting is still pending")).toBeNull();
    expect(screen.queryByRole("button", { name: "Review memories to forget" })).toBeNull();
  });

  it("stops checking this conversation when the feature is disabled", async () => {
    vi.useFakeTimers();
    const fetch = installTransport(() => result({ enabled: false, requests: [], targets: [] }));
    await act(async () => openPage());
    await act(async () => vi.advanceTimersByTimeAsync(24000));
    expect(fetch.mock.calls.map(([url]) => url)).toEqual([pending("A")]);
    expect(screen.queryByText("Forgetting is still pending")).toBeNull();
    expect(screen.queryByRole("button", { name: "Review memories to forget" })).toBeNull();
  });

  it("renders Chinese controls and never checks for pending requests as a guest", async () => {
    localStorage.removeItem("polyu.feed.lang");
    account("guest-a", "guest");
    const fetch = installTransport(() => metadata());
    await act(async () => openPage());
    expect(fetch).not.toHaveBeenCalled();
    expect(screen.queryByText("遗忘尚未完成")).toBeNull();
    await act(async () => account("member-a"));
    expect(screen.getByText("遗忘尚未完成")).toBeTruthy();
    expect(screen.getByRole("button", { name: "查看可遗忘的记忆" })).toBeTruthy();
  });

  it("submits the actively read version and original UTF-16 coordinates across CRLF, CR and emoji", async () => {
    const original = "head\r\n😀 chosen\rtail";
    let heldWrites = [{ messageId: first.messageId, version: "metadata-v1" }];
    const write = deferred();
    const fetch = installTransport((url) => {
      if (url === `${base}/resolve`) return write.promise;
      if (url.includes("revealSource")) {
        return result({ requests: [], targets: [], source: { messageId: first.messageId, version: "exact-v2", content: original } });
      }
      return result({ requests: [], targets: [], heldWrites });
    });

    await act(async () => openPage());
    expect(screen.getByText("A memory needs your confirmation")).toBeTruthy();
    expect(screen.queryByRole("textbox", { name: "Your original question" })).toBeNull();
    expect(fetch.mock.calls.some(([url]) => url.includes("revealSource"))).toBe(false);
    await click("Select a passage from your original question");
    expect(fetch.mock.calls).toContainEqual([
      `${pending("A")}&revealSource=${first.messageId}`,
      expect.objectContaining({ method: "GET", cache: "no-store" })
    ]);
    const source = screen.getByRole<HTMLTextAreaElement>("textbox", { name: "Your original question" });
    expect(source.value).toBe("head\n😀 chosen\ntail");
    expect(source.readOnly).toBe(true);
    const confirm = screen.getByRole<HTMLButtonElement>("button", { name: "Remember the selected passage" });
    expect(confirm.disabled).toBe(true);

    act(() => source.focus());
    source.setSelectionRange(6, 8);
    fireEvent.keyUp(source, { key: "ArrowRight" });
    expect(confirm.disabled).toBe(true);
    source.setSelectionRange(5, 17);
    fireEvent.keyUp(source, { key: "ArrowRight" });
    expect(screen.getByText("Selected passage")).toBeTruthy();
    expect(screen.getByText("Selected passage").nextElementSibling?.textContent).toBe("😀 chosen\rta");
    expect(confirm.disabled).toBe(false);
    expect(fetch.mock.calls.some(([url]) => url.endsWith("/resolve"))).toBe(false);

    await act(async () => {
      fireEvent.click(confirm);
      fireEvent.click(confirm);
    });
    expect(fetch.mock.calls.filter(([url]) => url.endsWith("/resolve"))).toEqual([
      [`${base}/resolve`, expect.objectContaining({ method: "POST", body: JSON.stringify({
        conversationId: "A",
        messageId: first.messageId,
        action: "REMEMBER",
        targets: [],
        selection: { version: "exact-v2", start: 6, end: 18 }
      }) })]
    ]);
    expect(original.slice(6, 18)).toBe("😀 chosen\rta");
    expect(screen.queryByRole("textbox", { name: "Your original question" })).toBeNull();
    expect(screen.queryByText("The selected passage was saved in long-term memory.")).toBeNull();

    heldWrites = [];
    await act(async () => write.resolve(result({ status: "REMEMBERED" })));
    expect(screen.getByText("The selected passage was saved in long-term memory.")).toBeTruthy();
    expect(Object.values(localStorage).join()).not.toContain("chosen");
  });

  it("declines with the held request version without reading the original question", async () => {
    let heldWrites = [{ messageId: first.messageId, version: "decline-v1" }];
    const fetch = installTransport((url) => {
      if (!url.endsWith("/resolve")) return result({ requests: [], targets: [], heldWrites });
      heldWrites = [];
      return result({ status: "DECLINED" });
    });
    await act(async () => openPage());
    await click("Decline to remember from this question");
    expect(fetch.mock.calls.some(([url]) => url.includes("revealSource"))).toBe(false);
    expect(fetch.mock.calls.find(([url]) => url.endsWith("/resolve"))?.[1]?.body).toEqual(JSON.stringify({
      conversationId: "A", messageId: first.messageId, action: "DECLINE", targets: [], selection: { version: "decline-v1" }
    }));
    expect(screen.getByText("You declined to remember from this question.")).toBeTruthy();
  });

  it("shows both request types and never reveals a response for a different source message", async () => {
    const otherSource = "Mismatched synthetic source";
    const fetch = installTransport((url) => {
      if (url.includes("revealSource")) return result({
        requests: [], targets: [], source: { messageId: second.messageId, version: "other", content: otherSource }
      });
      return result({
        requests: [first], targets: [], heldWrites: [{ messageId: first.messageId, version: "remember-v1" }]
      });
    });
    await act(async () => openPage());
    const select = screen.getByRole("combobox", { name: "Original question" });
    expect(screen.getByRole("option", { name: "Turn 1 question · forget memories" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "Turn 1 question · remember a passage" })).toBeTruthy();
    fireEvent.change(select, { target: { value: `remember:${first.messageId}` } });
    await click("Select a passage from your original question");
    expect(screen.getByText("This request is no longer pending.")).toBeTruthy();
    expect(screen.queryByText(otherSource)).toBeNull();
    expect(screen.queryByRole("textbox", { name: "Your original question" })).toBeNull();
    expect(screen.getByRole("button", { name: "Review memories to forget" })).toBeTruthy();
    expect(fetch.mock.calls.some(([url]) => url.endsWith("/resolve"))).toBe(false);
  });

  it("cancels an in-flight original-question read when changing accounts on the same conversation", async () => {
    const reply = deferred();
    const original = "Late synthetic original question";
    const fetch = installTransport((url) => {
      if (url.includes("revealSource")) return reply.promise;
      return result({
        requests: [], targets: [], heldWrites: [{ messageId: first.messageId, version: "old" }]
      });
    });
    await act(async () => openPage());
    await click("Select a passage from your original question");
    await act(async () => account("member-b"));
    expect(fetch.mock.calls.find(([url]) => url.includes("revealSource"))?.[1]?.signal?.aborted).toBe(true);
    await act(async () => reply.resolve(result({
      requests: [], targets: [], source: { messageId: first.messageId, version: "old", content: original }
    })));
    expect(screen.queryByText(original)).toBeNull();
    expect(screen.queryByRole("textbox", { name: "Your original question" })).toBeNull();
  });

  it.each([
    { status: "INVALID_SELECTION", notice: /The passage could not be saved/ },
    { status: "CAPACITY_EXCEEDED", notice: /Long-term memory is full/ },
    { status: "STALE", notice: /The original question or request changed/ }
  ])("clears the selected passage without claiming success after $status", async ({ status, notice }) => {
    const raw = "   Synthetic content " + "x".repeat(501);
    installTransport((url) => {
      if (url.endsWith("/resolve")) return result({ status });
      if (url.includes("revealSource")) return result({
        requests: [], targets: [], source: { messageId: first.messageId, version: "preview-v1", content: raw }
      });
      return result({ requests: [], targets: [], heldWrites: [{ messageId: first.messageId, version: "preview-v1" }] });
    });
    await act(async () => openPage());
    await click("Select a passage from your original question");
    const source = screen.getByRole<HTMLTextAreaElement>("textbox", { name: "Your original question" });
    const confirm = screen.getByRole<HTMLButtonElement>("button", { name: "Remember the selected passage" });
    act(() => source.focus());
    source.setSelectionRange(0, 3);
    fireEvent.keyUp(source, { key: "ArrowRight" });
    expect(confirm.disabled).toBe(true);
    source.select();
    fireEvent.keyUp(source, { key: "ArrowRight" });
    expect(confirm.disabled).toBe(true);
    source.setSelectionRange(0, 12);
    fireEvent.keyUp(source, { key: "ArrowRight" });
    await click("Remember the selected passage");
    expect(screen.getByText(notice)).toBeTruthy();
    expect(screen.queryByRole("textbox", { name: "Your original question" })).toBeNull();
    expect(screen.queryByText("The selected passage was saved in long-term memory.")).toBeNull();
  });

  it("reveals complete old memories and replaces only the one explicitly selected with a version-bound original passage", async () => {
    const original = "head\r\n😀 chosen\rtail";
    const fullOld = { ...item, content: "Complete old synthetic memory\nSecond detail kept visible" };
    const resolve = deferred();
    let heldUpdates = [{ messageId: first.messageId, version: "index-v1" }];
    const fetch = installTransport((url) => {
      if (url.endsWith("/resolve")) return resolve.promise;
      if (url.includes("revealUpdate")) return result({
        requests: [], targets: [fullOld, other],
        source: { messageId: first.messageId, version: "source-v2", content: original }
      });
      return result({ requests: [], targets: [], heldUpdates });
    });

    await act(async () => openPage());
    expect(screen.queryByText(/Second detail kept visible/)).toBeNull();
    expect(screen.queryByRole("textbox", { name: "Your original question" })).toBeNull();
    expect(fetch.mock.calls.some(([url]) => url.includes("revealUpdate"))).toBe(false);
    await click("Review old memories and select a replacement");
    expect(fetch.mock.calls).toContainEqual([
      `${pending("A")}&revealUpdate=${first.messageId}`,
      expect.objectContaining({ method: "GET", cache: "no-store" })
    ]);
    const old = screen.getByRole<HTMLInputElement>("radio", { name: /Complete old synthetic memory\s+Second detail kept visible/ });
    const untouched = screen.getByRole<HTMLInputElement>("radio", { name: other.content });
    const confirm = screen.getByRole<HTMLButtonElement>("button", { name: "Replace the entire old memory" });
    expect(old.checked).toBe(false);
    expect(untouched.checked).toBe(false);
    expect(confirm.disabled).toBe(true);

    const source = screen.getByRole<HTMLTextAreaElement>("textbox", { name: "Your original question" });
    act(() => source.focus());
    source.setSelectionRange(5, 17);
    fireEvent.keyUp(source, { key: "ArrowRight" });
    expect(confirm.disabled).toBe(true);
    fireEvent.click(untouched);
    fireEvent.click(old);
    expect(old.checked).toBe(true);
    expect(untouched.checked).toBe(false);
    expect(confirm.disabled).toBe(false);
    expect(screen.getByText("Full old memory").nextElementSibling?.textContent).toBe(fullOld.content);
    expect(screen.getByText("New passage").nextElementSibling?.textContent).toBe("😀 chosen\rta");
    expect(screen.getByText(/replaces the entire selected memory entry/)).toBeTruthy();
    expect(fetch.mock.calls.some(([url]) => url.endsWith("/resolve"))).toBe(false);
    await act(async () => {
      fireEvent.click(confirm);
      fireEvent.click(confirm);
    });
    expect(fetch.mock.calls.filter(([url]) => url.endsWith("/resolve"))).toEqual([
      [`${base}/resolve`, expect.objectContaining({ method: "POST", body: JSON.stringify({
        conversationId: "A", messageId: first.messageId, action: "REPLACE",
        targets: [{ id: item.id, version: item.version }],
        selection: { version: "source-v2", start: 6, end: 18 }
      }) })]
    ]);
    expect(screen.queryByRole("textbox", { name: "Your original question" })).toBeNull();
    expect(screen.queryByText(/Second detail kept visible/)).toBeNull();
    expect(screen.queryByText("The selected passage replaced the entire old memory.")).toBeNull();
    heldUpdates = [];
    await act(async () => resolve.resolve(result({ status: "REPLACED" })));
    expect(screen.getByText("The selected passage replaced the entire old memory.")).toBeTruthy();
  });

  it.each([
    { status: "STALE", feedback: /The original question or old memory changed/ },
    { status: "CONFLICT", feedback: /Another memory already contains this exact passage/ }
  ])("clears both choices and re-reads after a $status replacement", async ({ status, feedback }) => {
    let version = "first";
    const fetch = installTransport((url) => {
      if (url.endsWith("/resolve")) {
        version = "second";
        return result({ status });
      }
      if (url.includes("revealUpdate")) return result({
        requests: [], targets: [{ ...item, version }],
        source: { messageId: first.messageId, version, content: "Original synthetic source" }
      });
      return result({ requests: [], targets: [], heldUpdates: [{ messageId: first.messageId, version }] });
    });
    await act(async () => openPage());
    await click("Review old memories and select a replacement");
    fireEvent.click(screen.getByRole("radio", { name: item.content }));
    const source = screen.getByRole<HTMLTextAreaElement>("textbox", { name: "Your original question" });
    act(() => source.focus());
    source.setSelectionRange(0, 8);
    fireEvent.keyUp(source, { key: "ArrowRight" });
    await click("Replace the entire old memory");
    expect(screen.getByText(feedback)).toBeTruthy();
    expect(screen.queryByRole("textbox", { name: "Your original question" })).toBeNull();
    expect(screen.queryByRole("radio")).toBeNull();
    await click("Review old memories and select a replacement");
    expect(screen.getByRole<HTMLInputElement>("radio").checked).toBe(false);
    expect(screen.queryByText("New passage")).toBeNull();
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Replace the entire old memory" }).disabled).toBe(true);
    expect(fetch.mock.calls.filter(([url]) => url.includes("revealUpdate"))).toHaveLength(2);
  });

  it("allows only declining a mixed request and submits its version without revealing any content", async () => {
    const fetch = installTransport((url) => {
      if (url.endsWith("/resolve")) return result({ status: "DECLINED" });
      return result({
        requests: [], targets: [], heldConflicts: [{ messageId: first.messageId, version: "conflict-v1" }]
      });
    });
    await act(async () => openPage());
    expect(screen.getByText(/memory actions that cannot be handled together/)).toBeTruthy();
    expect(screen.getByText(/send new messages that state separately/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /review old memories|select a passage/i })).toBeNull();
    await click("Decline this mixed request");
    expect(fetch.mock.calls.some(([url]) => url.includes("reveal"))).toBe(false);
    expect(fetch.mock.calls.find(([url]) => url.endsWith("/resolve"))?.[1]?.body).toBe(JSON.stringify({
      conversationId: "A", messageId: first.messageId, action: "DECLINE", targets: [], selection: { version: "conflict-v1" }
    }));
    expect(screen.getByText("You declined this mixed request.")).toBeTruthy();
  });

  it("does not show a confirm control with no eligible replacement target and reveals no source after closing", async () => {
    const fetch = installTransport((url) => {
      if (url.includes("revealUpdate")) return result({
        requests: [], targets: [], source: { messageId: first.messageId, version: "exact-v2", content: "Unavailable source" }
      });
      return result({ requests: [], targets: [], heldUpdates: [{ messageId: first.messageId, version: "index-v1" }] });
    });
    await act(async () => openPage());
    await click("Review old memories and select a replacement");
    expect(screen.getByText(/no old memory available to replace/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Replace the entire old memory" })).toBeNull();
    await click("Close passage selection");
    expect(screen.queryByText("Unavailable source")).toBeNull();
    expect(fetch.mock.calls.some(([url]) => url.endsWith("/resolve"))).toBe(false);
  });

  it("aborts a late replacement reveal after changing conversations", async () => {
    const reply = deferred();
    const fetch = installTransport((url) => {
      if (url.includes("revealUpdate")) return reply.promise;
      return result({
        requests: [], targets: [], heldUpdates: url === pending("A") ? [{ messageId: first.messageId, version: "old" }] : []
      });
    });
    await act(async () => openPage());
    await click("Review old memories and select a replacement");
    await act(async () => fireEvent.click(screen.getByRole("link", { name: "Open conversation B" })));
    expect(fetch.mock.calls.find(([url]) => url.includes("revealUpdate"))?.[1]?.signal?.aborted).toBe(true);
    await act(async () => reply.resolve(result({
      requests: [], targets: [item], source: { messageId: first.messageId, version: "old", content: "Late replacement source" }
    })));
    expect(screen.queryByText("Late replacement source")).toBeNull();
    expect(screen.queryByText(item.content)).toBeNull();
  });

  it("opens a forget request from an original user turn without revealing or deleting anything", async () => {
    let requests: typeof first[] = [];
    const fetch = installTransport((url) => {
      if (url.endsWith("/resolve")) {
        requests = [first];
        return result({ status: "FORGET_REQUESTED" });
      }
      return result({ enabled: true, requests, targets: [] });
    });
    await act(async () => openPage());
    const actions = screen.getAllByRole("button", { name: "Request forgetting" });
    expect(actions).toHaveLength(2);
    await act(async () => fireEvent.click(actions[0]));
    expect(fetch.mock.calls.find(([url]) => url.endsWith("/resolve"))?.[1]?.body).toBe(JSON.stringify({
      conversationId: "A", messageId: first.messageId, action: "REQUEST_FORGET", targets: []
    }));
    expect(screen.getByText(/Forget request opened/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Review memories to forget" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Forget the selected entries in full" })).toBeNull();
    expect(fetch.mock.calls.some(([url]) => url.includes("reveal"))).toBe(false);
  });

  it("never offers the turn action with the flag disabled", async () => {
    installTransport(() => result({ enabled: false, requests: [], targets: [] }));
    await act(async () => openPage());
    expect(screen.queryByRole("button", { name: "Request forgetting" })).toBeNull();
  });

  it("links to a blocking forget request in a verified owned conversation and keeps review closed", async () => {
    const fetch = installTransport((url) => result({
      enabled: true,
      requests: [], targets: [],
      heldWrites: url === pending("A") ? [{ messageId: first.messageId, version: "blocked" }] : [],
      blockingForget: url === pending("A") ? { conversationId: "B", messageId: "blocking-id" } : null
    }));
    await act(async () => openPage());
    const link = screen.getByRole("link", { name: "Go to the conversation with the pending forget request" });
    expect(link.getAttribute("href")).toBe("/chat/B");
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Select a passage from your original question" }).disabled).toBe(true);
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Decline to remember from this question" }).disabled).toBe(false);
    await act(async () => fireEvent.click(link));
    expect(fetch.mock.calls.some(([url]) => url === pending("B"))).toBe(true);
    expect(fetch.mock.calls.some(([url]) => url.includes("reveal"))).toBe(false);
  });

  it.each(["REMEMBER", "REPLACE"] as const)("reopens expired %s only on click and requires a new reveal and confirmation", async (writeAction) => {
    let expired = true;
    const fetch = installTransport((url, init) => {
      if (url.endsWith("/resolve")) {
        const parsed = JSON.parse(String(init?.body));
        if (parsed.action !== "REOPEN_WRITE") throw new Error("Unexpected write");
        expired = false;
        return result({ status: "WRITE_REOPENED" });
      }
      if (url.includes("revealSource") || url.includes("revealUpdate")) return result({
        requests: [], targets: writeAction === "REPLACE" ? [item] : [],
        source: { messageId: first.messageId, version: "source-current", content: "New synthetic selection" }
      });
      return result({
        enabled: true, requests: [], targets: [],
        expiredWrites: expired ? [{ messageId: first.messageId, version: "expiry-token", action: writeAction }] : [],
        heldWrites: !expired && writeAction === "REMEMBER" ? [{ messageId: first.messageId, version: "current" }] : [],
        heldUpdates: !expired && writeAction === "REPLACE" ? [{ messageId: first.messageId, version: "current" }] : []
      });
    });
    await act(async () => openPage());
    expect(screen.queryByRole("textbox", { name: "Your original question" })).toBeNull();
    expect(fetch.mock.calls.filter(([url]) => url.endsWith("/resolve"))).toHaveLength(0);
    await click("Reopen and select again");
    expect(fetch.mock.calls.find(([url]) => url.endsWith("/resolve"))?.[1]?.body).toBe(JSON.stringify({
      conversationId: "A", messageId: first.messageId, action: "REOPEN_WRITE", targets: [], selection: { version: "expiry-token" }
    }));
    expect(screen.getByText(/Request reopened/)).toBeTruthy();
    expect(fetch.mock.calls.some(([url]) => url.includes("reveal"))).toBe(false);
    await click(writeAction === "REPLACE" ? "Review old memories and select a replacement" : "Select a passage from your original question");
    expect(screen.getByRole("textbox", { name: "Your original question" })).toBeTruthy();
    expect(screen.getByRole<HTMLButtonElement>("button", {
      name: writeAction === "REPLACE" ? "Replace the entire old memory" : "Remember the selected passage"
    }).disabled).toBe(true);
    expect(fetch.mock.calls.filter(([url]) => url.endsWith("/resolve"))).toHaveLength(1);
  });

  it("handles a racing FORGET_PENDING response and aborts the write path without later resuming it", async () => {
    let blockingForget: { conversationId: string; messageId: string } | null = null;
    const fetch = installTransport((url) => {
      if (url.endsWith("/resolve")) {
        blockingForget = { conversationId: "B", messageId: "blocking-id" };
        return result({ status: "FORGET_PENDING" });
      }
      if (url.includes("revealSource")) return result({
        requests: [], targets: [], source: { messageId: first.messageId, version: "current", content: "Synthetic text" }
      });
      return result({
        enabled: true, requests: [], targets: [],
        heldWrites: [{ messageId: first.messageId, version: "current" }], blockingForget
      });
    });
    await act(async () => openPage());
    await click("Select a passage from your original question");
    const source = screen.getByRole<HTMLTextAreaElement>("textbox", { name: "Your original question" });
    act(() => source.focus());
    source.setSelectionRange(0, 9);
    fireEvent.keyUp(source, { key: "ArrowRight" });
    await click("Remember the selected passage");
    expect(screen.getByText(/This memory change has not been completed/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Go to the conversation with the pending forget request" })).toBeTruthy();
    expect(screen.queryByRole("textbox", { name: "Your original question" })).toBeNull();
    expect(fetch.mock.calls.filter(([url]) => url.endsWith("/resolve"))).toHaveLength(1);
  });

  it("uses the expired token to decline without reopening or exposing original content", async () => {
    let expired = true;
    const fetch = installTransport((url) => {
      if (url.endsWith("/resolve")) {
        expired = false;
        return result({ status: "DECLINED" });
      }
      return result({
        enabled: true, requests: [], targets: [],
        expiredWrites: expired ? [{ messageId: first.messageId, version: "expiry-token", action: "REPLACE" }] : []
      });
    });
    await act(async () => openPage());
    await click("Decline this expired request");
    expect(fetch.mock.calls.find(([url]) => url.endsWith("/resolve"))?.[1]?.body).toBe(JSON.stringify({
      conversationId: "A", messageId: first.messageId, action: "DECLINE", targets: [], selection: { version: "expiry-token" }
    }));
    expect(fetch.mock.calls.some(([url]) => url.includes("reveal"))).toBe(false);
    expect(screen.getByText(/You declined the expired memory request/)).toBeTruthy();
  });
});
