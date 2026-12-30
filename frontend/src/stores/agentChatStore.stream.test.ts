import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { createAgentStreamResponse } from "@/hooks/useAgentStream";
import { listAgentMessages } from "@/services/agentService";
import { useAgentChatStore } from "./agentChatStore";

const { toastError } = vi.hoisted(() => ({ toastError: vi.fn() }));
vi.mock("sonner", () => ({ toast: { error: toastError } }));
vi.mock("@/services/agentService", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/services/agentService")>()),
  listAgentMessages: vi.fn()
}));

const encoder = new TextEncoder();
const fetchMock = vi.fn();
const conversationId = "10001";
const messageId = "2100000000000000002";
const content = "示例答复";
const disconnectNotice = "连接已中断，本轮回答未完成";

function frame(event: string, data: unknown) {
  const payload = typeof data === "string" ? data : JSON.stringify(data);
  return `event:${event}\ndata:${payload}\n\n`;
}

const meta = frame("meta", { conversationId, taskId: "test-task" });
const message = frame("message", { type: "answer", delta: content });
const finish = frame("finish", {
  messageId,
  title: "示例会话",
  messageStatus: "NORMAL",
  durationMs: 42
});
const done = frame("done", "[DONE]");

function stream(chunks: string[], end: "EOF" | "reader error" = "EOF") {
  const pending = [...chunks];
  const body = new ReadableStream<Uint8Array>(
    {
      pull(controller) {
        const chunk = pending.shift();
        if (chunk !== undefined) {
          controller.enqueue(encoder.encode(chunk));
        } else if (end === "reader error") {
          controller.error(new TypeError("connection reset"));
        } else {
          controller.close();
        }
      }
    },
    { highWaterMark: 0 }
  );
  fetchMock.mockResolvedValue(
    new Response(body, { headers: { "content-type": "text/event-stream" } })
  );
}

