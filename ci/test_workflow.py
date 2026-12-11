"""The reusable workflow fetches ci/check.py by its blob hash: keep it current."""
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/check.yml"


class Workflow(unittest.TestCase):
    def test_it_pins_this_check_py(self):
        blob = subprocess.run(["git", "hash-object", str(ROOT / "ci/check.py")], capture_output=True,
                              text=True, check=True).stdout.strip()
        self.assertIn(f"CHECK_BLOB: {blob}\n", WORKFLOW.read_text(),
                      "ci/check.py changed: update CHECK_BLOB to `git hash-object ci/check.py`")

    def test_every_action_is_pinned_to_a_commit(self):
        for line in WORKFLOW.read_text().splitlines():
            if "uses:" in line and not line.lstrip().startswith("#"):
                self.assertRegex(line, r"uses: [\w.-]+/[\w.-]+@[0-9a-f]{40} # ")

    def test_it_only_reads_the_repository(self):
        text = WORKFLOW.read_text()
        self.assertIn("permissions:\n  contents: read\n", text)
        self.assertNotRegex(text, r"\w+: write")
        self.assertIn("persist-credentials: false", text)


if __name__ == "__main__":
    unittest.main()
