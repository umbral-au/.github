#!/usr/bin/env python3
"""Write a repository's CI callers: ci/callers/ci.yml and lab.yml, pinned to
a commit of this repository, with the repository's own nightly and weekly
times.

  callers.py OWNER/REPO COMMIT [--build] [--runs-on JSON] [--write DIR]

Times are off-peak in Sydney and spread by the repository's name, so the
lab's two heavy slots never see every repository at once: nightly between
14:00 and 17:59 UTC, the weekly sweep on Saturday between 14:00 and 19:59
UTC. Without --write it prints both files.
"""
from __future__ import annotations

import argparse
import hashlib
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent / "callers"
RUNS_ON = '["self-hosted", "umbra-ci"]'


def spread(slug: str, salt: str, hours: int) -> tuple[int, int]:
    """A minute in a window of `hours` from 14:00 UTC, never on the hour (GitHub's busiest)."""
    slot = int(hashlib.sha256(f"{salt}:{slug.lower()}".encode()).hexdigest(), 16) % (hours * 59)
    return 14 + slot // 59, 1 + slot % 59


def crons(slug: str) -> tuple[str, str]:
    hour, minute = spread(slug, "nightly", 4)
    week_hour, week_minute = spread(slug, "weekly", 6)
    return f"{minute} {hour} * * *", f"{week_minute} {week_hour} * * 6"


def render(slug: str, commit: str, build: bool = False, runs_on: str = RUNS_ON) -> dict[str, str]:
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", slug):
        raise SystemExit(f"callers.py: {slug!r} is not OWNER/REPO")
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise SystemExit("callers.py: pin a full commit of umbral-au/.github")
    nightly, weekly = crons(slug)
    values = {"{nightly}": nightly, "{weekly}": weekly, "{commit}": commit,
              "{runs_on}": runs_on, "{build}": "true" if build else "false"}
    files = {}
    for name in ("ci.yml", "lab.yml"):
        text = (HERE / name).read_text(encoding="utf-8")
        for token, value in values.items():
            text = text.replace(token, value)
        files[name] = text
    return files


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="callers.py", description=__doc__.splitlines()[0])
    parser.add_argument("slug")
    parser.add_argument("commit")
    parser.add_argument("--build", action="store_true")
    parser.add_argument("--runs-on", default=RUNS_ON)
    parser.add_argument("--write", type=Path)
    args = parser.parse_args(argv[1:])
    files = render(args.slug, args.commit, args.build, args.runs_on)
    for name, text in files.items():
        if args.write:
            target = args.write / ".github/workflows" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
            print(f"wrote {target}")
        else:
            print(f"# .github/workflows/{name}\n{text}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
