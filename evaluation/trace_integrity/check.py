"""Validate the recorded protocol. Answer quality requires a separate judge."""

import argparse
import itertools
import json
import math
import re
from pathlib import Path


class Invalid(ValueError):
    pass


def require(ok, reason):
    if not ok:
        raise Invalid(reason)


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate JSON key")
    return obj


def decode(text):
    return json.loads(text, object_pairs_hook=unique, parse_constant=reject_constant)


def reject_constant(_):
    raise Invalid("non-finite number")


def same(left, right):
    return json.dumps(left, sort_keys=True, allow_nan=False) == json.dumps(
        right, sort_keys=True, allow_nan=False
    )


def finite_number(value):
    return type(value) is int or (type(value) is float and math.isfinite(value))


def check_sse(raw, frames):
    observed = []
    require(raw.endswith("\n\n"), "incomplete SSE")
    for event in raw[:-2].split("\n\n"):
        kind, _, payload = event.partition("\n")
        require(kind.startswith("event:") and payload.startswith("data:"), "SSE format")
        kind = kind[6:].strip()
        value = payload[5:].strip()
        require((kind == "done") == (value == "[DONE]"), "SSE done marker")
        observed.append((kind, value if kind == "done" else decode(value)))
    require(same(observed, [(f["kind"], f["data"]) for f in frames]), "SSE mismatch")


EPOCH = 2037974400000
AT = "2034-08-01T00:00:00"
PAPER = "search_exam_papers"
KB = "search_knowledge"


SENTINEL = [
    {
        "id": "6309",
        "userId": "6306",
        "role": "assistant",
        "content": "Independent synthetic sentinel.",
        "blocks": None,
        "messageStatus": "NORMAL",
        "durationMs": None,
        "deleted": 0,
        "replyToMessageId": None,
    }
]


