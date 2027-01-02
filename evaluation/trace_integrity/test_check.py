import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

from .check import Invalid, inspect

IDS = ["reply", "single", "deadline", "empty"]
CLOCK = "2034-08-01T00:00:00"
STAMP = 2037974400000


def capture(arm, case, seed):
    task = str(seed)
    question = "When does the synthetic workshop open? ABC123"
    frames, trace, stored, feedback = [], [], [], []

    def frame(kind, data):
        frames.append({"kind": kind, "data": data, "ms": 10 * len(frames)})

    def event(kind, **data):
        trace.append(dict(event=kind, ns=200_000_000 * len(trace), **data))

    def request(actions):
        event("agent-request", actions=actions, latest=question, tool_feedback=feedback.copy())

    def tool(action, batch, result, ok=True, **extra):
        name, call, _ = action
        block = {"kind": "tool", "toolCallId": call, "name": name, "at": CLOCK, "callIndex": len(stored)}
        frame("block", dict(block, status="pending"))
        block["batchId"] = f"{task}-{batch}"
        frame("block", dict(block, status="running"))
        block.update(
            status="done" if ok else "failed",
            result=result,
            startedAt=STAMP,
            endedAt=STAMP,
            durationMs=0,
            **extra,
        )
        frame("block", dict(block, ok=ok))
        stored.append(block)
        feedback.append({"role": "tool", "tool_call_id": call, "content": result})

    frame("meta", {"taskId": task, "conversationId": str(seed + 1)})
    batch = int(case != "single")
    skill = ["load_skill", "c1", {"skill_code": "papers"}]
    knowledge = ["search_knowledge", "c2", {"query": question}]
    exam = ["search_exam_papers", "c3", {"course_code": "ABC123"}]
    if batch:
        request([skill])
        tool(skill, 0, "ready")
    request([knowledge, exam] if batch else [knowledge])
    event("auxiliary-chat", query=question)
    event("embedding", input=[question])
    if case != "empty":
        event("rerank-input", documents=["Workshop opens at noon."])
        event(
            "synthesis-request",
            context_text=["Workshop opens at noon."],
            system_messages=["当前日期（香港时间）：2034-08-01（星期二）"],
        )
        tool(knowledge, batch, "noon", sources=[{"docId": "workshop"}])
    else:
        tool(knowledge, batch, "No relevant content was found")
    if batch:
        event("mcp-request", arguments=exam[2], name=exam[0])
        if case == "deadline":
            event("mcp-deadline", elapsed_ms=200)
            tool(exam, batch, "timeout", False)
        else:
            link = "https://example.invalid/ABC123"
            event("mcp-reply", entry=link)
            tool(exam, batch, link)
    request([])
    frame("message", {"type": "answer", "delta": "received"})
    answer = {"at": CLOCK, "kind": "answer", "startedAt": STAMP, "endedAt": STAMP, "durationMs": 0}
    frame("block", answer)
    stored.append(dict(answer, text="received"))
    frame("finish", {"messageId": str(seed + 3), "messageStatus": "NORMAL"})
    frame("done", "[DONE]")
    common = {"userId": "6305", "deleted": 0, "messageStatus": "NORMAL"}
    rows = [
        dict(common, id=str(seed + 2), role="user", blocks=None, content=question),
        dict(
            common,
            id=str(seed + 3),
            role="assistant",
            blocks=stored,
            content="received",
            replyToMessageId=str(seed + 2),
        ),
    ]
    sentinel = [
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
    return {
        "arm": arm,
        "project": "synthetic-" + arm,
        "q_id": case,
        "status": "observed",
        "post": 1,
        "error": None,
        "frames": frames,
        "trace": trace,
        "rows": rows,
        "history": deepcopy(rows),
        "refresh": deepcopy(rows),
        "other": [],
        "sentinel": sentinel,
    }


def save(path, d):
    path.write_text(json.dumps(d))
    path.with_suffix(".sse").write_text(
        "".join(
            "event:"
            + f["kind"]
            + "\ndata:"
            + ("[DONE]" if f["data"] == "[DONE]" else json.dumps(f["data"]))
            + "\n\n"
            for f in d["frames"]
        )
    )


@pytest.fixture
def root(tmp_path):
    for arm_index, arm in enumerate(("before", "after")):
        (tmp_path / arm).mkdir()
        rows = []
        for i, case in enumerate(IDS):
            d = capture(arm, case, 1000 + 100 * arm_index + i * 10)
            path = tmp_path / arm / (case + ".json")
            save(path, d)
            turn = {"trace": str(path.relative_to(tmp_path)), "cost": {"terminal_ms": d["frames"][-2]["ms"]}}
            rows.append({"q_id": case, "status": "observed", "turns": [turn]})
        meta = {
            "arm": arm,
            "scope": "application",
            "selection": "scripted",
            "repeat": 1,
            "clock": CLOCK + "+08:00",
            "schema_version": 2,
            "base_sha": "a" * 40,
            "tree": "b" * 40,
            "freeze_sha256": "c" * 64,
            "profile": "tools",
            "comparison": "sources",
            "replay": "paired",
        }
        (tmp_path / (arm + ".json")).write_text(json.dumps({"manifest": meta, "rows": rows}))
    return tmp_path


def test_scripted_pair(root):
    turns = inspect(root, IDS)
    assert len(turns) == 8
    assert [turns["after/" + case]["paper"] for case in IDS] == ["reply", "absent", "deadline", "reply"]
    assert not turns["before/empty"]["synthesis"]


controls = {
    "missing-last-raw": "missing observation",
    "missing-arm-manifest": "missing manifest",
    "stale-clock-running": "block clock",
    "stale-running-task": "tool batch or call",
    "foreign-finish": "finish message",
    "bad-endedAt": "terminal clock",
    "duplicate-terminal": "terminal count or order",
    "missing-mcp-reply": "MCP receipt or link",
    "edited-history-text": "history differs from SQL",
    "no-rerank-observation": "stage count rerank-input",
    "wrong-mcp-link": "MCP receipt or link",
    "missing-embedding": "stage count embedding",
    "no-deadline": "MCP deadline",
    "short-deadline": "MCP deadline",
    "duplicate-tool-end": "tool frame count",
    "cross-arm-message": "reused task, conversation or message",
    "stale-reply": "finish message",
    "terminal-late": "client deadline or order",
    "missing-agent-final": "agent question or final stage",
    "empty-raw": "missing or empty SSE",
}
cases = {
    "stale-pending": "tool batch or call",
    "stale-feedback": "feedback mismatch",
    "empty-pool-added-ranking": "extra or reordered stage",
    "bad-handoff": "single-document handoff",
    "reversed-stage-time": "trace order",
    "lost-intermediate-feedback": "intermediate feedback",
    "contradictory-ok": "terminal ok contradicts status",
    "deadline-clock-zero": "MCP deadline clock",
    "missing-sentinel": "missing or changed sentinel",
    "extra-early-feedback": "intermediate feedback",
    "changed-feedback": "intermediate feedback",
    "wrong-ok-type": "terminal ok contradicts status",
    "reported-wait-exceeds-clock": "MCP deadline clock",
    "foreign-sentinel": "missing or changed sentinel",
    "empty-sentinel": "missing or changed sentinel",
}


@pytest.mark.parametrize("case,reason", (controls | cases).items())
def test_corrupt_recording(root, case, reason):
    target = "reply"
    if case in cases or case in ("no-deadline", "short-deadline"):
        target = "deadline"
    if case == "empty-pool-added-ranking":
        target = "empty"
    path = root / "after" / (target + ".json")
    sse = path.with_suffix(".sse")
    d = json.loads(path.read_text())
    previous = json.loads((root / "after/single.json").read_text())
    frames = d["frames"]
    running = next(
        f["data"]
        for f in frames
        if f["data"].get("status") == "running" and f["data"]["name"] == "search_knowledge"
    )
    tr = d["trace"]

    def event(k):
        return next(e for e in tr if e["event"] == k)

    if case == "missing-last-raw":
        (root / "after/empty.json").unlink()
    elif case == "missing-arm-manifest":
        (root / "before.json").unlink()
    elif case == "stale-clock-running":
        running["at"] = "2034-07-31T23:59:59"
    elif case == "stale-running-task":
        running["batchId"] = previous["frames"][0]["data"]["taskId"] + "-1"
    elif case == "foreign-finish":

        def finish(fs):
            return next(f["data"] for f in fs if f["kind"] == "finish")

        finish(frames)["messageId"] = finish(previous["frames"])["messageId"]
    elif case == "bad-endedAt":
        for obj in [[f["data"] for f in frames if f["kind"] == "block"]] + [
            d[k][1]["blocks"] for k in ("rows", "history", "refresh")
        ]:
            next(b for b in obj if b.get("name") == "search_knowledge" and b.get("status") == "done")[
                "endedAt"
            ] = 0
    elif case == "duplicate-terminal":
        idx = next(i for i, f in enumerate(frames) if f["kind"] == "finish")
        frames.insert(idx + 1, frames[idx])
    elif case == "missing-mcp-reply":
        d["trace"].remove(next(x for x in d["trace"] if x["event"] == "mcp-reply"))
    elif case == "edited-history-text":
        for k in ("history", "refresh"):
            d[k][1]["content"] = "Unrelated fixture"
    elif case == "no-rerank-observation":
        d["trace"].remove(next(x for x in d["trace"] if x["event"] == "rerank-input"))
    elif case == "wrong-mcp-link":
        next(x for x in d["trace"] if x["event"] == "mcp-reply")["entry"] = "https://example.invalid/other"
    elif case == "missing-embedding":
        d["trace"] = [x for x in d["trace"] if x["event"] != "embedding"]
    elif case == "no-deadline":
        d["trace"] = [x for x in d["trace"] if x["event"] != "mcp-deadline"]
    elif case == "short-deadline":
        next(x for x in d["trace"] if x["event"] == "mcp-deadline")["elapsed_ms"] = 199
    elif case == "duplicate-tool-end":
        i = next(i for i, f in enumerate(frames) if f["data"].get("status") == "done")
        frames.insert(i + 1, frames[i])
    elif case == "cross-arm-message":
        ident = json.loads((root / "before/reply.json").read_text())["rows"][1]["id"]
        for k in ("rows", "history", "refresh"):
            d[k][1]["id"] = ident
        frames[-2]["data"]["messageId"] = ident
    elif case == "stale-reply":
        d["rows"][1]["replyToMessageId"] = previous["rows"][0]["id"]
    elif case == "terminal-late":
        frames[-2]["ms"] = 2001
        frames[-1]["ms"] = 2002
    elif case == "missing-agent-final":
        d["trace"].pop()
    elif case == "empty-raw":
        sse.write_text("")
    elif case == "stale-pending":
        next(f["data"] for f in d["frames"] if f["data"].get("status") == "pending")["batchId"] = "other-1"
    elif case == "stale-feedback":
        tr[-1]["tool_feedback"][0]["tool_call_id"] = "stale"
    elif case == "empty-pool-added-ranking":
        i = tr.index(event("embedding")) + 1
        tr.insert(i, {"event": "rerank-input", "ns": tr[i - 1]["ns"], "documents": []})
    elif case == "bad-handoff":
        event("rerank-input")["documents"] = []
    elif case == "reversed-stage-time":
        event("embedding")["ns"] = 0
    elif case == "lost-intermediate-feedback":
        tr[1]["tool_feedback"] = []
    elif case == "contradictory-ok":
        next(f["data"] for f in d["frames"] if f["data"].get("status") == "failed")["ok"] = True
    elif case == "deadline-clock-zero":
        event("mcp-deadline")["ns"] = event("mcp-request")["ns"]
    elif case == "missing-sentinel":
        d.pop("sentinel")
    elif case == "extra-early-feedback":
        tr[0]["tool_feedback"] = tr[1]["tool_feedback"]
    elif case == "changed-feedback":
        tr[1]["tool_feedback"][0]["content"] = "other"
    elif case == "wrong-ok-type":
        next(f["data"] for f in d["frames"] if f["data"].get("status") == "done")["ok"] = 1
    elif case == "reported-wait-exceeds-clock":
        event("mcp-deadline")["elapsed_ms"] = 201
    elif case == "foreign-sentinel":
        d["sentinel"][0]["userId"] = d["rows"][0]["userId"]
    elif case == "empty-sentinel":
        d["sentinel"] = []

    else:
        pytest.fail(case)
    if case != "empty-raw":
        save(path, d)
    with pytest.raises(Invalid, match=reason):
        inspect(root, IDS)


def test_raw_stream_cannot_substitute_one_for_true(root):
    stream = root / "before/reply.sse"
    stream.write_text(stream.read_text().replace('"ok": true', '"ok": 1'))
    with pytest.raises(Invalid, match="SSE mismatch"):
        inspect(root, IDS)


@pytest.mark.parametrize("empty", [True, False])
def test_consistent_but_incomplete_handoff(root, empty):
    path = root / "after/single.json"
    d = json.loads(path.read_text())
    if empty:
        for e in d["trace"]:
            for k in ("documents", "context_text"):
                if k in e:
                    e[k] = []
    else:
        for key in ("history", "refresh"):
            d[key][1]["replyToMessageId"] = "other"
    save(path, d)
    with pytest.raises(Invalid, match="single-document handoff" if empty else "history relationship"):
        inspect(root, IDS)


def test_terminal_event_needs_a_complete_separator(root):
    raw = root / "after/single.sse"
    raw.write_bytes(raw.read_bytes()[:-1])
    with pytest.raises(Invalid, match="incomplete SSE"):
        inspect(root, IDS)


def run_cli(root):
    return subprocess.run(
        [sys.executable, "-I", "-B", str(Path(__file__).with_name("check.py")), str(root), *IDS],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=10,
    )


def test_cli_reports_all_turns_in_manifest_order(root):
    completed = run_cli(root)
    assert completed.returncode == 0, completed.stderr
    assert completed.stderr == ""
    report = json.loads(completed.stdout)
    assert report == {
        "integrity": "consistent",
        "turns": {
            "before/reply": {"task": "1000", "terminal_ms": 120, "synthesis": True, "paper": "reply"},
            "before/single": {"task": "1010", "terminal_ms": 60, "synthesis": True, "paper": "absent"},
            "before/deadline": {"task": "1020", "terminal_ms": 120, "synthesis": True, "paper": "deadline"},
            "before/empty": {"task": "1030", "terminal_ms": 120, "synthesis": False, "paper": "reply"},
            "after/reply": {"task": "1100", "terminal_ms": 120, "synthesis": True, "paper": "reply"},
            "after/single": {"task": "1110", "terminal_ms": 60, "synthesis": True, "paper": "absent"},
            "after/deadline": {"task": "1120", "terminal_ms": 120, "synthesis": True, "paper": "deadline"},
            "after/empty": {"task": "1130", "terminal_ms": 120, "synthesis": False, "paper": "reply"},
        },
        "unknown": ["pool", "ranking", "answer_semantics", "sentence_binding", "stale_overwrite"],
    }
    assert list(report["turns"]) == [f"{arm}/{case}" for arm in ("before", "after") for case in IDS]


@pytest.mark.parametrize(
    ("corruption", "reason"),
    [
        ("wrong-saved-type", "saved answer block"),
        ("unfinished-answer", "terminal clock"),
        ("clock-overflow", "client deadline or order"),
        ("invalid-utf8", "invalid UTF-8"),
        ("quoted-done", "SSE done marker"),
    ],
)
def test_cli_rejects_corruption_in_last_case(root, corruption, reason):
    path = root / "after/empty.json"
    raw = path.with_suffix(".sse")
    if corruption == "invalid-utf8":
        raw.write_bytes(raw.read_bytes() + b"\xff")
    elif corruption == "quoted-done":
        raw.write_text(raw.read_text().replace("data:[DONE]", 'data:"[DONE]"'))
    else:
        d = json.loads(path.read_text())
        if corruption == "wrong-saved-type":
            for store in ("rows", "history", "refresh"):
                d[store][1]["blocks"][-1]["durationMs"] = False
        elif corruption == "unfinished-answer":
            d["frames"][-3]["data"]["status"] = "pending"
            for store in ("rows", "history", "refresh"):
                d[store][1]["blocks"][-1]["status"] = "pending"
        else:
            d["frames"][-2]["ms"] = 10**400
        save(path, d)

    completed = run_cli(root)
    assert completed.returncode == 1
    assert completed.stderr == ""
    assert json.loads(completed.stdout) == {
        "integrity": "rejected",
        "reason": "after/empty " + reason,
    }


@pytest.mark.parametrize("order,valid", [
    ([1, 4, 5, 2, 3, 6, 7, 8, 9], False),
    ([1, 2, 3, 4, 7, 5, 8, 9, 6], True),
])
def test_tool_frames_may_interleave_only_within_one_batch(root, order, valid):
    path = root / "after/reply.json"
    recording = json.loads(path.read_text())
    frames = recording["frames"]
    payloads = [frames[index]["data"] for index in order]
    for frame, payload in zip(frames[1:10], payloads):
        frame["data"] = payload
    save(path, recording)
    if valid:
        assert inspect(root, IDS)["after/reply"]["paper"] == "reply"
    else:
        with pytest.raises(Invalid, match="tool batch order"):
            inspect(root, IDS)
