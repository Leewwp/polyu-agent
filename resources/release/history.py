"""Recover only completed production builds and their four immutable image digests."""
import argparse
import hashlib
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


OCI_INDEX = {"application/vnd.oci.image.index.v1+json", "application/vnd.docker.distribution.manifest.list.v2+json"}
MANIFEST = {"application/vnd.oci.image.manifest.v1+json", "application/vnd.docker.distribution.manifest.v2+json"}
CONFIG = {"application/vnd.oci.image.config.v1+json", "application/vnd.docker.container.image.v1+json"}
SHA256 = r"sha256:[a-f0-9]{64}"


def image_identity(log, image, sha):
    ref = digest_for(log, image, sha)
    platform = set(re.findall(r"exporting manifest (" + SHA256 + r") done\s*$", log, re.M))
    configs = set(re.findall(r"exporting config (" + SHA256 + r") done\s*$", log, re.M))
    descriptors = re.findall(r'"containerimage\.descriptor":\s*\{([\s\S]*?)^.*?\}', log, re.M)
    reported = set(re.findall(r'"digest":\s*"(' + SHA256 + r')"', "\n".join(descriptors)))
    if len(platform) != 1 or len(configs) != 1 or reported != {ref.split("@", 1)[1]}:
        raise ValueError("missing or conflicting platform identity for " + image)
    return {"ref": ref, "manifest": platform.pop(), "config": configs.pop()}


def registry_manifest(ref):
    result = subprocess.run(["docker", "buildx", "imagetools", "inspect", ref, "--raw"],
                            capture_output=True, check=True, timeout=60)
    return result.stdout


def decoded_manifest(ref, fetch):
    raw = fetch(ref)
    checksum = hashlib.sha256(raw)
    expected = ref.split("@", 1)[1]
    if "sha256:"+checksum.hexdigest() != expected:
        raise ValueError("immutable registry response mismatch")
    record = json.loads(raw)
    if record.get("schemaVersion") != 2:
        raise ValueError("unsupported registry manifest schema")
    return record


def verify_registry(identity, fetch=registry_manifest):
    ref = identity["ref"]
    repo, index_digest = ref.split("@", 1)
    root = decoded_manifest(ref, fetch)
    if root.get("mediaType") in OCI_INDEX:
        matches = [entry for entry in root["manifests"] if entry.get("platform", {}).get("os") == "linux"
                   and entry.get("platform", {}).get("architecture") == "amd64"]
        if len(matches) != 1 or matches[0].get("digest") != identity["manifest"] or matches[0].get("mediaType") not in MANIFEST:
            raise ValueError("registry platform descriptor differs from historical evidence")
        manifest = decoded_manifest(repo+"@"+identity["manifest"], fetch)
    elif index_digest == identity["manifest"]:
        manifest = root
    else:
        raise ValueError("registry returned the wrong image object")
    config = manifest.get("config") or {}
    if manifest.get("mediaType") not in MANIFEST or config.get("mediaType") not in CONFIG or config.get("digest") != identity["config"]:
        raise ValueError("registry config digest differs from historical evidence")
    return identity


def historical(repo, run, attempt, sha, with_identity=False, registry=False):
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
        image = "ghcr.io/" + repo.lower() + "-" + name
        if with_identity:
            identity = image_identity(log, image, sha)
            images["polyu-" + svc] = verify_registry(identity) if registry else identity
        else:
            images["polyu-" + svc] = digest_for(log, image, sha)
    return images


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("repo")
    parser.add_argument("--rollout", action="store_true")
    parser.add_argument("--run", type=int)
    parser.add_argument("--attempt", type=int)
    parser.add_argument("--sha")
    parser.add_argument("--image-identity", action="store_true")
    parser.add_argument("--verify-registry", action="store_true")
    args = parser.parse_args()
    if args.run:
        print(json.dumps(historical(args.repo, args.run, args.attempt, args.sha,
                                    args.image_identity, args.verify_registry), separators=(",", ":")))
    elif args.rollout:
        print(json.dumps(latest_rollout(args.repo)))
    else:
        print(latest(args.repo))
