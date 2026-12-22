## What this changes

<!-- One or two sentences. -->

## Why

<!-- Link the issue or discussion: Fixes #123 -->

## How it was tested

<!-- Tests added or changed, and anything you checked by hand (with the fake radio). -->

## Checklist

- [ ] `./scripts/quality/all_quality.sh` passes (or the backend and frontend checks in CONTRIBUTING.md).
- [ ] New behavior has tests, and the tests don't reach the network.
- [ ] No keys, passwords, tokens, real node names, keys, positions or addresses in code, tests, logs or screenshots.
- [ ] Nothing changes a radio's contacts, channels or settings unless the user asked for it; no new unprompted radio traffic.
- [ ] Every message of a bot answer fits the radio's limit (long answers are split the way the bot is set).
- [ ] `docs/OTHEX.md` is updated if behavior or settings changed.
- [ ] `CHANGELOG.md` has a line for anything a user would notice.
- [ ] No rename of a name listed under "Names that stay" in `CONTRIBUTING.md`.
