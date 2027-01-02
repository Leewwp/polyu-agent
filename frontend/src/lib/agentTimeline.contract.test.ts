import { expect, it } from "vitest";

import fixtures from "../../../agent/src/test/resources/tool-attribution.json";
import type { AgentBlock, AgentBlockUI, AgentToolProgress } from "@/types/agent";
import { applyToolFrame, buildTimelineRows, replayBlock, settleToolBlocks } from "./agentTimeline";

function visible(blocks: AgentBlockUI[]) {
  const assistants = [{ id: "m", role: "assistant" as const, content: "", blocks }];
  return buildTimelineRows({ id: "turn", index: 0, assistants }).map(({ block }) => ({
    call: block?.toolCallId,
    name: block?.name,
    status: block?.status,
    result: block?.result,
    sources: block?.sources,
    duration: block?.durationMs
  }));
}

it.each(Object.entries(fixtures))("工具实时和历史记录一致 %s", (_, { sse, persisted }) => {
  let id = 0;
  const ctx = { allocId: () => ++id, fallbackAt: "00:00:00" };
  const blocks = (sse as AgentToolProgress[]).reduce<AgentBlockUI[]>(
    (previous, frame) => applyToolFrame(previous, frame, ctx), []
  );
  const live = visible(settleToolBlocks(blocks, "interrupted") ?? []);
  const history = visible((persisted as AgentBlock[]).map((b, i) => replayBlock(b, i + 1)));
  expect(live).toEqual(history);
  expect(live).toHaveLength(persisted.length);
  for (const row of live) {
    if (row.status === "interrupted") {
      expect(row.sources).toBeUndefined();
      expect(row.result).toBeUndefined();
    } else {
      expect(row.name).toBe("search_knowledge");
      expect(row.sources?.map(s => s.docId)).toEqual(["doc-a"]);
    }
  }
});
