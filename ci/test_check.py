"""ci/check.py: the one interpreter of a repository's check recipe, for
`just check` and CI."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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
  - {executable: pnpm, arguments: [exec, node, --version], version: "26.12.0"}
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
PY = sys.executable


def scratch(test: unittest.TestCase) -> Path:
    folder = tempfile.TemporaryDirectory()
    test.addCleanup(folder.cleanup)
    return Path(folder.name).resolve()


def git_repo(test: unittest.TestCase, checks: list[list[str]], recipe: str | None = None) -> Path:
    repo = scratch(test)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".gitignore").write_text("out/\n")
    if recipe is None:
        (repo / "checks.json").write_text(json.dumps({"schema_version": 1, "checks": checks}))
    else:
        (repo / "umbra.dev.yaml").write_text(recipe)
    return repo


def run(repo: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([PY, str(HERE / "check.py"), "run", str(repo), *args], capture_output=True,
                          text=True, env={**os.environ, **(env or {})})


class Plan(unittest.TestCase):
    def setUp(self):
        self.repo = scratch(self)

    def test_the_actions_asked_for_in_order_for_this_host(self):
        (self.repo / "umbra.dev.yaml").write_text(RECIPE)
        steps = check.plan(self.repo, "linux", ("prepare", "check"))
        self.assertEqual([(s.argv, s.cwd) for s in steps], [
            (["pnpm", "install", "--frozen-lockfile"], self.repo),
            (["pnpm", "lint"], self.repo / "web"),
            (["go", "vet", "./..."], self.repo)])
        self.assertEqual(steps[2].environment, {"GOWORK": "off"})

    def test_check_alone_by_default_and_build_only_when_asked(self):
        (self.repo / "umbra.dev.yaml").write_text(RECIPE)
        self.assertEqual([s.argv for s in check.plan(self.repo, "linux")], [["pnpm", "lint"], ["go", "vet", "./..."]])
        self.assertEqual([s.argv for s in check.plan(self.repo, "linux", ("check", "build"))][-1], ["pnpm", "build"])

    def test_a_dev_machine_keeps_the_registry_wrapper(self):
        (self.repo / "umbra.dev.yaml").write_text(RECIPE)
        steps = check.plan(self.repo, "linux", ("prepare",), ci=False)
        self.assertEqual(steps[0].argv, ["umbra", "registry", "exec", "--", "pnpm", "install", "--frozen-lockfile"])

    def test_the_registry_wrapper_is_the_only_operator_cli_use_allowed(self):
        (self.repo / "umbra.dev.yaml").write_text(RECIPE.replace(
            "{executable: pnpm, arguments: [lint], cwd: web}",
            "{executable: umbra, arguments: [products, check], cwd: .}"))
        for ci in (True, False):
            with self.subTest(ci=ci), self.assertRaises(check.Refused):
                check.plan(self.repo, "linux", ci=ci)

    def test_a_recipe_for_other_hosts_has_nothing_to_run_here(self):
        (self.repo / "umbra.dev.yaml").write_text(RECIPE.replace("hosts: [macos, linux, windows]", "hosts: [macos]"))
        self.assertEqual(check.plan(self.repo, "linux"), [])

    def test_checks_json_is_the_check_and_prepares_itself(self):
        (self.repo / "checks.json").write_text(json.dumps(
            {"schema_version": 1, "checks": [["node", "tooling/check.mjs", "--install"]]}))
        self.assertEqual([(s.argv, s.cwd) for s in check.plan(self.repo, "linux", ("prepare", "check"))],
                         [(["node", "tooling/check.mjs", "--install"], self.repo)])
        self.assertEqual(check.plan(self.repo, "linux", ("prepare",)), [])

    def test_a_malformed_checks_json_is_refused(self):
        for value in ({"checks": [["x"]]}, {"schema_version": 1, "checks": "x"},
                      {"schema_version": 1, "checks": [[]]}, {"schema_version": 1, "checks": [["x", 1]]},
                      {"schema_version": 1, "checks": [], "extra": 1}, ["x"]):
            with self.subTest(value=value):
                (self.repo / "checks.json").write_text(json.dumps(value))
                with self.assertRaises(check.Refused):
                    check.plan(self.repo, "linux")
        (self.repo / "checks.json").write_text("{not json")
        with self.assertRaises(check.Refused):
            check.plan(self.repo, "linux")

    def test_no_recipe_is_an_error(self):
        with self.assertRaises(check.Refused):
            check.plan(self.repo, "linux")

    def test_a_cwd_outside_the_repository_is_refused(self):
        (self.repo / "umbra.dev.yaml").write_text(RECIPE.replace("cwd: web", "cwd: ../elsewhere"))
        with self.assertRaises(check.Refused):
            check.plan(self.repo, "linux")

    def test_exact_plain_tool_versions_for_the_setup_steps(self):
        (self.repo / "umbra.dev.yaml").write_text(RECIPE)
        self.assertEqual(check.tools(self.repo), {"node": "26.12.0", "pnpm": "11.24.0", "rust": "1.98.1"})


class Versions(unittest.TestCase):
    def test_umbra_products_version_rule(self):
        cases = [("26.12.0", "v26.12.0", True), ("26.12.0", "v26.12.1", False),
                 (">=1.26.0", "go version go1.27.3 linux/amd64", True), (">=24", "v22.1.0", False),
                 (">=3.11 <4", "Python 3.14.7", True), ("available", "anything", True),
                 ("1.98.1", "no version here", False), ("", "1.0.0", False), ("~1.2", "1.2.0", False)]
        for declared, observed, expected in cases:
            with self.subTest(declared=declared, observed=observed):
                self.assertEqual(check.version_matches(declared, observed), expected)


class Run(unittest.TestCase):
    def test_steps_run_in_order_and_stop_at_the_first_failure(self):
        repo = git_repo(self, [[PY, "-c", "import os; os.makedirs('out', exist_ok=True); open('out/one', 'w')"],
                               [PY, "-c", "import sys; sys.exit(3)"],
                               [PY, "-c", "open('out/three', 'w')"]])
        done = run(repo)
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        self.assertTrue((repo / "out/one").exists())
        self.assertFalse((repo / "out/three").exists())

    def test_the_mode_is_full_unless_just_check_passes_its_own(self):
        repo = git_repo(self, [[PY, "-c", "import os; os.makedirs('out', exist_ok=True); "
                                "open('out/mode', 'w').write(os.environ['UMBRAL_CHECK_MODE'])"]])
        clean = {k: v for k, v in os.environ.items() if k != "UMBRAL_CHECK_MODE"}
        subprocess.run([PY, str(HERE / "check.py"), "run", str(repo)], check=True, capture_output=True, env=clean)
        self.assertEqual((repo / "out/mode").read_text(), "full")
        self.assertEqual(run(repo, env={"UMBRAL_CHECK_MODE": "affected"}).returncode, 0)
        self.assertEqual((repo / "out/mode").read_text(), "affected")

    def test_a_step_sees_only_the_allowed_environment_and_its_own(self):
        recipe = (f"schema_version: 1\ncomponent: example/env\nactions:\n  check:\n"
                  f"    - executable: {json.dumps(PY)}\n      arguments: [-c, \"import json, os; "
                  "os.makedirs('out', exist_ok=True); json.dump(dict(os.environ), open('out/env', 'w'))\"]\n"
                  "      environment: {GOWORK: \"off\"}\n")
        repo = git_repo(self, [], recipe)
        done = run(repo, env={"GH_TOKEN": "not-for-steps", "GIT_CONFIG_KEY_0": "url.x.insteadOf",
                              "NPM_CONFIG_USERCONFIG": "/etc/npmrc"})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        seen = json.loads((repo / "out/env").read_text())
        self.assertNotIn("GH_TOKEN", seen)
        self.assertEqual((seen["GIT_CONFIG_KEY_0"], seen["NPM_CONFIG_USERCONFIG"], seen["GOWORK"]),
                         ("url.x.insteadOf", "/etc/npmrc", "off"))

    def test_a_recipe_for_another_host_says_so_and_runs_nothing(self):
        other = "windows" if check.host() != "windows" else "linux"
        repo = git_repo(self, [], f"schema_version: 1\ncomponent: example/x\nhosts: [{other}]\nactions:\n"
                                  f"  check:\n    - {{executable: {json.dumps(PY)}, arguments: [-c, \"open('ran', 'w')\"]}}\n")
        done = run(repo)
        self.assertEqual(done.returncode, 0)
        self.assertIn(f"its recipe doesn't run on {check.host()}", done.stdout)
        self.assertFalse((repo / "ran").exists())

    def test_a_step_that_changes_the_repository_fails(self):
        repo = git_repo(self, [[PY, "-c", "open('generated.txt', 'w').write('x')"]])
        done = run(repo)
        self.assertEqual(done.returncode, 1)
        self.assertIn("changed the repository's files", done.stdout)

    def test_an_environment_file_git_does_not_ignore_is_refused(self):
        repo = git_repo(self, [[PY, "-c", "pass"]])
        (repo / ".env.local").write_text("A=1\n")
        done = run(repo)
        self.assertEqual(done.returncode, 1)
        self.assertIn(".env.local", done.stdout)
        (repo / ".gitignore").write_text("out/\n.env.local\n")
        self.assertEqual(run(repo).returncode, 0)

    def test_a_missing_or_wrong_pinned_tool_stops_before_any_step(self):
        recipe = ("schema_version: 1\ncomponent: example/tools\ntools:\n"
                  "  - {executable: no-such-tool-here, version: \"1.0.0\"}\n"
                  f"  - {{executable: {json.dumps(PY)}, version: \"1.0.0\"}}\n"
                  f"actions:\n  check:\n    - {{executable: {json.dumps(PY)}, arguments: [-c, \"open('ran', 'w')\"]}}\n")
        repo = git_repo(self, [], recipe)
        done = run(repo)
        self.assertEqual(done.returncode, 1)
        self.assertIn("no-such-tool-here 1.0.0: not installed", done.stdout)
        self.assertIn("1.0.0: found Python", done.stdout)
        self.assertFalse((repo / "ran").exists())

    def test_an_installed_node_version_pin_comes_first_on_path(self):
        where = scratch(self)
        (where / ".node-version").write_text("26.12.0\n")
        node = where / "mise-node/bin/node"
        node.parent.mkdir(parents=True)
        node.write_text("")
        answer = subprocess.CompletedProcess([], 0, stdout=f"{node}\n")
        with mock.patch.object(check.shutil, "which", side_effect=lambda name, path=None: f"/bin/{name}"
                               if name == "mise" else None), \
                mock.patch.object(check.subprocess, "run", return_value=answer) as called:
            path = check.node_path(where, "/usr/bin")
        self.assertEqual(path, os.pathsep.join([str(node.parent), "/usr/bin"]))
        self.assertEqual(called.call_args.args[0], ["/bin/mise", "which", "node", "--tool", "node@26.12.0"])


class FakeGitHub:
    def __init__(self, open_issue=None, last_green=None, status=200):
        self.open_issue, self.last_green, self.status, self.calls = open_issue, last_green, status, []

    def __call__(self, method, route, body=None):
        self.calls.append((method, route, body))
        if route.startswith("/issues?labels=main-red"):
            return self.status, [{"number": self.open_issue}] if self.open_issue else []
        if route.startswith("/actions/workflows/ci.yml/runs"):
            runs = [{"head_sha": self.last_green}] if self.last_green else []
            return self.status, {"workflow_runs": runs}
        return 201, {}


class CiEvents(unittest.TestCase):
    SHA = "a" * 40

    def event(self, name, ref="refs/heads/main", schedule=None):
        folder = scratch(self)
        (folder / "event.json").write_text(json.dumps({"schedule": schedule} if schedule else {}))
        values = {"GITHUB_EVENT_NAME": name, "GITHUB_REF": ref, "GITHUB_EVENT_PATH": str(folder / "event.json"),
                  "GITHUB_WORKFLOW_REF": "o/r/.github/workflows/ci.yml@refs/heads/main",
                  "GITHUB_SHA": self.SHA, "GITHUB_SERVER_URL": "https://github.com",
                  "GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "7"}
        patcher = mock.patch.dict(os.environ, values)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_nightly_run_on_a_verified_main_has_nothing_to_do(self):
        self.event("schedule", schedule="17 15 * * *")
        self.assertEqual(check.gate(FakeGitHub(last_green=self.SHA))["run"], "false")

    def test_a_nightly_run_checks_when_main_moved_or_github_does_not_answer(self):
        self.event("schedule", schedule="17 15 * * *")
        self.assertEqual(check.gate(FakeGitHub(last_green="b" * 40))["run"], "true")
        self.assertEqual(check.gate(FakeGitHub(last_green=None))["run"], "true")
        self.assertEqual(check.gate(FakeGitHub(last_green=self.SHA, status=500))["run"], "true")

    def test_the_weekly_sweep_and_other_events_always_check(self):
        self.event("schedule", schedule="40 16 * * 6")
        self.assertEqual(check.gate(FakeGitHub(last_green=self.SHA))["run"], "true")
        self.event("push")
        self.assertEqual(check.gate(FakeGitHub(last_green=self.SHA))["run"], "true")

    def test_the_gate_reports_an_open_red_issue_on_main_only(self):
        self.event("push")
        self.assertEqual(check.gate(FakeGitHub(open_issue=12))["red-issue"], "12")
        self.event("pull_request", ref="refs/pull/3/merge")
        api = FakeGitHub(open_issue=12)
        self.assertEqual(check.gate(api)["red-issue"], "")
        self.assertEqual(api.calls, [])

    def test_a_red_main_opens_one_issue_then_adds_to_it(self):
        self.event("push")
        api = FakeGitHub()
        check.report("failure", api)
        opened = [call for call in api.calls if call[:2] == ("POST", "/issues")]
        self.assertEqual(len(opened), 1)
        self.assertEqual(opened[0][2]["labels"], ["main-red"])
        self.assertIn("https://github.com/o/r/actions/runs/7", opened[0][2]["body"])
        api = FakeGitHub(open_issue=12)
        check.report("failure", api)
        self.assertEqual([c[:2] for c in api.calls if c[0] != "GET"], [("POST", "/issues/12/comments")])

    def test_a_green_main_closes_the_open_issue_and_nothing_else(self):
        self.event("push")
        api = FakeGitHub(open_issue=12)
        check.report("success", api)
        self.assertIn(("PATCH", "/issues/12", {"state": "closed", "state_reason": "completed"}), api.calls)
        api = FakeGitHub()
        check.report("success", api)
        self.assertEqual([c for c in api.calls if c[0] != "GET"], [])


if __name__ == "__main__":
    unittest.main()