describe("agentChatStore through the Agent SSE reader", () => {
  beforeEach(() => {
    useAgentChatStore.getState().reset();
    fetchMock.mockReset();
    vi.mocked(listAgentMessages).mockReset().mockResolvedValue([]);
    toastError.mockClear();
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it.each(["EOF", "reader error"] as const)(
    "keeps a persisted NORMAL finish without an error toast on %s before done",
    async (end) => {
      stream([meta, message, finish.slice(0, -1), finish.slice(-1)], end);
      await useAgentChatStore.getState().sendMessage("示例问题");

      const state = useAgentChatStore.getState();
      expect(state.messages.slice(-1)[0]).toMatchObject({
        id: messageId,
        content,
        elapsedMs: 42,
        status: "done",
        messageStatus: "NORMAL"
      });
      expect(state.isStreaming).toBe(false);
      expect(state.streamingMessageId).toBeNull();
      expect(state.frames.map(({ name }) => name)).toEqual(["meta", "message", "finish"]);
      expect(toastError).not.toHaveBeenCalled();
      expect(fetchMock).toHaveBeenCalledTimes(1);
    }
  );

  it.each([
    ["no finish", ""],
    ["interrupted finish", frame("finish", { messageId, messageStatus: "INTERRUPTED" })],
    ["missing messageStatus", frame("finish", { messageId })],
    ["missing messageId", frame("finish", { messageStatus: "NORMAL" })],
    ["null messageId", frame("finish", { messageId: null, messageStatus: "NORMAL" })],
    ["blank messageId", frame("finish", { messageId: "  ", messageStatus: "NORMAL" })],
    ["numeric messageId", frame("finish", { messageId: 10002, messageStatus: "NORMAL" })],
    [
      "object messageId",
      frame("finish", { messageId: { value: messageId }, messageStatus: "NORMAL" })
    ],
    ["object messageStatus", frame("finish", { messageId, messageStatus: { value: "NORMAL" } })],
    ["malformed finish", frame("finish", '{"messageId":')],
    ["unfinished finish frame", finish.slice(0, -1)],
    [
      "awaiting confirmation",
      frame("confirm", {
        messageId,
        calls: [{ toolCallId: "test-tool-call", name: "example_tool" }]
      })
    ]
  ])("still reports a missing done with %s", async (_name, terminal) => {
    stream([meta, message, terminal]);
    await useAgentChatStore.getState().sendMessage("示例问题");

    expect(useAgentChatStore.getState().isStreaming).toBe(false);
    expect(toastError).toHaveBeenCalledExactlyOnceWith(disconnectNotice);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it.each([
    "assistant-1710000000000",
    "not-a-snowflake",
    "0",
    "01",
    "-1",
    "+1",
    "1.5",
    "1e18",
    " 1",
    "1\n",
    "１",
    "9223372036854775808",
    "10000000000000000000"
  ])("reports a missing done when finish carries a non-persistable ID (%j)", async (id) => {
    stream([meta, message, frame("finish", { messageId: id, messageStatus: "NORMAL" })]);
    await useAgentChatStore.getState().sendMessage("示例问题");

    expect(toastError).toHaveBeenCalledExactlyOnceWith(disconnectNotice);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("reports reader rejection after a finish with a client-generated ID", async () => {
    const unpersisted = frame("finish", {
      messageId: "assistant-1710000000000",
      messageStatus: "NORMAL"
    });
    stream([meta, message, unpersisted], "reader error");
    await useAgentChatStore.getState().sendMessage("示例问题");

    expect(toastError).toHaveBeenCalledExactlyOnceWith("connection reset");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("accepts the largest Java long as a decimal string without rounding it", async () => {
    const largestId = "9223372036854775807";
    stream([meta, message, frame("finish", { messageId: largestId, messageStatus: "NORMAL" })]);
    await useAgentChatStore.getState().sendMessage("示例问题");

    expect(useAgentChatStore.getState().messages.slice(-1)[0]?.id).toBe(largestId);
    expect(toastError).not.toHaveBeenCalled();
  });

  it("keeps wire done handling even when finish carries a nonstandard ID", async () => {
    const id = "not-a-snowflake";
    stream([meta, message, frame("finish", { messageId: id, messageStatus: "NORMAL" }), done]);
    await useAgentChatStore.getState().sendMessage("示例问题");

    const state = useAgentChatStore.getState();
    expect(state.messages.slice(-1)[0]?.id).toBe(id);
    expect(state.isStreaming).toBe(false);
    expect(state.frames.map(({ name }) => name)).toEqual(["meta", "message", "finish", "done"]);
    expect(toastError).not.toHaveBeenCalled();
  });

  it("still reports reader rejection before a persisted finish", async () => {
    stream([meta, message], "reader error");
    await useAgentChatStore.getState().sendMessage("示例问题");

    expect(useAgentChatStore.getState().messages.slice(-1)[0]?.status).toBe("error");
    expect(useAgentChatStore.getState().isStreaming).toBe(false);
    expect(toastError).toHaveBeenCalledExactlyOnceWith("connection reset");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["before meta", []],
    ["after finish", [meta, message, finish]]
  ])("reports an explicit error event %s", async (_order, prefix) => {
    stream([...prefix, frame("error", { error: "请求被拒绝" })]);
    await useAgentChatStore.getState().sendMessage("示例问题");

    expect(useAgentChatStore.getState().isStreaming).toBe(false);
    expect(toastError).toHaveBeenCalledExactlyOnceWith("请求被拒绝");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("reports truncation when an incompatible message arrives after finish", async () => {
    stream([meta, message, finish, message]);
    await useAgentChatStore.getState().sendMessage("示例问题");

    expect(useAgentChatStore.getState().isStreaming).toBe(false);
    expect(toastError).toHaveBeenCalledExactlyOnceWith(disconnectNotice);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("keeps the server cancellation state even if done is missing", async () => {
    stream([meta, message, frame("cancel", { messageId, messageStatus: "INTERRUPTED" })]);
    await useAgentChatStore.getState().sendMessage("示例问题");

    expect(useAgentChatStore.getState().messages.slice(-1)[0]).toMatchObject({
      id: messageId,
      status: "cancelled",
      messageStatus: "INTERRUPTED"
    });
    expect(useAgentChatStore.getState().isStreaming).toBe(false);
    expect(toastError).not.toHaveBeenCalled();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("settles a confirmation whose persisted continuation loses done", async () => {
    const confirm = frame("confirm", {
      messageId,
      calls: [{ toolCallId: "test-tool-call", name: "example_tool" }]
    });
    stream([meta, confirm, done]);
    await useAgentChatStore.getState().sendMessage("示例问题");
    const pending = useAgentChatStore
      .getState()
      .messages.slice(-1)[0]
      .blocks?.find((block) => block.kind === "confirm");
    if (!pending) throw new Error("missing confirmation block");

    const continuedId = "2100000000000000003";
    stream(
      [
        frame("meta", { conversationId, taskId: "test-confirm-task" }),
        message,
        frame("finish", { messageId: continuedId, messageStatus: "NORMAL" })
      ],
      "reader error"
    );
    await useAgentChatStore.getState().confirmPendingTool(messageId, pending.id, true);

    const state = useAgentChatStore.getState();
    expect(state.messages.find(({ id }) => id === messageId)?.blocks).toEqual(
      expect.arrayContaining([expect.objectContaining({ kind: "confirm", status: "approved" })])
    );
    expect(state.messages.slice(-1)[0]).toMatchObject({ id: continuedId, status: "done" });
    expect(state.isStreaming).toBe(false);
    expect(toastError).not.toHaveBeenCalled();
    expect(listAgentMessages).not.toHaveBeenCalled();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock).toHaveBeenLastCalledWith(
      expect.stringMatching(/\/agent\/v1\/chat\/confirm$/),
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ conversationId, messageId, approved: true })
      })
    );
  });

  it("dispatches done when it arrives from the server", async () => {
    stream([meta, message, finish, done]);
    const onFinish = vi.fn();
    const onDone = vi.fn();
    const { start } = createAgentStreamResponse({ url: "/stream" }, { onFinish, onDone });

    await start();
    expect(onFinish).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ messageId }));
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it("does not synthesize done when the reply finish is already confirmed", async () => {
    stream([meta, message, finish]);
    const onDone = vi.fn();
    const { start } = createAgentStreamResponse({ url: "/stream" }, { onDone });

    await start();
    expect(onDone).not.toHaveBeenCalled();
  });

  it("does not swallow a callback failure after finish", async () => {
    stream([meta, message, finish, done]);
    const error = new Error("handler failure");
    const { start } = createAgentStreamResponse(
      { url: "/stream" },
      {
        onDone: () => {
          throw error;
        }
      }
    );

    await expect(start()).rejects.toBe(error);
  });
});