def check_turn(d, seen):
    require(
        d["status"] == "observed" and type(d["post"]) is int and d["post"] == 1 and d["error"] is None,
        "incomplete request",
    )
    frames = d["frames"]
    kinds = [f["kind"] for f in frames]
    require(
        [k for k in kinds if k != "block"] == ["meta", "message", "finish", "done"]
        and kinds[-4:] == ["message", "block", "finish", "done"]
        and frames[-1]["data"] == "[DONE]",
        "terminal count or order",
    )
    ms = [f["ms"] for f in frames]
    require(
        all(finite_number(t) for t in ms)
        and ms == sorted(ms)
        and 0 <= ms[0]
        and ms[-2] <= 2000,
        "client deadline or order",
    )
    meta, finish = frames[0]["data"], frames[-2]["data"]
    user, answer = d["rows"]
    require(
        finish["messageId"] == answer["id"]
        and answer["replyToMessageId"] == user["id"]
        and finish["messageStatus"] == answer["messageStatus"] == "NORMAL",
        "finish message",
    )
    for key in (meta["taskId"], meta["conversationId"], user["id"], answer["id"]):
        require(key.isdigit() and key not in seen, "reused task, conversation or message")
        seen.add(key)
    require(
        [user["role"], answer["role"]] == ["user", "assistant"]
        and all(r["userId"] == "6305" and r["deleted"] == 0 for r in d["rows"])
        and d["other"] == [],
        "identity or visibility",
    )
    require(same(d.get("sentinel"), SENTINEL), "missing or changed sentinel")
    require(same(d["history"], d["refresh"]), "history differs from refresh")
    for store in ("history", "refresh"):
        for row, readback in zip(d["rows"], d[store], strict=True):
            require(
                all(
                    k not in readback or same(readback[k], row[k])
                    for k in ("replyToMessageId", "userId", "deleted")
                ),
                "history relationship",
            )
            require(
                all(same(row[k], readback[k]) for k in ("id", "content", "blocks", "messageStatus", "role")),
                "history differs from SQL",
            )
    text = frames[-4]["data"]
    require(
        text["type"] == "answer" and text["delta"] == answer["content"] == answer["blocks"][-1]["text"],
        "answer text",
    )
    blocks = [f["data"] for f in frames if f["kind"] == "block"]
    require(all(b["at"] == AT for b in blocks), "block clock")
    require(blocks[-1]["kind"] == "answer" and all(b["kind"] == "tool" for b in blocks[:-1]), "block kind")
    for b in blocks:
        if b["kind"] == "answer" or b.get("status") not in ("running", "pending"):
            require(
                b.get("status") not in ("running", "pending")
                and same(
                    [b["startedAt"], b["endedAt"], b["durationMs"]], [EPOCH, EPOCH, 0]
                ),
                "terminal clock",
            )
    require(all(same(answer["blocks"][-1][k], v) for k, v in blocks[-1].items()), "saved answer block")

    trace = d["trace"]

    def events(name):
        return [e for e in trace if e["event"] == name]

    agents = events("agent-request")
    require(
        agents and not agents[-1]["actions"] and all(a["latest"] == user["content"] for a in agents),
        "agent question or final stage",
    )
    actions = [(batch, *action) for batch, agent in enumerate(agents) for action in agent["actions"]]
    names = [a[1] for a in actions]
    require(
        names in ([KB], ["load_skill", KB, PAPER]) and len({a[2] for a in actions}) == len(actions),
        "tool actions",
    )
    require(
        len(blocks) == 3 * len(actions) + 1 and len(answer["blocks"]) == len(actions) + 1, "tool frame count"
    )
    require(len(agents[-1]["tool_feedback"]) == len(actions), "feedback count")
    batch_by_call = {call: batch for batch, _, call, _ in actions}
    batches = [batch_by_call.get(block["toolCallId"]) for block in blocks[:-1]]
    require(None not in batches and batches == sorted(batches), "tool batch order")
    has_docs = False
    paper = "absent"
    for i, (batch, name, call, args) in enumerate(actions):
        chain = [b for b in blocks[:-1] if b["toolCallId"] == call]
        require(
            [b["status"] for b in chain[:2]] == ["pending", "running"]
            and len(chain) == 3
            and chain[2]["status"] in ("done", "failed"),
            "tool lifecycle",
        )
        batch_id = f"{meta['taskId']}-{batch}"
        require(
            all(b["name"] == name and same(b["callIndex"], i) for b in chain)
            and all(b.get("batchId") == batch_id for b in chain[1:])
            and chain[0].get("batchId", batch_id) == batch_id,
            "tool batch or call",
        )
        end = chain[2]
        require(end.get("ok") is (end["status"] == "done"), "terminal ok contradicts status")
        saved = answer["blocks"][i]
        require(all(same(saved.get(k), v) for k, v in end.items() if k != "ok"), "saved tool")
        feedback = agents[-1]["tool_feedback"][i]
        require(
            feedback.get("role") == "tool"
            and feedback["tool_call_id"] == call
            and feedback["content"] == end["result"],
            "feedback mismatch",
        )
        require(saved.get("sources") == end.get("sources"), "saved evidence")
        require(name == KB or not end.get("sources"), "foreign tool sources")
        if name == KB:
            has_docs = bool(end.get("sources"))
            require(end["status"] == "done", "KB not done")
        if name == PAPER:
            requests = events("mcp-request")
            require(
                len(requests) == 1 and requests[0]["arguments"] == args and requests[0]["name"] == name,
                "MCP request",
            )
            success = end["status"] == "done"
            paper = "reply" if success else "deadline"
            if success:
                require(
                    [e["entry"] for e in events("mcp-reply")] == [end["result"]]
                    and args["course_code"] in end["result"],
                    "MCP receipt or link",
                )
            else:
                deadlines = events("mcp-deadline")
                require(
                    len(deadlines) == 1
                    and finite_number(deadlines[0]["elapsed_ms"])
                    and deadlines[0]["elapsed_ms"] >= 200
                    and "http" not in end["result"],
                    "MCP deadline",
                )
                req_ns = requests[0]["ns"]
                end_ns = deadlines[0]["ns"]
                elapsed = deadlines[0]["elapsed_ms"]
                require(
                    type(req_ns) is type(end_ns) is int and elapsed * 1_000_000 <= end_ns - req_ns,
                    "MCP deadline clock",
                )
    previous = 0
    for agent in agents[:-1]:
        require(
            agent["actions"] and agent.get("tool_feedback") == agents[-1]["tool_feedback"][:previous],
            "intermediate feedback",
        )
        previous += len(agent["actions"])
    stages = ["agent-request"] * (len(agents) - 1) + ["auxiliary-chat", "embedding"]
    if has_docs:
        stages += ["rerank-input", "synthesis-request"]
    if PAPER in names:
        stages += ["mcp-request", "mcp-" + paper]
    stages += ["agent-request"]
    observed = [e["event"] for e in trace]
    for stage in dict.fromkeys(stages):
        require(observed.count(stage) == stages.count(stage), "stage count " + stage)
    require(observed == stages, "extra or reordered stage")
    require(all(type(e["ns"]) is int and e["ns"] >= 0 for e in trace), "trace clock")
    require(all(a["ns"] <= b["ns"] for a, b in itertools.pairwise(trace)), "trace order")
    require(events("embedding")[0]["input"] == [events("auxiliary-chat")[0]["query"]], "embedding input")
    if has_docs:
        require(
            isinstance(events("rerank-input")[0]["documents"], list)
            and len(events("rerank-input")[0]["documents"]) == 1
            and all(isinstance(x, str) and x.strip() for x in events("rerank-input")[0]["documents"])
            and events("rerank-input")[0]["documents"] == events("synthesis-request")[0]["context_text"],
            "single-document handoff",
        )
        prompts = events("synthesis-request")[0]["system_messages"]
        require("当前日期（香港时间）：2034-08-01（星期二）" in "\n".join(prompts), "synthesis date")
    return {"task": meta["taskId"], "terminal_ms": ms[-2], "synthesis": has_docs, "paper": paper}


