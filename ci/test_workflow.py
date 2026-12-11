"""The reusable workflow and the callers every repository copies."""
import re
import subprocess
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/check.yml"
sys.path.insert(0, str(ROOT / "ci"))
import callers  # noqa: E402

COMMIT = "0123456789abcdef0123456789abcdef01234567"


def load(text: str) -> dict:
    data = yaml.safe_load(text)
    data["on"] = data.pop(True)  # YAML 1.1 reads the `on` key as true
    return data


class Workflow(unittest.TestCase):
    def setUp(self):
        self.text = WORKFLOW.read_text()
        self.data = load(self.text)

    def test_it_pins_this_check_py(self):
        blob = subprocess.run(["git", "hash-object", str(ROOT / "ci/check.py")], capture_output=True,
                              text=True, check=True).stdout.strip()
        self.assertEqual(self.data["env"]["CHECK_BLOB"], blob,
                         "ci/check.py changed: set CHECK_BLOB to `git hash-object ci/check.py`")

    def test_every_action_is_pinned_to_a_commit(self):
        for line in self.text.splitlines():
            if "uses:" in line and not line.lstrip().startswith("#"):
                self.assertRegex(line, r"uses: [\w.-]+/[\w.-]+@[0-9a-f]{40} # ")

    def test_the_check_job_only_reads_and_never_runs_a_fork(self):
        job = self.data["jobs"]["check"]
        self.assertEqual(job["permissions"], {"contents": "read", "actions": "read", "issues": "read"})
        self.assertIn("github.event_name != 'pull_request_target'", job["if"])
        self.assertIn("github.event.pull_request.head.repo.full_name == github.repository", job["if"])
        self.assertIn("persist-credentials: false", self.text)

    def test_only_the_report_job_writes_and_only_issues_on_main(self):
        job = self.data["jobs"]["report"]
        self.assertEqual(job["permissions"], {"issues": "write"})
        self.assertIn("github.ref == 'refs/heads/main'", job["if"])
        self.assertIn("github.event_name != 'pull_request'", job["if"])
        self.assertEqual(self.text.count(": write"), 1)

    def test_every_step_after_the_gate_waits_for_it(self):
        steps = self.data["jobs"]["check"]["steps"]
        gate = next(i for i, step in enumerate(steps) if step.get("id") == "gate")
        for step in steps[gate + 1:]:
            self.assertTrue(step.get("if", "").startswith("steps.gate.outputs.run == 'true'"), step)


class Callers(unittest.TestCase):
    def test_both_callers_pin_the_commit_and_grant_what_the_jobs_need(self):
        for name, text in callers.render("o/site", COMMIT, build=True).items():
            with self.subTest(name=name):
                data = load(text)
                job = data["jobs"]["check"]
                self.assertEqual(job["uses"], f"umbral-au/.github/.github/workflows/check.yml@{COMMIT}")
                self.assertEqual(job["permissions"], {"contents": "read", "actions": "read", "issues": "write"})
                self.assertEqual(data["permissions"], {"contents": "read"})
                self.assertIs(job["with"]["build"], True)
                self.assertEqual(data["concurrency"]["group"].split("${{")[0], "ci-")
                self.assertNotIn("{", re.sub(r"\$\{\{[^}]*\}\}", "", text).replace("{}", ""))

    def test_ci_runs_lab_relevant_pull_requests_main_nightly_and_weekly(self):
        data = load(callers.render("o/site", COMMIT)["ci.yml"])
        paths = data["on"]["pull_request"]["paths"]
        for path in (".github/**", "**/pnpm-lock.yaml", "**/Cargo.lock", "**/mise.toml", "**/rust-toolchain.toml"):
            self.assertIn(path, paths)
        self.assertEqual(data["on"]["push"], {"branches": ["main"]})
        nightly, weekly = [entry["cron"] for entry in data["on"]["schedule"]]
        self.assertEqual(nightly.split()[2:], ["*", "*", "*"])
        self.assertEqual(weekly.split()[2:], ["*", "*", "6"])
        self.assertIn("workflow_dispatch", data["on"])
        self.assertEqual(data["concurrency"]["cancel-in-progress"], "${{ github.event_name == 'pull_request' }}")

    def test_lab_runs_a_labelled_pull_request(self):
        data = load(callers.render("o/site", COMMIT)["lab.yml"])
        self.assertEqual(data["on"], {"pull_request": {"types": ["labeled", "synchronize", "reopened"]}})
        self.assertIn("'lab'", data["jobs"]["check"]["if"])

    def test_times_are_off_peak_and_spread_by_repository(self):
        times = set()
        for n in range(45):
            nightly, weekly = callers.crons(f"org/repo-{n}")
            minute, hour = map(int, nightly.split()[:2])
            self.assertTrue(14 <= hour <= 17 and 1 <= minute <= 59)
            minute, hour = map(int, weekly.split()[:2])
            self.assertTrue(14 <= hour <= 19 and 1 <= minute <= 59)
            times.add(nightly)
        self.assertGreater(len(times), 35)
        self.assertEqual(callers.crons("Org/Repo"), callers.crons("org/repo"))

    def test_a_short_commit_is_refused(self):
        with self.assertRaises(SystemExit):
            callers.render("o/site", "0123abc")


if __name__ == "__main__":
    unittest.main()
