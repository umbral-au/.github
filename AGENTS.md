# umbral-au/.github

Public organisation profile for Umbral. Everything here is published at github.com/umbral-au as soon as it reaches `main`.

## Constraints

- Name only public repositories, public sites and released or publicly announced products; never mention private repositories, internal hosts, people, plans or prices that are not public.
- Keep the profile consistent with the other organisations' profiles (`umbra-me/.github` and each brand's `.github`): plain British English, short, the same sections and footer.
- Images in `profile/README.md` use absolute `https://github.com/umbral-au/.github/raw/main/...` URLs; relative paths do not render on organisation pages.
- The organisation avatar is uploaded by hand in organisation settings; `profile/assets/umbral-au-avatar.png` is its source. It uses the brand's current official mark; swap it here and re-upload when a new mark is approved.
- Commit or push only with the owner's authorization.

## Shared CI check

- `ci/check.py` is the one interpreter of a repository's check recipe (`umbra.dev.yaml` or `checks.json`): `just check` runs it on dev machines (the copy the repository's workflow pins) and CI runs it through `.github/workflows/check.yml`. It must run on macOS, Windows and Linux with the standard library plus PyYAML.
- `.github/workflows/check.yml` is the reusable workflow every repository's CI calls, pinned to a commit. Its check job only reads; its report job opens and closes a `main-red` issue when main turns red or green. It never runs a fork's code.
- `ci/callers/` holds the two callers every repository copies (`ci.yml`: lab-relevant pull requests, main after each merge, nightly when main moved, weekly in full; `lab.yml`: pull requests labelled `lab`). Write them with `python3 ci/callers.py OWNER/REPO COMMIT --write <checkout>`, which pins the commit and spreads the nightly and weekly times.
- This repository is public: `ci/` and its tests name no private repository, host or person, and nothing here holds a secret. Test with synthetic recipes only.
- After changing `ci/check.py`, set `CHECK_BLOB` in the workflow to `git hash-object ci/check.py` (`ci/test_workflow.py` fails until you do). Pin every action to a full commit.
- Check: `just check` (`checks.json` runs `ci/`'s tests through uv, with PyYAML).