def read_recording(path):
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise Invalid("invalid UTF-8") from exc


def inspect(root, ids):
    require(
        ids and len(ids) == len(set(ids)) and all(re.fullmatch(r"[A-Za-z0-9_-]+", q) for q in ids),
        "invalid case list",
    )
    seen, observations = set(), {}
    common = None
    for arm in ("before", "after"):
        source = root / (arm + ".json")
        require(source.is_file(), arm + " missing manifest")
        try:
            data = decode(read_recording(source))
        except Invalid as exc:
            raise Invalid(arm + " " + str(exc)) from exc
        meta = data["manifest"]
        require(
            meta["arm"] == arm
            and meta["scope"] == "application"
            and meta["selection"] == "scripted"
            and same(meta["repeat"], 1)
            and meta["clock"] == AT + "+08:00",
            "application contract",
        )
        identity = [
            meta[k]
            for k in (
                "schema_version",
                "base_sha",
                "tree",
                "freeze_sha256",
                "profile",
                "comparison",
                "replay",
            )
        ]
        require(common is None or same(common, identity), "comparison mismatch")
        common = identity
        require([r["q_id"] for r in data["rows"]] == ids, "case denominator or order")
        project = None
        for row in data["rows"]:
            qid = row["q_id"]
            key = arm + "/" + qid
            path = root / (key + ".json")
            require(path.is_file(), key + " missing observation")
            sse = path.with_suffix(".sse")
            try:
                raw = read_recording(sse) if sse.is_file() else ""
                require(raw.strip(), "missing or empty SSE")
                d = decode(read_recording(path))
                require((d["arm"], d["q_id"], row["status"]) == (arm, qid, "observed"), "sample mismatch")
                require(d["project"] and project in (None, d["project"]), "project mismatch")
                project = d["project"]
                observations[key] = check_turn(d, seen)
                check_sse(raw, d["frames"])
                (turn,) = row["turns"]
                require(
                    turn["trace"] == key + ".json"
                    and turn["cost"]["terminal_ms"] == observations[key]["terminal_ms"],
                    "import mismatch",
                )
                if arm == "after":
                    before = decode(read_recording(root / "before" / path.name))
                    require(d["rows"][0]["content"] == before["rows"][0]["content"], "question drift")
            except Invalid as exc:
                raise Invalid(key + " " + str(exc)) from exc
    return observations


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("ids", nargs="+", help="predeclared case IDs in order")
    args = parser.parse_args()
    try:
        turns = inspect(args.root, args.ids)
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
        print(
            json.dumps(
                {
                    "integrity": "rejected",
                    "reason": str(exc) if isinstance(exc, Invalid) else type(exc).__name__,
                }
            )
        )
        return 1
    print(
        json.dumps(
            {
                "integrity": "consistent",
                "turns": turns,
                "unknown": ["pool", "ranking", "answer_semantics", "sentence_binding", "stale_overwrite"],
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
