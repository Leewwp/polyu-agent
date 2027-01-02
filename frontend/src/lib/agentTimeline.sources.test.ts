import { describe, expect, it } from "vitest";

import { applyConfirmStatus, applyToolFrame, buildTimelineRows, replayBlock, settleToolBlocks } from "./agentTimeline";
import type { AgentBlock, AgentBlockUI, AgentToolProgress } from "@/types/agent";

const sources = [
  { docId: "doc-42", docName: "图书馆服务指南", excerpt: "游泳池开放时间为早七至晚十…" }
];

describe("agentTimeline sources 透传", () => {
  it("applyToolFrame 随终态帧带上 sources 且后续帧不清掉", () => {
    const allocId = (() => {
      let next = 0;
      return () => ++next;
    })();
    const ctx = { allocId, fallbackAt: "12:00:00" };
    const running: AgentToolProgress = {
      kind: "tool",
      toolCallId: "call-1",
      name: "search_knowledge",
      displayName: "知识库检索",
      status: "running"
    };
    const done: AgentToolProgress = {
      kind: "tool",
      toolCallId: "call-1",
      name: "search_knowledge",
      displayName: "知识库检索",
      status: "done",
      result: "开放时间是早七至晚十",
      sources
    };

    const blocks = applyToolFrame(applyToolFrame([], running, ctx), done, ctx);

    expect(blocks).toHaveLength(1);
    expect(blocks[0].sources).toEqual(sources);
  });

  it("replayBlock 落库回放透传 sources 老数据无字段时不渲染来源", () => {
    const withSources: AgentBlock = {
      kind: "tool",
      at: "2026-09-15T12:00:00",
      name: "search_knowledge",
      status: "done",
      toolCallId: "call-1",
      sources
    };
    const legacy: AgentBlock = {
      kind: "tool",
      at: "2026-09-01T12:00:00",
      name: "search_knowledge",
      status: "done"
    };

    expect(replayBlock(withSources, 1).sources).toEqual(sources);
    expect(replayBlock(legacy, 2).sources).toBeUndefined();
  });
});

