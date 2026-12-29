import unittest
from unittest.mock import patch

import history


class HistoryTests(unittest.TestCase):
    def test_manifest_matches_build_result(self):
        image = "ghcr.io/example/polyu-agent-frontend"
        sha, digest = "a" * 40, "sha256:" + "c" * 64
        pushed = f"#33 pushing manifest for {image}:{sha[:12]}@{digest} 1.7s done\n"
        recorded = f'"containerimage.digest": "{digest}",'
        self.assertEqual(history.digest_for(pushed + recorded, image, sha), image + "@" + digest)
        for log in (pushed, recorded, pushed.replace(sha[:12], "latest") + recorded,
                    pushed + recorded.replace("c" * 64, "b" * 64)):
            with self.assertRaises(ValueError):
                history.digest_for(log, image, sha)

    def test_build_metadata_binds_index_manifest_config_without_trusting_attestation(self):
        image = "ghcr.io/example/polyu-agent-es-ik"
        sha = "a" * 40
        index, manifest, config, signature = ["sha256:" + ch * 64 for ch in "bcde"]
        log = "\n".join([
            f"#9 exporting manifest {manifest} done",
            f"#9 exporting config {config} done",
            f"#9 exporting attestation manifest {signature} done",
            f"#9 pushing manifest for {image}:{sha[:12]}@{index} done",
            f'"containerimage.descriptor": {{\n  "digest": "{index}"\n}},',
            f'"containerimage.digest": "{index}",',
        ])
        self.assertEqual({"ref": image+"@"+index,"manifest":manifest,"config":config},
                         history.image_identity(log, image, sha))
        for bad in (log.replace(f'"digest": "{index}"', f'"digest": "{signature}"'),
                    log + f"\n#15 exporting manifest {signature} done"):
            with self.assertRaises(ValueError):
                history.image_identity(bad, image, sha)

    def test_registry_requires_exact_amd64_manifest_and_config(self):
        config = "sha256:" + "a" * 64
        repo = "ghcr.io/example/polyu-agent-es-ik"
        objects = {}

        def obj(value):
            payload = history.json.dumps({"schemaVersion":2, **value}).encode()
            digest = "sha256:" + history.hashlib.sha256(payload).hexdigest()
            objects[repo+"@"+digest] = payload
            return digest

        manifest = obj({"mediaType":"application/vnd.oci.image.manifest.v1+json",
                        "config":{"mediaType":"application/vnd.oci.image.config.v1+json", "digest":config}})
        platform = {"mediaType":"application/vnd.oci.image.manifest.v1+json", "digest":manifest,
                    "platform":{"os":"linux","architecture":"amd64"}}
        attestation = {**platform,"digest":"sha256:"+"f"*64,"platform":{"os":"unknown","architecture":"unknown"}}
        index = obj({"mediaType":"application/vnd.oci.image.index.v1+json", "manifests":[platform,attestation]})
        evidence = {"ref":repo+"@"+index,"manifest":manifest,"config":config}
        self.assertEqual(evidence, history.verify_registry(evidence, fetch=objects.__getitem__))
        for changed in ({"manifest":attestation["digest"]},{"config":"sha256:"+"9"*64}):
            with self.assertRaises(ValueError):
                history.verify_registry({**evidence,**changed}, fetch=objects.__getitem__)
        objects[evidence["ref"]] += b" "
        with self.assertRaisesRegex(ValueError,"response mismatch"):
            history.verify_registry(evidence, fetch=objects.__getitem__)

    def test_skips_successful_checks_without_rollout(self):
        runs = [{"event": "push", "path": ".github/workflows/deploy.yml", "head_sha": str(i) * 40,
                 "run_attempt": 1, "id": i} for i in [2, 1]]
        result = [{"name": "deploy", "conclusion": "success",
                   "steps": [{"name": "Pull images and rolling restart", "conclusion": "success"}]}]
        with patch.object(history, "api", return_value=history.json.dumps({"workflow_runs": runs})), \
                patch.object(history, "jobs", side_effect=[[], result]):
            self.assertEqual(history.latest("example/project"), "1" * 40)
