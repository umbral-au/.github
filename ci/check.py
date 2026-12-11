#!/usr/bin/env python3
"""Run a repository's own check: the one interpreter for `just check` and CI.

A repository describes its check once, in `umbra.dev.yaml` (its `prepare`,
`check` and `build` actions) or, without one, in `checks.json`. Developers
run it with `just check` (~/umbral/scripts/check.py runs this script, the
copy the repository's workflow pins); CI runs it through the reusable
workflow `.github/workflows/check.yml`. Same recipe, same interpreter, so
the two can't drift.

  check.py plan REPO [--actions A,B] [--ci]   print the commands for this host
  check.py tools REPO                         exact tool versions, for CI's setup steps
  check.py run REPO [--actions A,B] [--ci]    run them; stops at the first failure
  check.py gate                               CI: does this run check; is main's red issue open
  check.py report success|failure             CI: open, add to or close main's red issue

--actions defaults to `check`; CI passes `prepare,check` (and `build`).
--ci: the runner provides the private registry, so `umbra registry exec --
COMMAND` runs as COMMAND; without it (a dev machine) `umbra` provides it.
No other use of the operator CLI is allowed.

Every step runs as `umbra products` ran it: with an allowlisted
environment and the recipe's own `environment` on top, with an installed
exact `.node-version` found through mise (never installed), after the
recipe's pinned tools are confirmed, and failing if it changes the
repository's files. UMBRAL_CHECK_MODE passes through (`just check`'s
affected mode) and is `full` when unset. Standard library, plus PyYAML for
umbra.dev.yaml.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

WRAPPER = ["umbra", "registry", "exec", "--"]
ACTIONS = ("prepare", "check", "build")
# Tools the reusable workflow can set up, by the name it uses.
SETUP = {"node": "node", "pnpm": "pnpm", "cargo": "rust", "rustc": "rust", "go": "go", "bun": "bun",
         "python3": "python"}
EXACT = re.compile(r"\d+(\.\d+)+")
# What a step sees: `umbra products`' list, what Windows programs need to
# start, and the lab runner's registry and private-dependency settings.
ALLOW = {
    "PATH", "HOME", "USER", "LOGNAME", "USERPROFILE", "SystemRoot", "TEMP", "TMP", "TMPDIR", "LANG",
    "CARGO_HOME", "RUSTUP_HOME", "UMBRAL_CHECK_MODE", "UMBRAL_CHECK_BASE", "UMBRAL_CHANGED_FILES",
    "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "SYSTEMDRIVE", "APPDATA", "LOCALAPPDATA",
    "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
    "CI", "GITHUB_ACTIONS", "PNPM_HOME", "GOTOOLCHAIN",
    "NPM_CONFIG_USERCONFIG", "npm_config_userconfig", "npm_config_cafile", "NODE_EXTRA_CA_CERTS",
    "CARGO_NET_GIT_FETCH_WITH_CLI", "GIT_CONFIG_COUNT",
}
ALLOW_PREFIXES = ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")
PUBLIC_ENV_TEMPLATES = {".env.example", ".env.dev.example"}


class Refused(Exception):
    """The recipe can't be run as it is."""


@dataclass
class Step:
    argv: list[str]
    cwd: Path
    environment: dict[str, str] = field(default_factory=dict)


def host() -> str:
    return {"darwin": "macos", "win32": "windows"}.get(sys.platform, "linux")


def say(message: str, error: bool = False) -> None:
    prefix = "::error::" if error and os.environ.get("GITHUB_ACTIONS") == "true" else ""
    print(f"{prefix}check: {message}", flush=True)


def recipe(repo: Path) -> dict | None:
    path = repo / "umbra.dev.yaml"
    if not path.exists():
        return None
    try:
        import yaml
    except ImportError:
        raise Refused("umbra.dev.yaml needs PyYAML 6.0.3 in this Python; `just doctor` says how") from None
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise Refused("umbra.dev.yaml: unsupported schema")
    return data


def inside(repo: Path, cwd: str) -> Path:
    where = (repo / cwd).resolve()
    if where != repo.resolve() and repo.resolve() not in where.parents:
        raise Refused(f"cwd {cwd!r} is outside the repository")
    return where


