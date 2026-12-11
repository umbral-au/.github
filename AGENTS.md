# umbral-au/.github

Public organisation profile for Umbral. Everything here is published at github.com/umbral-au as soon as it reaches `main`.

## Constraints

- Name only public repositories, public sites and released or publicly announced products; never mention private repositories, internal hosts, people, plans or prices that are not public.
- Keep the profile consistent with the other organisations' profiles (`umbra-me/.github` and each brand's `.github`): plain British English, short, the same sections and footer.
- Images in `profile/README.md` use absolute `https://github.com/umbral-au/.github/raw/main/...` URLs; relative paths do not render on organisation pages.
- The organisation avatar is uploaded by hand in organisation settings; `profile/assets/umbral-au-avatar.png` is its source. It uses the brand's current official mark; swap it here and re-upload when a new mark is approved.
- Commit or push only with the owner's authorization.

## Shared CI check

- `.github/workflows/check.yml` is the reusable workflow every Umbral repository's CI calls, pinned to a commit. It runs the calling repository's own recipe (`umbra.dev.yaml` or `checks.json`) through `ci/check.py`, the same commands `just check` runs.
- This repository is public: `ci/` and its tests name no private repository, host or person. Test with synthetic recipes only.
- After changing `ci/check.py`, set `CHECK_BLOB` in the workflow to `git hash-object ci/check.py` (`ci/test_workflow.py` fails until you do). Pin every action to a full commit.
- Check: `just check` (`checks.json` runs `ci/`'s tests).
