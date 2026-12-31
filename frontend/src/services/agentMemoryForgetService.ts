import { z } from "zod";

const base = (import.meta.env.VITE_API_BASE_URL || "").replace(/\/$/, "");
const path = `${base}/agent/v1/memory/forget`;

const selection = z.object({ id: z.string(), version: z.string() });
const heldWrite = z.object({ messageId: z.string(), version: z.string() });
const heldSource = heldWrite.extend({ content: z.string() });
const pending = z.object({
  enabled: z.boolean().optional(),
  requests: z.array(z.object({ messageId: z.string() })),
  targets: z.array(selection.extend({ content: z.string() })),
  heldWrites: z.array(heldWrite).default([]),
  heldUpdates: z.array(heldWrite).default([]),
  heldConflicts: z.array(heldWrite).default([]),
  expiredWrites: z.array(heldWrite.extend({ action: z.enum(["REMEMBER", "REPLACE"]) })).default([]),
  blockingForget: z.object({ conversationId: z.string(), messageId: z.string() }).nullish(),
  source: heldSource.nullish()
});
const history = z.array(z.object({ id: z.string(), role: z.enum(["user", "assistant"]) }));
const resolution = z.object({
  status: z.enum(["FORGOTTEN", "DECLINED", "STALE", "NOT_PENDING", "BUSY", "REMEMBERED", "INVALID_SELECTION", "CAPACITY_EXCEEDED", "REPLACED", "CONFLICT", "FORGET_REQUESTED", "FORGET_PENDING", "WRITE_REOPENED"])
});

export type PendingForget = z.infer<typeof pending>;
export type ForgetSelection = z.infer<typeof selection>;
export type HeldSource = z.infer<typeof heldSource>;
export type MemoryTarget = PendingForget["targets"][number];
type Reveal = { kind: "forget" } | { kind: "remember" | "replace"; messageId: string };
export type SourceRange = { start: number; end: number };
export type ForgetStatus = z.infer<typeof resolution>["status"];

async function request<T>(url: string, schema: z.ZodType<T>, init: RequestInit, signal: AbortSignal) {
  const response = await fetch(url, {
    ...init,
    credentials: "include",
    cache: "no-store",
    signal: AbortSignal.any([signal, AbortSignal.timeout(15000)])
  });
  if (!response.ok) throw new Error("Memory request failed");
  const result = z.object({ code: z.literal("0"), data: schema }).safeParse(await response.json());
  if (!result.success) throw new Error("Memory request failed");
  return result.data.data;
}

export function listPendingForget(conversationId: string, reveal: Reveal | undefined, signal: AbortSignal) {
  const query = new URLSearchParams({ conversationId });
  if (reveal?.kind === "forget") query.set("reveal", "true");
  if (reveal?.kind === "remember") query.set("revealSource", reveal.messageId);
  if (reveal?.kind === "replace") query.set("revealUpdate", reveal.messageId);
  return request(`${path}/pending?${query}`, pending, { method: "GET" }, signal);
}

export function listForgetMessagePositions(conversationId: string, signal: AbortSignal) {
  return request(
    `${base}/agent/v1/conversations/${encodeURIComponent(conversationId)}/messages`,
    history,
    { method: "GET" },
    signal
  );
}

export function resolveForget(
  conversationId: string,
  messageId: string,
  decision: { action: "FORGET" | "DECLINE"; targets: ForgetSelection[] }
    | { action: "REMEMBER"; targets: []; selection: { version: string } & SourceRange }
    | { action: "REPLACE"; targets: [ForgetSelection]; selection: { version: string } & SourceRange }
    | { action: "REQUEST_FORGET"; targets: [] }
    | { action: "DECLINE" | "REOPEN_WRITE"; targets: []; selection: { version: string } },
  signal: AbortSignal
) {
  return request(`${path}/resolve`, resolution, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ conversationId, messageId, ...decision })
  }, signal);
}
