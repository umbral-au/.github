#!/usr/bin/env python3
"""Run a repository's own check in CI: the commands `just check` runs locally.

A repository describes its check once, in `umbra.dev.yaml` (its `prepare`
then `check` actions) or, without one, in `checks.json`. Developers run it
with `just check`; CI runs it with this script, through the reusable
workflow `.github/workflows/check.yml`, so the two can't drift.

  check.py plan REPO    print the commands for this host
  check.py tools REPO   the exact tool versions the recipe pins (to $GITHUB_OUTPUT)
  check.py run REPO [--build]   prepare, then check (then build); stops at the first failure

The operator CLI isn't needed: the one use recipes make of it,
`umbra registry exec -- COMMAND`, gives COMMAND the private registry, which
the CI runner's own environment already provides, so it runs as COMMAND.
CI always checks in full (UMBRAL_CHECK_MODE=full).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

WRAPPER = ["umbra", "registry", "exec", "--"]
# Tools the reusable workflow can set up, by the name it uses.
SETUP = {"node": "node", "pnpm": "pnpm", "cargo": "rust", "rustc": "rust", "go": "go", "bun": "bun",
         "python3": "python"}
EXACT = re.compile(r"\d+(\.\d+)+")


class Refused(Exception):
    """The recipe can't be run as it is."""


@dataclass
class Step:
    argv: list[str]
    cwd: Path
    environment: dict[str, str] = field(default_factory=dict)


def host() -> str:
    return {"darwin": "macos", "win32": "windows"}.get(sys.platform, "linux")


def recipe(repo: Path) -> dict | None:
    path = repo / "umbra.dev.yaml"
    if not path.exists():
        return None
    import yaml  # only recipes need it; the workflow provides it
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise Refused("umbra.dev.yaml: unsupported schema")
    return data


def inside(repo: Path, cwd: str) -> Path:
    where = (repo / cwd).resolve()
    if where != repo.resolve() and repo.resolve() not in where.parents:
        raise Refused(f"cwd {cwd!r} is outside the repository")
    return where


def plan(repo: Path, on: str | None = None, build: bool = False) -> list[Step]:
    on = on or host()
    data = recipe(repo)
    if data is None:
        path = repo / "checks.json"
        if not path.exists():
            raise Refused("no check recipe: umbra.dev.yaml or checks.json")
        listed = json.loads(path.read_text())
        if listed.get("schema_version") != 1:
            raise Refused("checks.json: unsupported schema")
        return [Step([str(part) for part in command], repo) for command in listed["checks"]]
    if on not in data.get("hosts", [on]):
        return []
    steps = []
    actions = data.get("actions") or {}
    names = ["prepare", "check", *(["build"] if build else [])]
    for entry in [step for name in names for step in actions.get(name) or []]:
        if on not in entry.get("hosts", [on]):
            continue
        argv = [str(entry["executable"]), *[str(arg) for arg in entry.get("arguments", [])]]
        if argv[:len(WRAPPER)] == WRAPPER:
            argv = argv[len(WRAPPER):]
        if argv[0] == "umbra":
            raise Refused(f"step {' '.join(argv[:3])} needs the operator CLI, which CI doesn't have")
        environment = {str(k): str(v) for k, v in (entry.get("environment") or {}).items()}
        steps.append(Step(argv, inside(repo, str(entry.get("cwd", "."))), environment))
    return steps


def tools(repo: Path) -> dict[str, str]:
    data = recipe(repo) or {}
    pinned = {}
    for tool in data.get("tools") or []:
        name, version = SETUP.get(tool.get("executable")), str(tool.get("version", ""))
        if name and EXACT.fullmatch(version):
            pinned[name] = version
    return pinned


def run(repo: Path, build: bool = False) -> int:
    steps = plan(repo, build=build)
    if not steps:
        print(f"check: nothing to run on {host()} for this repository", flush=True)
        return 0
    for step in steps:
        shown = " ".join(step.argv)
        print(f"::group::{shown}", flush=True)
        try:
            done = subprocess.run(step.argv, cwd=step.cwd,
                                  env={**os.environ, "UMBRAL_CHECK_MODE": "full", **step.environment})
        except FileNotFoundError:
            print(f"::endgroup::\n::error::{step.argv[0]} is not installed on this runner", flush=True)
            return 127
        print("::endgroup::", flush=True)
        if done.returncode:
            print(f"::error::{shown} failed with exit status {done.returncode}", flush=True)
            return done.returncode
    return 0


def main(argv: list[str]) -> int:
    build = argv[3:] == ["--build"]
    if build and argv[1] == "run":
        argv = argv[:3]
    if len(argv) != 3 or argv[1] not in ("plan", "tools", "run"):
        print(__doc__, file=sys.stderr)
        return 2
    repo = Path(argv[2])
    try:
        if argv[1] == "plan":
            for step in plan(repo):
                print(" ".join(step.argv), f"(in {step.cwd})")
            return 0
        if argv[1] == "tools":
            lines = [f"{name}={version}" for name, version in sorted(tools(repo).items())]
            text = "".join(line + "\n" for line in lines)
            if os.environ.get("GITHUB_OUTPUT"):
                with open(os.environ["GITHUB_OUTPUT"], "a") as out:
                    out.write(text)
            else:
                sys.stdout.write(text)
            return 0
        return run(repo, build)
    except Refused as reason:
        print(f"::error::check: {reason}", flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
