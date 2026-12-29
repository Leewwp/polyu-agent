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

    def test_skips_successful_checks_without_rollout(self):
        runs = [{"event": "push", "path": ".github/workflows/deploy.yml", "head_sha": str(i) * 40,
                 "run_attempt": 1, "id": i} for i in [2, 1]]
        result = [{"name": "deploy", "conclusion": "success",
                   "steps": [{"name": "Pull images and rolling restart", "conclusion": "success"}]}]
        with patch.object(history, "api", return_value=history.json.dumps({"workflow_runs": runs})), \
                patch.object(history, "jobs", side_effect=[[], result]):
            self.assertEqual(history.latest("example/project"), "1" * 40)