def plan(repo: Path, on: str | None = None, actions: tuple[str, ...] = ("check",),
         ci: bool = True) -> list[Step]:
    on = on or host()
    data = recipe(repo)
    if data is None:
        path = repo / "checks.json"
        if not path.exists():
            raise Refused("no check recipe: umbra.dev.yaml or checks.json")
        try:
            listed = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as error:
            raise Refused(f"checks.json: not JSON: {error}") from None
        commands = listed.get("checks") if isinstance(listed, dict) else None
        if (not isinstance(listed, dict) or listed.get("schema_version") != 1
                or set(listed) != {"schema_version", "checks"} or not isinstance(commands, list)
                or not all(isinstance(c, list) and c and all(isinstance(w, str) for w in c) for c in commands)):
            raise Refused('checks.json: needs {"schema_version": 1, "checks": [[program, args...], ...]}')
        # checks.json is one list, the check, which prepares for itself.
        if "check" not in actions:
            return []
        return [Step([str(part) for part in command], repo.resolve()) for command in listed["checks"]]
    if on not in data.get("hosts", [on]):
        return []
    declared = data.get("actions") or {}
    steps = []
    for entry in [step for name in actions for step in declared.get(name) or []]:
        if on not in entry.get("hosts", [on]):
            continue
        argv = [str(entry["executable"]), *[str(arg) for arg in entry.get("arguments", [])]]
        if ci and argv[:len(WRAPPER)] == WRAPPER:
            argv = argv[len(WRAPPER):]
        if argv[0] == "umbra" and (ci or argv[:len(WRAPPER)] != WRAPPER):
            raise Refused(f"step {' '.join(argv[:3])} needs the operator CLI; "
                          "only `umbra registry exec --` is allowed")
        environment = {str(k): str(v) for k, v in (entry.get("environment") or {}).items()}
        steps.append(Step(argv, inside(repo, str(entry.get("cwd", "."))), environment))
    return steps


def tools(repo: Path) -> dict[str, str]:
    """Exact versions the setup steps can install: plain `--version` tools only."""
    data = recipe(repo) or {}
    pinned = {}
    for tool in data.get("tools") or []:
        name, version = SETUP.get(tool.get("executable")), str(tool.get("version", ""))
        if name and not tool.get("arguments") and EXACT.fullmatch(version):
            pinned[name] = version
    return pinned


def numbers(value: str) -> list[int] | None:
    found = re.search(r"\d[\d.]*", value)
    if not found:
        return None
    parts = [int(part) for part in found.group(0).split(".") if part]
    return parts + [0] * (3 - len(parts))


def version_matches(declared: str, observed: str) -> bool:
    """`umbra products`' rule: `available`, an exact version, or clauses such as `>=1.26 <2`."""
    if declared == "available":
        return True
    actual = numbers(observed)
    if actual is None or not declared.strip():
        return False
    for clause in declared.split():
        operator = next((op for op in (">=", "<=", "<", ">") if clause.startswith(op)), "=")
        version = clause[len(operator):] if operator != "=" else clause
        if not re.fullmatch(r"[\d.]+", version):
            return False
        expected = numbers(version)
        if expected is None:
            return False
        width = max(len(actual), len(expected))
        a, e = actual + [0] * (width - len(actual)), expected + [0] * (width - len(expected))
        if not {">=": a >= e, "<=": a <= e, "<": a < e, ">": a > e, "=": a == e}[operator]:
            return False
    return True


def base_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k in ALLOW or k.startswith(ALLOW_PREFIXES)}
    env.setdefault("UMBRAL_CHECK_MODE", "full")
    return env


def node_path(where: Path, path: str) -> str:
    """Put an installed exact `.node-version` first, as `umbra products` did; never install."""
    try:
        pin = (where / ".node-version").read_text().strip()
    except OSError:
        return path
    if not re.fullmatch(r"[\d.]+", pin):
        return path
    node = shutil.which("node", path=path)
    if node:
        done = subprocess.run([node, "--version"], capture_output=True, text=True)
        if done.returncode == 0 and version_matches(pin, done.stdout):
            return path
    mise = shutil.which("mise", path=path)
    if not mise:
        return path
    done = subprocess.run([mise, "which", "node", "--tool", f"node@{pin}"], cwd=where,
                          capture_output=True, text=True)
    binary = Path(done.stdout.strip())
    if done.returncode or not binary.is_absolute() or not binary.is_file():
        return path
    return os.pathsep.join([str(binary.parent), path])


