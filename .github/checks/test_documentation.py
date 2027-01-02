import tempfile
import unittest
from pathlib import Path

import documentation


class DocumentationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in documentation.GUIDES:
            self.put(name, "# Guide\n")
        self.put("frontend/package.json", '{"scripts":{"test":"vitest","check:docs":"check"}}')
        self.put("deploy/polyu-prod.compose.yaml",
                 "  SHARE_ENABLED: true\n  # OLD_ENABLED was retired\n")

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_links_and_duplicate_anchors(self):
        self.put("docs/A B.md", "# **中文** & API!\n## Build\n## Build\n<a id='custom'></a>\n")
        self.put("README.md", """# Hello, World!
[local](#hello-world) [encoded](docs/A%20B.md#%E4%B8%AD%E6%96%87--api)
[second](<docs/A B.md#build-1>) [html](docs/A%20B.md#custom)
[bad](#absent)
[bad](docs/A%20B.md#build-2)
![image](./missing.png)
[web](https://example.org/missing#heading) `[snippet](missing)`
~~~md
# Hidden
[example](missing)
~~~
[hidden](#hidden)
[ref]: nowhere.md
<img src="absent.png">
""")
        self.assertEqual(documentation.review(self.root)["findings"], [
            "README.md:4 anchor", "README.md:5 anchor", "README.md:6 link",
            "README.md:12 anchor", "README.md:13 link", "README.md:14 link",
        ])

    def test_invalid_targets_and_untracked_files(self):
        self.put("other.md", "# Other\n")
        (self.root / "outside").symlink_to(self.root.parent)
        self.put("README.md", "[escape](../)\n[symlink](outside/)\n[own](other.md)\n")
        files = {p.relative_to(self.root).as_posix() for p in self.root.rglob("*") if p.is_file()}
        files.remove("other.md")
        self.assertEqual(documentation.review(self.root, files)["findings"], [
            "README.md:1 link", "README.md:2 link", "README.md:3 link",
        ])

    def test_commands_flags_and_missing_inputs(self):
        self.put("frontend/TESTING.md", "```sh\nnpm test\nnpm run check:docs\nnpm run old\n```\n")
        self.put("README.md", "SHARE_ENABLED\nOLD_ENABLED\n")
        self.put("deploy/README.md", "`SHARE_ENABLED` and `OLD_ENABLED`\n")
        (self.root / "README.zh-CN.md").unlink()
        self.assertEqual(documentation.review(self.root), {
            "findings": ["README.md:2 flag", "frontend/TESTING.md:4 npm", "deploy/README.md:1 flag"],
            "unavailable": ["README.zh-CN.md"],
        })
        self.put("frontend/package.json", "{}")
        self.assertIn("frontend/package.json", documentation.review(self.root)["unavailable"])
