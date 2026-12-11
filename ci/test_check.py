"""ci/check.py: run a repository's own check recipe in CI, the commands
`just check` runs locally, without the operator CLI."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check  # noqa: E402

RECIPE = """\
schema_version: 1
component: example/site
hosts: [macos, linux, windows]
tools:
  - {executable: node, version: "26.12.0"}
  - {executable: pnpm, version: "11.24.0"}
  - {executable: cargo, version: "1.98.1"}
  - {executable: go, version: ">=1.26.0"}
actions:
  prepare:
    - {executable: umbra, arguments: [registry, exec, --, pnpm, install, --frozen-lockfile], cwd: .}
  check:
    - {executable: pnpm, arguments: [lint], cwd: web}
    - {executable: swift, arguments: [test], cwd: ., hosts: [macos]}
    - {executable: go, arguments: [vet, ./...], cwd: ., environment: {GOWORK: "off"}}
  build: [{executable: pnpm, arguments: [build], cwd: .}]
"""


class Plan(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.repo = Path(scratch.name).resolve()

    def test_prepare_then_check_from_the_recipe_for_this_host(self):
        (self.repo / "umbra.dev.yaml").write_text(RECIPE)
        steps = check.plan(self.repo, "linux")
        self.assertEqual([(s.argv, s.cwd) for s in steps], [
            (["pnpm", "install", "--frozen-lockfile"], self.repo),
            (["pnpm", "lint"], self.repo / "web"),
            (["go", "vet", "./..."], self.repo)])
        self.assertEqual(steps[2].environment, {"GOWORK": "off"})

    def test_build_comes_after_check_when_asked(self):
        (self.repo / "umbra.dev.yaml").write_text(RECIPE)
        self.assertEqual([s.argv for s in check.plan(self.repo, "linux", build=True)][-1], ["pnpm", "build"])
        self.assertNotIn(["pnpm", "build"], [s.argv for s in check.plan(self.repo, "linux")])

    def test_the_registry_wrapper_is_the_only_operator_cli_use_allowed(self):
        (self.repo / "umbra.dev.yaml").write_text(RECIPE.replace(
            "{executable: pnpm, arguments: [lint], cwd: web}",
            "{executable: umbra, arguments: [products, check], cwd: .}"))
        with self.assertRaises(check.Refused):
            check.plan(self.repo, "linux")

    def test_a_recipe_for_other_hosts_has_nothing_to_run_here(self):
        (self.repo / "umbra.dev.yaml").write_text(RECIPE.replace("hosts: [macos, linux, windows]", "hosts: [macos]"))
        self.assertEqual(check.plan(self.repo, "linux"), [])

    def test_checks_json_where_there_is_no_recipe(self):
        (self.repo / "checks.json").write_text(json.dumps(
            {"schema_version": 1, "checks": [["node", "tooling/check.mjs", "--install"]]}))
        self.assertEqual([(s.argv, s.cwd) for s in check.plan(self.repo, "linux")],
                         [(["node", "tooling/check.mjs", "--install"], self.repo)])

    def test_no_recipe_is_an_error(self):
        with self.assertRaises(check.Refused):
            check.plan(self.repo, "linux")

    def test_a_cwd_outside_the_repository_is_refused(self):
        (self.repo / "umbra.dev.yaml").write_text(RECIPE.replace("cwd: web", "cwd: ../elsewhere"))
        with self.assertRaises(check.Refused):
            check.plan(self.repo, "linux")

    def test_exact_tool_versions_for_the_setup_steps(self):
        (self.repo / "umbra.dev.yaml").write_text(RECIPE)
        self.assertEqual(check.tools(self.repo), {"node": "26.12.0", "pnpm": "11.24.0", "rust": "1.98.1"})


class Run(unittest.TestCase):
    def test_steps_run_in_order_and_stop_at_the_first_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "checks.json").write_text(json.dumps({"schema_version": 1, "checks": [
                [sys.executable, "-c", "open('one', 'w')"],
                [sys.executable, "-c", "import sys; sys.exit(3)"],
                [sys.executable, "-c", "open('three', 'w')"]]}))
            done = subprocess.run([sys.executable, str(HERE / "check.py"), "run", str(repo)],
                                  capture_output=True, text=True)
            self.assertEqual(done.returncode, 3, done.stderr)
            self.assertTrue((repo / "one").exists())
            self.assertFalse((repo / "three").exists())

    def test_ci_runs_the_full_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "checks.json").write_text(json.dumps({"schema_version": 1, "checks": [
                [sys.executable, "-c", "import os; open('mode', 'w').write(os.environ['UMBRAL_CHECK_MODE'])"]]}))
            subprocess.run([sys.executable, str(HERE / "check.py"), "run", str(repo)], check=True,
                           capture_output=True)
            self.assertEqual((repo / "mode").read_text(), "full")


if __name__ == "__main__":
    unittest.main()
