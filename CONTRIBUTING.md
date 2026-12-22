# Contributing to Othex Mesh

Othex Mesh brings many open-source MeshCore projects together in one tool: web chat, live maps, network health, several radios in one history, a radio link, push alerts and an on-air bot. Contributions are welcome: bug reports, ideas, docs, tests and code.

## How to contribute

1. **Start with an issue or a discussion.** Bugs go to [Issues](https://github.com/othex-labs/othex-mesh/issues). Ideas and questions go to [Discussions](https://github.com/othex-labs/othex-mesh/discussions). A new feature should be talked through before code shows up in a pull request.
2. **Copy [the repository](https://github.com/othex-labs/othex-mesh) to your account, branch, change.** Keep each pull request to one change you can explain in a few sentences.
3. **Run the checks** (see "Quality Checks" below). CI, the All Quality and CodeQL workflows in [.github/workflows](.github/workflows), runs the same ones, and a pull request needs them to pass.
4. **Open a pull request** against `main` and fill in the template. A maintainer reviews every pull request before it is merged. Nothing reaches `main` without a review.

First-time contributors: GitHub waits for a maintainer to approve CI on your first pull request. That's normal.

## Where a change belongs

- Othex features live in `app/othex/`, `frontend/src/othex/`, `othex/` and `tests/othex/`, and are described in `docs/OTHEX.md`.
- A bug that also happens in one of the projects listed on the Credits page is best fixed in that project too. Link the issue there.

## Guiding principles

- Be kind in every exchange with developers, maintainers and users.
- Prefer small, clear changes over big sweeping ones. Each commit should be a meaningful piece of work.
- A pull request must be fully understood and endorsed by a human before it is merged. AI help is fine; you own what you submit.
- No new failing lint, typecheck, test or build results.
- **The radio stays safe.** Nothing may change a radio's contacts, channels or settings unless the user asked for it in the UI. Private key export stays off. Read-only and protected-radio modes must keep holding.
- **No unprompted radio traffic.** The bot only answers someone who asked it something. Nothing sends on a timer or on its own.
- **Bot answers fit the mesh.** One message, within the answer length (135 characters by default), no apologies or refusals. Web lookups reach the mesh only as a short answer to the person who asked.
- **No secrets or real data.** Never commit keys, passwords, tokens, real node names, real public keys, real positions or real addresses. Tests and screenshots use the fake radio and fictional names and places.
- **Tests never reach the network.** `tests/othex/conftest.py` blocks it. Use fakes on `engine.lookups` instead.

## Names that stay

Some names in the code do not say Othex Mesh, or must never change. They stay because installs, browsers and other tools already rely on them. Each one has a code comment pointing here. Do not rename them.

| Name | Where | Why it stays |
|---|---|---|
| `MESHCORE_*` environment variables | `app/config.py` | Every install sets its settings with them |
| `data/meshcore.db` (default database path) | `app/config.py` | Existing installs keep their messages there |
| Database tables and migrations, including migration 033, which adds the public `#remoteterm` channel | `app/migrations/` | Migrations have already run on every install; `#remoteterm` is a channel name on the mesh |
| MQTT topic prefix `meshcore` | `app/fanout/mqtt_private.py`, `app/fanout/mqtt_ha.py` | MQTT subscribers listen on `meshcore/...` |
| Community MQTT topics `meshcore/<IATA>/<public key>/packets` and `/status` | `app/fanout/mqtt_community.py`, `app/fanout/community_mqtt.py` | A topic layout shared with other MeshCore tools |
| Home Assistant discovery topics `homeassistant/<component>/meshcore_<node_id>/...`, unique IDs `meshcore_<node_id>_<name>`, device identifiers `meshcore_<node_id>`, manufacturer "MeshCore" | `app/fanout/mqtt_ha.py` | Home Assistant keys devices and entities on them; a rename creates every device twice ([README_HA.md](README_HA.md#names-in-home-assistant)) |
| Login cookie `othex_session` | `app/othex/auth.py` | A rename signs everyone out |
| Service worker cache prefix `othex-shell-` | `frontend/public/sw.js` | Installed apps find their offline copy under it |
| Browser storage keys: `remoteterm-auto-focus-input`, `remoteterm-dark-map`, `remoteterm-distance-unit`, `remoteterm-favorites`, `remoteterm-font-scale`, `remoteterm-last-viewed-conversation`, `remoteterm-local-label`, `remoteterm-map-layer`, `remoteterm-map-since`, `remoteterm-recent-trace-nodes`, `remoteterm-recent-traces`, `remoteterm-render-rich-payloads`, `remoteterm-reopen-last-conversation`, `remoteterm-server-password` (a prefix), `remoteterm-show-battery-percent`, `remoteterm-show-battery-voltage`, `remoteterm-show-path-hop-width`, `remoteterm-sidebar-collapse-state`, `remoteterm-sidebar-section-sort-orders`, `remoteterm-sortOrder`, `remoteterm-status-dot-pulse`, `remoteterm-text-replace-enabled`, `remoteterm-text-replace-map`, `remoteterm-theme` (also read by `frontend/public/sw.js`), `remoteterm-visualizer-settings` | `frontend/src/` | Browsers already keep each user's settings under them |

New names use `othex-`: in-page event names, and new browser storage keys such as the send radio pick, `othex-send-radio` (under a sub-path followed by `:` and that path, so that installations on one host do not share it).

## Local Development

### Backend

```bash
uv sync
MESHCORE_RADIO_READ_ONLY=true uv run uvicorn app.main:app --reload
```

With `MESHCORE_RADIO_READ_ONLY=true` the app only listens: it changes nothing on your radio and sends nothing. Messages waiting on the radio are still read, which takes them off it. Take it out when you work on something that sends, with a radio you can test on.

With an explicit serial port:

```bash
MESHCORE_RADIO_READ_ONLY=true MESHCORE_SERIAL_PORT=/dev/ttyUSB0 uv run uvicorn app.main:app --reload
```

On Windows (PowerShell):

```powershell
uv sync
$env:MESHCORE_RADIO_READ_ONLY="true"
$env:MESHCORE_SERIAL_PORT="COM8"
uv run uvicorn app.main:app --reload
```

### Frontend

```bash
cd frontend
npm install
npm run dev
```

Run both the backend and `npm run dev` for hot-reloading frontend development.

## Quality Checks

Run the full quality suite before proposing or handing off code changes:

```bash
./scripts/quality/all_quality.sh
```

That runs linting, formatting, type checking, tests, and builds for both backend and frontend.

If you need targeted commands while iterating:

```bash
# backend
uv run ruff check app/ tests/ --fix
uv run ruff format app/ tests/
uv run pyright app/
PYTHONPATH=. uv run pytest tests/ -v

# frontend
cd frontend
npm run lint:fix
npm run format
npm run test:run
npm run build
```

## Quality + Publishing Scripts

<details>
<summary>scripts/quality/</summary>

| Script | Purpose |
|--------|---------|
| `all_quality.sh` | Repo-standard gate: autofix (ruff, eslint, prettier), then pyright, pytest, vitest, and frontend build. Run before finishing any code change. |
| `extended_quality.sh` | `all_quality.sh` plus e2e tests and Docker build matrix. Used for release validation. |
| `e2e.sh` | Thin wrapper that runs Playwright e2e tests from `tests/e2e/`. |
| `docker_ci.sh` | Builds the Docker image and runs a smoke test against it. |

</details>

<details>
<summary>scripts/build/</summary>

| Script | Purpose |
|--------|---------|
| `release_common.sh` | Shared shell helpers (version validation, formatting) sourced by other build scripts. |
| `package_release_artifact.sh` | Builds the prebuilt-frontend release zip attached to GitHub releases. |
| `create_github_release.sh` | Creates a GitHub release with changelog notes and the release artifact. |
| `extract_release_notes.sh` | Extracts the latest version's notes from `CHANGELOG.md` for the release body. |
| `collect_licenses.sh` | Gathers third-party license attributions into `LICENSES.md`. |
| `print_frontend_licenses.cjs` | Helper that extracts frontend npm dependency licenses. |
| `dump_api_specs.py` | Dumps the OpenAPI spec from the running backend (developer utility). |

</details>

## E2E Testing

E2E tests exercise the full stack (backend + frontend + real radio hardware) via Playwright.

> [!WARNING]
> E2E tests are **not part of the normal development path** — most contributors will never need to run them. They exist to catch integration issues that unit tests can't and generally only need to be run by maintainers.

> [!CAUTION]
> **Use a radio you keep for tests.** The tests start the app with an empty database. Its start-up moves the radio's contacts and channels into that database and clears the radio's channel slots, and nothing puts them back after the run. The tests also send messages and adverts, and one changes the radio's name for a moment. If the radio holds anything you need, save it first: Radio page > Backup (with the channel keys shown) in your own installation, or an export from the MeshCore app. Afterwards, connect the radio to that installation again and add what is missing from the backup.

### Hardware requirements

- A MeshCore radio, named with `MESHCORE_SERIAL_PORT`, `MESHCORE_TCP_HOST` or `MESHCORE_BLE_ADDRESS`, in capitals (other spellings are taken out of the environment of the run). Nothing is started when none is named: the tests never pick a radio by themselves.
- The radio must be powered on and past its startup sequence before tests begin

### Running

```bash
cd tests/e2e
npm install
npx playwright install chromium  # first time only
export MESHCORE_SERIAL_PORT=/dev/ttyACM0   # your test radio
npx playwright test              # headless
npx playwright test --headed     # watch it run
```

The test harness builds the frontend, then starts its own uvicorn instance on port 8001 with a new, empty database in a temporary folder of its own (`othex-mesh-e2e-…`), whatever database your environment names. Your development server (port 8000) is unaffected.

### Test tiers

**Most tests are fully self-contained.** They seed their own data via API calls or direct DB writes and need only a connected radio. These cover messaging, pagination, search, favorites, settings, fanout integrations, historical decryption, and all UI-only views.

**Mesh-traffic tests (tagged `@mesh-traffic`)** wait up to 3 minutes for an incoming message from another node on the network. If no traffic arrives, they fail with an advisory that the failure may be RF conditions, not a bug. These are: `incoming-message` and `packet-feed` (the last test only).

**The partner-radio DM ACK test (tagged `@partner-radio`)** validates direct-route learning by sending a DM and waiting for an ACK. It requires a second radio in range that has your test radio in its contacts. It is skipped unless you set `E2E_USE_PARTNER_RADIO_FOR_DM_ACK_TEST=1` and name your partner node with `E2E_PARTNER_RADIO_PUBKEY` and `E2E_PARTNER_RADIO_NAME`.

### Making mesh-traffic tests reliable: the echo bot

The most practical way to guarantee incoming traffic is to run an **echo bot on a second radio** monitoring a known channel. When the test suite starts a `@mesh-traffic` test, it sends a trigger message to that channel. If a bot on another radio is listening, it replies — generating the incoming RF packet the test needs within seconds instead of waiting for organic mesh traffic.

The test suite sends `!echo please give incoming message` to the echo channel (default `#othex-e2e`) at the start of each `@mesh-traffic` test. The trigger message is configurable via `E2E_ECHO_TRIGGER_MESSAGE`.

Setup:
1. Set up a second MeshCore radio within RF range of your test radio
2. Run a second Othex Mesh instance on the second radio
3. Configure a bot on the second radio that monitors the echo channel and replies when it sees the trigger. Example bot code:
   ```python
   def bot(sender_name, sender_key, message_text, is_dm,
           channel_key, channel_name, sender_timestamp, path):
       if "!echo" in message_text.lower():
           return f"[ECHO] {message_text}"
       return None
   ```
4. The test suite calls `nudgeEchoBot()` automatically — no manual intervention needed

Without the echo bot, `@mesh-traffic` tests rely on organic traffic from other nodes. In a quiet RF environment they will time out.

### Environment variables

The tests are set up with environment variables (the `E2E_…` ones are read in `tests/e2e/helpers/env.ts`):

| Variable | Default | Purpose |
|----------|---------|---------|
| `MESHCORE_SERIAL_PORT` | *(none)* | Serial port of the test radio; or name it with `MESHCORE_TCP_HOST` or `MESHCORE_BLE_ADDRESS` |
| `E2E_ECHO_CHANNEL` | `#othex-e2e` | Channel the echo bot monitors for traffic generation |
| `E2E_ECHO_TRIGGER_MESSAGE` | `!echo please give incoming message` | Message sent to nudge the echo bot |
| `E2E_USE_PARTNER_RADIO_FOR_DM_ACK_TEST` | off | `1` runs the partner-radio test; it also needs the next two |
| `E2E_PARTNER_RADIO_PUBKEY` | *(none)* | 64-char hex public key of a node that will ACK DMs from your radio |
| `E2E_PARTNER_RADIO_NAME` | *(none)* | Display name of that node (used in UI assertions) |

Example for a contributor with their own two-radio setup:

```bash
MESHCORE_SERIAL_PORT=/dev/ttyACM0 \
E2E_ECHO_CHANNEL="#mytest" \
E2E_USE_PARTNER_RADIO_FOR_DM_ACK_TEST=1 \
E2E_PARTNER_RADIO_PUBKEY="abcd1234...full64charhexkey..." \
E2E_PARTNER_RADIO_NAME="MyTestNode" \
npx playwright test
```

## Pull Request Expectations

- Keep scope tight.
- Explain why the change is needed.
- Link the issue or discussion where the behavior was agreed on.
- Call out any follow-up work left intentionally undone.
- Do not treat code review as the place where the app's direction is first introduced or debated
