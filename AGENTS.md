# AGENTS.md

Notes for anyone, person or coding assistant, changing Othex Mesh. The full contributor guide is [CONTRIBUTING.md](CONTRIBUTING.md); this page is the short version.

- Repository: https://github.com/othex-labs/othex-mesh
- Issues: https://github.com/othex-labs/othex-mesh/issues
- Discussions: https://github.com/othex-labs/othex-mesh/discussions
- CI: the All Quality and CodeQL workflows in [.github/workflows](.github/workflows) check the code. All Quality runs on every push and pull request, CodeQL on pull requests to `main`, pushes to `main` and once a week.

## Layout

| Path | What it is |
|---|---|
| `app/` | The FastAPI server: radio connection, packet decoding, database, routers, MQTT and Home Assistant fanout |
| `app/othex/` | Othex features: login, bot, push alerts, network health, meshpic and more |
| `app/migrations/` | Database migrations, numbered, run once per install |
| `frontend/src/` | The React web app; `frontend/src/othex/` holds the Othex pages |
| `othex/` | The radio link (`othex/radio-link/`) and [NOTICE.md](othex/NOTICE.md) |
| `tests/` | pytest suites; `tests/othex/` for Othex features, `tests/e2e/` for Playwright with real radios |
| `docs/` | [INSTALL.md](docs/INSTALL.md), [SETUP.md](docs/SETUP.md), [OTHEX.md](docs/OTHEX.md), [WINDOWS.md](docs/WINDOWS.md) |
| `scripts/` | Quality, build, release and setup scripts |

## Commands

```bash
uv sync --dev
MESHCORE_RADIO_READ_ONLY=true uv run uvicorn app.main:app --reload   # server on :8000, listens only (still takes waiting messages off the radio)
cd frontend && npm ci && npm run dev      # web app with hot reload
```

## Checks

Run before every pull request; CI runs the same ones:

```bash
./scripts/quality/all_quality.sh
```

Or one at a time:

```bash
uv run ruff check app/ tests/
uv run ruff format --check app/ tests/
uv run pyright app/
uv run pytest tests/
cd frontend && npm run lint && npm run format:check && npm run test:run && npm run build
```

`tests/test_doc_links.py` checks that every relative link in the Markdown files resolves.

## Rules

- The radio stays safe: nothing changes a radio's contacts, channels or settings unless the user asked in the UI. Read-only and protected-radio modes keep holding.
- No unprompted radio traffic. The bot only answers someone who asked.
- The pytest and Vitest suites never reach another computer or a real radio (some tests use sockets on `127.0.0.1`); use the fakes. Only the Playwright suite in `tests/e2e/` uses real radios, and it runs only when somebody starts it.
- No secrets or real data in code, tests, docs or screenshots: fictional names, places and keys only.
- Mark a small change to a core file with `# Othex:` or `// Othex:` and a short reason, so it is easy to find.
- Some old names stay on purpose because installs, browsers and other tools already depend on them. Keep them; the list is in [CONTRIBUTING.md](CONTRIBUTING.md#names-that-stay).
- Add a line to [CHANGELOG.md](CHANGELOG.md) for anything a user would notice.
