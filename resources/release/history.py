"""Recover only completed production builds and their four immutable image digests."""
import argparse
import json
import re
import subprocess


def api(path):
    return subprocess.run(["gh", "api", path], capture_output=True, check=True).stdout.decode()


def jobs(repo, run, attempt):
    response = json.loads(api(f"repos/{repo}/actions/runs/{run}/attempts/{attempt}/jobs?per_page=100"))
    if len(response["jobs"]) != response["total_count"]:
        raise ValueError("incomplete job history")
    return response["jobs"]


def deployed(entries):
    return any(j["name"] in ("deploy", "legacy-deploy") and j["conclusion"] == "success"
               and any(s["name"] == "Pull images and rolling restart" and s["conclusion"] == "success"
                       for s in j["steps"]) for j in entries)


def latest_rollout(repo):
    endpoint = f"repos/{repo}/actions/workflows/deploy.yml/runs?branch=main&status=success&per_page=100"
    for run in json.loads(api(endpoint))["workflow_runs"]:
        if run["event"] not in ("push", "workflow_dispatch") or run["path"] != ".github/workflows/deploy.yml":
            continue
        if deployed(jobs(repo, run["id"], run["run_attempt"])):
            sha = run["head_sha"]
            if not re.fullmatch("[a-f0-9]{40}", sha):
                raise ValueError("invalid SHA")
            return {"source": sha, "run": run["id"], "attempt": run["run_attempt"]}
    raise ValueError("no successful production rollout in recent deployment history")


def latest(repo):
    return latest_rollout(repo)["source"]


def digest_for(log, image, sha):
    pattern = re.escape(image) + r":(?:" + sha + "|" + sha[:12] + r")@(sha256:[a-f0-9]{64})"
    pushed = set(re.findall(r"pushing manifest for " + pattern + r"[^\n]*? done\s*$", log, re.M))
    recorded = set(re.findall(r'"containerimage.digest":\s*"(sha256:[a-f0-9]{64})"', log))
    if len(pushed) != 1 or pushed != recorded:
        raise ValueError("missing or conflicting digest for " + image)
    return image + "@" + pushed.pop()


def historical(repo, run, attempt, sha):
    entries = jobs(repo, run, attempt)
    if not deployed(entries) or not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("unverified legacy deployment")
    images = {}
    for svc, name in (("app", "backend"), ("nginx", "frontend"), ("es", "es-ik"), ("mcp", "mcp")):
        ids = [j["id"] for j in entries if j["name"].startswith("build (" + name + ",")
               and j["conclusion"] == "success" and j["head_sha"] == sha]
        if len(ids) != 1:
            raise ValueError("missing successful image job " + name)
        log = api(f"repos/{repo}/actions/jobs/{ids[0]}/logs")
        images["polyu-" + svc] = digest_for(log, "ghcr.io/" + repo.lower() + "-" + name, sha)
    return images


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("repo")
    parser.add_argument("--rollout", action="store_true")
    parser.add_argument("--run", type=int)
    parser.add_argument("--attempt", type=int)
    parser.add_argument("--sha")
    args = parser.parse_args()
    if args.run:
        print(json.dumps(historical(args.repo, args.run, args.attempt, args.sha), separators=(",", ":")))
    elif args.rollout:
        print(json.dumps(latest_rollout(args.repo)))
    else:
        print(latest(args.repo))