describe("工具调用身份", () => {
  const first: AgentToolProgress = {
    kind: "tool",
    toolCallId: "shared",
    name: "search_knowledge",
    displayName: "知识库检索",
    status: "done",
    result: "kb-a",
    durationMs: 7,
    batchId: "batch-1",
    sources
  };

  const rows = (blocks: AgentBlockUI[]) =>
    buildTimelineRows({
      id: "turn",
      index: 0,
      assistants: [{ id: "answer", role: "assistant", content: "", blocks }]
    }).map(({ block }) => [
      block?.name, block?.status, block?.result, block?.sources, block?.durationMs, block?.batchId
    ]);

  it.each(["search_exam_papers", "search_knowledge"])("重复 ID 的 %s 不继承旧结果", (name) => {
    const pending: AgentToolProgress = {
      kind: "tool",
      toolCallId: "shared",
      name,
      displayName: name,
      status: "pending"
    };
    let id = 0;
    const ctx = { allocId: () => ++id, fallbackAt: "12:00:00" };
    const frames: AgentToolProgress[] = [
      { ...pending, name: first.name, displayName: first.displayName },
      { ...pending, name: first.name, displayName: first.displayName, status: "running", batchId: "batch-1" },
      first,
      pending,
      { ...pending, status: "interrupted", ok: false }
    ];
    const live = frames.reduce<AgentBlockUI[]>((blocks, frame) => applyToolFrame(blocks, frame, ctx), []);
    const history = [
      replayBlock({ ...first, at: "12:00:00" }, 1),
      replayBlock({ ...pending, at: "12:00:01", status: "interrupted" }, 2)
    ];
    const expected = [
      [first.name, "done", "kb-a", sources, 7, "batch-1"],
      [name, "interrupted", undefined, undefined, undefined, undefined]
    ];
    expect(rows(live)).toEqual(expected);
    const withoutEnd = applyToolFrame(applyToolFrame([], first, ctx), pending, ctx);
    expect(rows(settleToolBlocks(withoutEnd, "interrupted")!)).toEqual(expected);
    expect(rows(history)).toEqual(expected);
  });

  it("同 ID 异名的工具不认领确认卡，也不随卡被拒绝", () => {
    const waiting = replayBlock({ ...first, status: "awaiting", at: "12:00:00" }, 1);
    const card = replayBlock({
      kind: "confirm",
      status: "pending",
      at: "12:00:01",
      calls: [{ toolCallId: "shared", name: "search_exam_papers" }]
    }, 2);
    const blocks = applyConfirmStatus([waiting, card], 2, "denied");
    expect(blocks[0].status).toBe("awaiting");
    const timeline = buildTimelineRows({
      id: "turn",
      index: 0,
      assistants: [{ id: "answer", role: "assistant", content: "", blocks }]
    });
    expect(timeline.map((row) => row.channel)).toEqual(["tool", "confirm"]);
    expect(timeline[1].outcomes).toEqual([undefined]);
  });

  it("同名同 ID 跨消息重用时，先前已批准卡保留自己的执行结局", () => {
    const tool = (id: number, status: "awaiting" | "done") =>
      replayBlock({ kind: "tool", toolCallId: "shared", name: "leave_submit", status, at: "12:00:00" }, id);
    const card = (id: number, status: "approved" | "pending") =>
      replayBlock({
        kind: "confirm",
        calls: [{ toolCallId: "shared", name: "leave_submit" }],
        status,
        at: "12:00:01"
      }, id);
    const timeline = buildTimelineRows({
      id: "turn",
      index: 0,
      assistants: [
        { id: "1", role: "assistant", content: "", blocks: [tool(1, "awaiting"), card(2, "approved")] },
        { id: "2", role: "assistant", content: "", blocks: [
          tool(3, "done"), tool(4, "awaiting"), card(5, "pending")
        ] }
      ]
    });
    expect(timeline.filter((row) => row.channel === "confirm").map((row) => row.outcomes?.[0]?.id))
      .toEqual([3, 4]);
  });

  it("旧工具缺名时不按 ID 猜测拒绝结果", () => {
    const unnamed = replayBlock({ kind: "tool", toolCallId: "shared", status: "awaiting", at: "12:00:00" }, 1);
    const card = replayBlock({
      kind: "confirm",
      status: "pending",
      at: "12:00:01",
      calls: [{ toolCallId: "shared", name: "leave_submit" }]
    }, 2);
    expect(applyConfirmStatus([unnamed, card], 2, "denied")[0].status).toBe("awaiting");
  });
});

it("同名同 ID 的两个未完成调用按声明顺序接收中断帧", () => {
  let id = 0;
  const ctx = { allocId: () => ++id, fallbackAt: "00:00:00" };
  const pending = ["11:11:11", "11:11:12"].map((at): AgentToolProgress & { at: string } => ({
    kind: "tool", name: "search_knowledge", displayName: "检索", toolCallId: "shared", status: "pending", at
  }));
  const interrupted = pending.map((block) => ({ ...block, status: "interrupted" as const, ok: false }));
  const live = [...pending, ...interrupted].reduce<AgentBlockUI[]>(
    (blocks, frame) => applyToolFrame(blocks, frame, ctx), []
  );
  const history = interrupted.map((block, i) => replayBlock(block, i + 1));
  const times = (blocks: AgentBlockUI[]) => blocks.map(({ at, status }) => [at, status]);
  expect(times(live)).toEqual(times(history));
  expect(times(live)).toEqual([["11:11:11", "interrupted"], ["11:11:12", "interrupted"]]);
});

it("隔了一条助手消息才复用调用 ID 时保留原等待记录", () => {
  const tool = (id: number, status: "awaiting" | "done") =>
    replayBlock({ kind: "tool", name: "lookup", toolCallId: "same", at: "12:00:00", status }, id);
  const rows = buildTimelineRows({
    id: "turn",
    index: 0,
    assistants: [
      { id: "a", role: "assistant", content: "", blocks: [tool(1, "awaiting")] },
      { id: "b", role: "assistant", content: "", blocks: [] },
      { id: "c", role: "assistant", content: "", blocks: [tool(2, "done")] }
    ]
  });
  expect(rows.filter((row) => row.channel === "tool").map((row) => row.block?.id)).toEqual([1, 2]);
});