def missing_tools(repo: Path, env: dict[str, str], on: str | None = None) -> list[str]:
    """The recipe's pinned tools this machine lacks or has at another version."""
    on = on or host()
    path = node_path(repo, env.get("PATH", ""))
    problems = []
    for tool in (recipe(repo) or {}).get("tools") or []:
        if on not in tool.get("hosts", [on]):
            continue
        name, declared = str(tool["executable"]), str(tool.get("version", ""))
        args = [str(a) for a in tool.get("arguments") or []] or (["version"] if name == "go" else ["--version"])
        found = shutil.which(name, path=path)
        done = subprocess.run([found, *args], cwd=repo, env={**env, "PATH": path},
                              capture_output=True, text=True) if found else None
        observed = done.stdout.strip() if done else ""
        if done is None or done.returncode:
            problems.append(f"{name} {declared}: not installed")
        elif not version_matches(declared, observed):
            problems.append(f"{name} {declared}: found {(observed.splitlines() or ['?'])[0]}")
    return problems


def fingerprint(repo: Path) -> str:
    """The repository's files as `umbra products` saw them: tracked and
    unignored, by content, executable bit and symlink target. A `.env` git
    doesn't ignore is refused, as there."""
    def git(*args: str, data: bytes | None = None) -> bytes:
        done = subprocess.run(["git", "-C", str(repo), *args], input=data, capture_output=True,
                              env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
        if done.returncode:
            raise Refused(f"git {args[0]} failed in {repo}")
        return done.stdout
    names = set(filter(None, git("ls-files", "--cached", "--others", "--exclude-standard", "-z").split(b"\0")))
    head = subprocess.run(["git", "-C", str(repo), "ls-tree", "-r", "--name-only", "-z", "HEAD"],
                          capture_output=True)
    if head.returncode == 0:
        names |= set(filter(None, head.stdout.split(b"\0")))
    rows, regular = {}, []
    for raw in sorted(names):
        name = raw.decode("utf-8", "surrogateescape")
        if any(part == ".env" or part.startswith(".env.") and part not in PUBLIC_ENV_TEMPLATES
               for part in name.split("/")):
            raise Refused(f"{name}: an environment file git doesn't ignore; ignore or remove it")
        target = repo / name
        if target.is_symlink():
            rows[name] = "symlink:" + hashlib.sha256(os.fsencode(os.readlink(target))).hexdigest()
        elif not target.exists():
            rows[name] = "deleted"
        elif target.is_file():
            regular.append(name)
    if regular:
        listing = "".join(str((repo / name).resolve()) + "\n" for name in regular).encode()
        blobs = git("hash-object", "--stdin-paths", data=listing).decode().split()
        for name, blob in zip(regular, blobs, strict=True):
            executable = os.name != "nt" and os.access(repo / name, os.X_OK)
            rows[name] = f"regular:{str(executable).lower()}:{blob}"
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()


def run(repo: Path, actions: tuple[str, ...] = ("check",), ci: bool = True) -> int:
    repo = repo.resolve()
    grouped = os.environ.get("GITHUB_ACTIONS") == "true"
    data = recipe(repo)
    if data is not None and host() not in data.get("hosts", [host()]):
        say(f"its recipe doesn't run on {host()}")
        return 0
    steps = plan(repo, actions=actions, ci=ci)
    if not steps:
        say(f"nothing to run on {host()} for this repository")
        return 0
    env = base_env()
    problems = missing_tools(repo, env)
    for problem in problems:
        say(f"pinned tool {problem}", error=True)
    if problems:
        return 1
    before = fingerprint(repo)
    for step in steps:
        shown = " ".join(step.argv)
        print(f"::group::{shown}" if grouped else f"$ {shown}  (in {step.cwd})", flush=True)
        path = node_path(step.cwd, env.get("PATH", ""))
        program = shutil.which(step.argv[0], path=path)
        done = subprocess.run([program, *step.argv[1:]], cwd=step.cwd,
                              env={**env, "PATH": path, **step.environment}) if program else None
        if grouped:
            print("::endgroup::", flush=True)
        if done is None:
            say(f"{step.argv[0]} is not installed", error=True)
            return 127
        if done.returncode:
            say(f"{shown} failed with exit status {done.returncode}", error=True)
            return done.returncode
        if fingerprint(repo) != before:
            say(f"{shown} changed the repository's files; a check must leave them as they were", error=True)
            return 1
    return 0


# CI only, from here: when a scheduled run has work, and main's red issue.

RED_LABEL = "main-red"


def github(method: str, route: str, body: dict | None = None) -> tuple[int, object]:
    """One GitHub API call with the job's own token (GH_TOKEN); no other secret."""
    import urllib.error
    import urllib.request
    url = f"{os.environ.get('GITHUB_API_URL', 'https://api.github.com')}/repos/{os.environ['GITHUB_REPOSITORY']}{route}"
    request = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body else None, headers={
        "Authorization": f"Bearer {os.environ['GH_TOKEN']}", "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read() or b"null")
    except urllib.error.HTTPError as error:
        return error.code, None


def output(**values: str) -> None:
    text = "".join(f"{key}={value}\n" for key, value in values.items())
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            out.write(text)
    else:
        sys.stdout.write(text)


def gate(api=github) -> dict[str, str]:
    """Should this run check, and is main's red issue open?

    A scheduled run whose cron leaves the day of the week as `*` is the
    nightly one: it checks only when main moved since its last green run of
    this workflow. A cron with a day of the week is the weekly full sweep,
    which always checks. Every other event checks."""
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    on_main = os.environ.get("GITHUB_REF") == "refs/heads/main"
    result = {"run": "true", "red-issue": ""}
    if on_main:
        result["red-issue"] = open_red_issue(api)
    if os.environ.get("GITHUB_EVENT_NAME") == "schedule" and str(event.get("schedule", "")).split()[4:] == ["*"]:
        workflow = os.environ["GITHUB_WORKFLOW_REF"].split("@")[0].split("/", 2)[2]
        status, runs = api("GET", f"/actions/workflows/{Path(workflow).name}/runs?branch=main&status=success&per_page=1")
        # Without an answer, check: a needless run costs less than a missed one.
        last = runs.get("workflow_runs") if status == 200 and isinstance(runs, dict) else None
        if last and last[0]["head_sha"] == os.environ["GITHUB_SHA"]:
            say(f"main is verified at {os.environ['GITHUB_SHA'][:12]} already; the nightly run has nothing to do")
            result["run"] = "false"
    return result


def open_red_issue(api=github) -> str:
    status, issues = api("GET", f"/issues?labels={RED_LABEL}&state=open&per_page=1")
    return str(issues[0]["number"]) if status == 200 and issues else ""


def report(outcome: str, api=github) -> None:
    """Open (or add to) main's red issue on a failed main run; close it on a green one."""
    red_issue = open_red_issue(api)
    sha = os.environ["GITHUB_SHA"]
    url = f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    if outcome == "failure":
        note = f"The check failed on main at {sha[:12]}: {url}"
        if red_issue:
            api("POST", f"/issues/{red_issue}/comments", {"body": note})
            return
        api("POST", "/labels", {"name": RED_LABEL, "color": "d73a4a", "description": "The check is failing on main"})
        status, _ = api("POST", "/issues", {"title": "main is red", "labels": [RED_LABEL], "body": note + (
            "\n\nThe shared check opened this issue and closes it when main is green again.")})
        if status != 201:
            say(f"could not open the {RED_LABEL} issue (HTTP {status}); are issues turned on?", error=True)
    elif outcome == "success" and red_issue:
        api("POST", f"/issues/{red_issue}/comments", {"body": f"Green again at {sha[:12]}: {url}"})
        api("PATCH", f"/issues/{red_issue}", {"state": "closed", "state_reason": "completed"})


def main(argv: list[str]) -> int:
    if argv[1:2] == ["gate"]:
        output(**gate())
        return 0
    if argv[1:2] == ["report"] and len(argv) == 3 and argv[2] in ("success", "failure"):
        report(argv[2])
        return 0
    parser = argparse.ArgumentParser(prog="check.py", description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["plan", "tools", "run"])
    parser.add_argument("repo", type=Path)
    parser.add_argument("--actions", default="check", help="comma-separated: prepare, check, build")
    parser.add_argument("--ci", action="store_true", help="the runner provides the private registry")
    args = parser.parse_args(argv[1:])
    actions = tuple(name for name in args.actions.split(",") if name)
    if not actions or any(name not in ACTIONS for name in actions):
        parser.error(f"--actions takes a comma-separated list of {', '.join(ACTIONS)}")
    try:
        if args.command == "plan":
            for step in plan(args.repo, actions=actions, ci=args.ci):
                print(" ".join(step.argv), f"(in {step.cwd})")
            return 0
        if args.command == "tools":
            output(**tools(args.repo))
            return 0
        return run(args.repo, actions, args.ci)
    except Refused as reason:
        say(str(reason), error=True)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
