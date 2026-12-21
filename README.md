<p align="center">
  <img src="frontend/public/favicon.svg" width="112" alt="Othex Mesh logo">
</p>

<h1 align="center">Othex Mesh</h1>

<p align="center">
  An all-in-one MeshCore command center.<br>
  Web chat, live maps, network health, several radios in one history, a radio link and an AI bot that answers on air.
</p>

<p align="center">
  <a href="https://github.com/othex-labs/othex-mesh/actions/workflows/all-quality.yml"><img src="https://github.com/othex-labs/othex-mesh/actions/workflows/all-quality.yml/badge.svg" alt="Quality checks"></a>
  <a href="LICENSE.md"><img src="https://img.shields.io/badge/license-MIT-2b8a8f" alt="MIT license"></a>
  <img src="https://img.shields.io/badge/version-1.1.3-2b8a8f" alt="Version 1.1.3">
  <img src="https://img.shields.io/badge/python-3.11%2B-2b8a8f" alt="Python 3.11 or newer">
  <img src="https://img.shields.io/badge/MeshCore-companion-2b8a8f" alt="For MeshCore companion radios">
</p>

<p align="center">
  <a href="#whats-inside">What's inside</a> ·
  <a href="#screenshots">Screenshots</a> ·
  <a href="#the-bot">The bot</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#contributing">Contributing</a> ·
  <a href="#credits">Credits</a>
</p>

<p align="center">
  <img src="docs/screens/chat-channel-1280x720.png" width="860" alt="Othex Mesh channel chat">
</p>

Othex Mesh is one self-hosted app you open from your phone or laptop. It brings many open-source mesh projects together into one tool (see [Credits](#credits)), and it is tuned to leave your radio the way you set it up: with protected mode on (the quick start turns it on), it never takes over the radio's own contacts and channels unless you ask.

The full guide is in [docs/OTHEX.md](docs/OTHEX.md).

## What's inside

- **Chat.** Channels and DMs, replies and an `@` name list, copy buttons, safe links, sounds and per-device alert rules, image links through meshpic.org with metadata stripped first, and deleting your own sent messages from the archive (with Undo). Installs as an app on your phone.
- **A command center.** Network health and a who-hears-whom graph, a live map with link quality, a node directory with a page per node, a hop panel that names each repeater on a message's path, packet feed, visualizer, search and trace.
- **Several radios, one history.** Add extra radios on the Radios page. Messages heard by more than one radio are stored once, with "heard by" details for each.
- **Gentle radio modes.** Listen-only mode never transmits or changes the radio. Protected mode lets you send while leaving the radio's own contacts, channel slots, clock and flood scope alone. Every on-air action asks first, and the Radio page puts every companion control behind a confirm.
- **A radio link.** A small bridge (`othex/radio-link/`) that shares a BLE or USB companion over TCP, with its own allow-list and read-only filter. Handy when the radio sits next to a laptop and the server is somewhere else.
- **An on-air AI bot** (ships off). It answers on the channels and DMs you pick, in one radio message, with rate limits, quiet hours, access lists, admin commands and a test console that never transmits. See [The bot](#the-bot).
- **Password login.** A real sign-in page with a hashed password, signed session cookies, sign-out that revokes the session, login rate limits and cross-site checks.
- **A calm dark theme** as the default. Other themes are in Settings.

## Screenshots

Every page, from a fake radio with fictional nodes. Pictures marked "tap for the full page" open the whole page, top to bottom.

### Chat

| | |
| --- | --- |
| <img src="docs/screens/login-1280x720.png" alt="Sign in"> | <img src="docs/screens/chat-channel-1280x720.png" alt="Channel chat"> |
| Sign in: a real login page: hashed password, signed session cookie, rate limits. | Channel chat: replies, an @ name list, copy buttons and the hops and signal for each message. |
| <img src="docs/screens/chat-dm-1280x720.png" alt="Direct messages"> | <img src="docs/screens/search-1280x720.png" alt="Message search"> |
| Direct messages: private chats, with the route each message took. | Message search: search every channel and DM at once. |
| <img src="docs/screens/channel-finder-1280x720.png" alt="Channel Finder"> | <img src="docs/screens/recently-deleted-1280x720.png" alt="Recently deleted"> |
| Channel Finder: works out the names of hashtag channels you hear but can't read yet. | Recently deleted: your own sent messages, removed from the archive, with Undo. |

### Command center

| | |
| --- | --- |
| [<img src="docs/screens/network-1280x720.png" alt="Network health">](docs/screens/network-full-1280.png) | <img src="docs/screens/map-1280x720.png" alt="Live map"> |
| Network health: battery, signal and noise, send queue, traffic, who hears whom and diagnostics. Tap for the full page. | Live map: nodes, link quality and packets moving across the mesh. |
| <img src="docs/screens/packets-1280x720.png" alt="Packet feed"> | <img src="docs/screens/visualizer-1280x720.png" alt="Mesh visualizer"> |
| Packet feed: every packet heard, decrypted as soon as you hold the key. | Mesh visualizer: a live graph of nodes and links next to the packet feed. |
| [<img src="docs/screens/nodes-1280x720.png" alt="Nodes">](docs/screens/nodes-full-1280.png) | [<img src="docs/screens/node-detail-1280x720.png" alt="A node's page">](docs/screens/node-detail-full-1280.png) |
| Nodes: every node heard: filter by type, sort by last heard, hops, distance and signal. Tap for the full page. | A node's page: last heard, signal history, hops, distance, location and one-tap actions. Tap for the full page. |
| <img src="docs/screens/trace-1280x720.png" alt="Trace"> | |
| Trace: build a loop of repeaters and trace it back to your radio, hop by hop. | |

### Radios

| | |
| --- | --- |
| [<img src="docs/screens/radio-1280x720.png" alt="Radio controls">](docs/screens/radio-full-1280.png) | [<img src="docs/screens/radios-1280x720.png" alt="Several radios">](docs/screens/radios-full-1280.png) |
| Radio controls: link, frequency, power, battery, noise floor and slots. Every action asks first. Tap for the full page. | Several radios: add more radios to one profile. They share one chat history, and a message heard twice is stored once. Tap for the full page. |

### The bot

| | |
| --- | --- |
| <img src="docs/screens/bot-1280x720.png" alt="Bot command center"> | <img src="docs/screens/bot-rules-1280x720.png" alt="Rules"> |
| Bot command center: what the bot is doing right now, today's answers, its checks and the master switch. | Rules: which channels and DMs it answers, and which commands are on. |
| <img src="docs/screens/bot-access-1280x720.png" alt="Access"> | <img src="docs/screens/bot-limits-1280x720.png" alt="Limits"> |
| Access: allowed senders, admins, bans and a private bot channel. | Limits: gaps between replies (overall, per person, per channel), send pacing and daily AI caps. |
| <img src="docs/screens/bot-quiet-hours-1280x720.png" alt="Quiet hours"> | <img src="docs/screens/bot-llm-1280x720.png" alt="AI settings"> |
| Quiet hours: hours when the bot stays quiet. Admins can still reach it by direct message. | AI settings: model, answer length, token limit and timeout. The key stays in a file on the server and never shows. |
| <img src="docs/screens/bot-help-1280x720.png" alt="Test console"> | <img src="docs/screens/bot-activity-1280x720.png" alt="Activity"> |
| Test console: try any command and see the exact reply. Nothing is sent on air. | Activity: every question and answer, with the reason when it stayed quiet. |

### Settings

| | |
| --- | --- |
| [<img src="docs/screens/settings-radio-1280x720.png" alt="Radio">](docs/screens/settings-radio-full-1280.png) | [<img src="docs/screens/settings-sounds-1280x720.png" alt="Sounds and alerts">](docs/screens/settings-sounds-full-1280.png) |
| Radio: the connection to your radio, and a shortcut to the radio controls. Tap for the full page. | Sounds and alerts: sounds, push alerts and per-device alert rules. Tap for the full page. |
| [<img src="docs/screens/settings-images-1280x720.png" alt="Images">](docs/screens/settings-images-full-1280.png) | [<img src="docs/screens/settings-local-1280x720.png" alt="This device">](docs/screens/settings-local-full-1280.png) |
| Images: image links through meshpic.org: previews, and your own uploads with their expiry. Tap for the full page. | This device: color scheme and theme previews, kept on this device. Tap for the full page. |
| [<img src="docs/screens/settings-fanout-1280x720.png" alt="MQTT and automation">](docs/screens/settings-fanout-full-1280.png) | [<img src="docs/screens/settings-radio-app-1280x720.png" alt="Radio-app management">](docs/screens/settings-radio-app-full-1280.png) |
| MQTT and automation: send packets and messages to MQTT, Home Assistant, Apprise and more. Tap for the full page. | Radio-app management: repeater telemetry, contact tracking and which new nodes to keep. Tap for the full page. |
| [<img src="docs/screens/settings-database-1280x720.png" alt="Database">](docs/screens/settings-database-full-1280.png) | [<img src="docs/screens/settings-statistics-1280x720.png" alt="Statistics">](docs/screens/settings-statistics-full-1280.png) |
| Database: size, clean-up of old packets and DM decryption. Tap for the full page. | Statistics: nodes, messages, activity, packets, busiest channels and the noise floor. Tap for the full page. |
| [<img src="docs/screens/settings-about-1280x720.png" alt="About">](docs/screens/settings-about-full-1280.png) | [<img src="docs/screens/credits-1280x720.png" alt="Credits">](docs/screens/credits-full-1280.png) |
| About: version, credits and the license. Tap for the full page. | Credits: the open-source projects and public services Othex Mesh is built on. Tap for the full page. |

### On a phone

| | | |
| --- | --- | --- |
| <img src="docs/screens/chat-channel-374x827.png" alt="Chat on a phone"> | <img src="docs/screens/map-374x827.png" alt="Map on a phone"> | <img src="docs/screens/bot-374x827.png" alt="Bot on a phone"> |
| Chat | Live map | The bot |

More screenshots, at phone and desktop size, are in [docs/screens](docs/screens).

## The bot

Turn it on, pick its channels, and anyone on the mesh can type to it. Every answer fits one radio message (135 characters by default), with no apologies or refusals.

- `ping`, `test`, `path`: hops, signal and route. `test` puts it all in one line: hops, rough distance, SNR, RSSI and the repeaters on the way.
- `help`: the command list. With `ask` turned on it sends three messages: the commands, how `ask` works, and the ask keywords. `help ask` sends just the last two; `help <command>` gives that command's usage. With the games on, one more message lists them (`help games` sends just that one).
- `weather <place>`: current weather, a city or a US ZIP code.
- `nodes`, `repeaters`, `whois <name>`: from the app's own node table.
- Games, off until you turn them on (one switch on the Bot page). Play money only, every reply one radio message, and every game command starts with `!` so ordinary chat never starts one:
  - `!bj <bet>`: blackjack, then `!bj hit`, `stand` or `double`. Dealer stands on 17, blackjack pays 3:2.
  - `!mines <bet> [1-5]`: minefield on a 4x4 grid, `!mines <cell>` digs, `!mines cash` cashes out.
  - `!roulette <bet> <red|black|odd|even|low|high|0-36>`: a European wheel.
  - `!rr <bet> <1-5>`: Russian roulette, more bullets pay more.
  - `!ttt`: tic-tac-toe against the bot, `!ttt <1-9>` moves.
  - `!work` and `!crime` (every 30 minutes), `!bal`, `!top` and `!games`. Admins can `!coins give`, `take` or `reset`.
- `ask <anything>`: answers from what it knows, or searches the web and answers in 135 characters. Every form works: `ask x`, `ask: x`, `!ask x`, `@[Bot] ask x`, `hey bot ask x`.

Ask keywords are one quick lookup each, with no AI call:

| Topic | Keywords |
|---|---|
| Weather and sky | `tide`, `sun`, `uv`, `air`, `quake`, `storms`, `kp`, `solar`, `launch`, `iss` |
| Lookups | `flight AA100`, `call W1AW`, `define <word>`, `wiki <topic>`, `score <team>` |
| Radio and maps | `meshmap`, `distance A to B`, `los 30 6`, `fresnel 10`, `wavelength 915`, `grid EM80` |
| Markets | `crypto`, `metals`, `stock <ticker>`, `market`, `rates`, `oil` |
| Everyday | `time <city>`, `convert 5 mi to km`, `holidays`, `joke` |

Math, unit conversions, time zones, dates, moon phases, coin flips and dice are worked out on the server too. Anything else goes to the AI, which looks things up first (web search, news, sports scores, prices, Wikipedia) and answers in one line.

The AI part needs an OpenAI-compatible chat completions endpoint. No key ships with Othex Mesh. Put your key in a file outside the checkout (mode 600) and set `MESHCORE_OTHEX_BOT_KEY_FILE=/path/to/that/file`. Keyword lookups use a fixed list of public services; when the AI searches the web it may also open the public pages it finds. The radio's position is rounded before any of them sees it.

The bot ships off, and stays off until all of these are true:

1. `MESHCORE_DISABLE_BOTS` is not set.
2. Listen-only mode is off (`MESHCORE_RADIO_READ_ONLY=false`).
3. On the Bot page, at least one channel or DM is enabled and the master switch is on.

## Quick start

You need Python 3.11+, Node.js 20.19+ or 22.12+, and a MeshCore companion radio (USB serial, TCP, or BLE through the radio link).

```bash
git clone https://github.com/othex-labs/othex-mesh.git
cd othex-mesh

# Backend with uv (recommended; it creates .venv)
uv sync
# ...or with a plain venv and pip
python3 -m venv .venv
.venv/bin/python -c "import tomllib; print('\n'.join(tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']))" > requirements.txt
.venv/bin/pip install -r requirements.txt

# Frontend
cd frontend && npm ci && npm run build && cd ..
```

Pick how to reach the radio and how careful to be. Start in listen-only mode:

```bash
export MESHCORE_SERIAL_PORT=/dev/ttyACM0        # or MESHCORE_TCP_HOST / MESHCORE_TCP_PORT
export MESHCORE_RADIO_READ_ONLY=true            # receive only; nothing is sent
export MESHCORE_OTHEX_PROTECT_RADIO=true        # once you allow sending: keep the radio's own lists
export MESHCORE_OTHEX_PASSWORD_FILE=$HOME/.config/othex-mesh/password.hash
export MESHCORE_DISABLE_BOTS=true               # the bot stays off until you want it
```

Set a login password (it prompts twice, or reads one line from stdin):

```bash
.venv/bin/python -m app.othex.auth set-password
```

Run it over HTTPS. Browsers need HTTPS for the login cookie, push alerts and installing the app. Use any certificate you like (Tailscale HTTPS certificates, a reverse proxy, or your own CA):

```bash
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8444 \
  --ssl-certfile server.crt --ssl-keyfile server.key
```

Then open `https://<your-host>:8444`. Keep it on a private network such as Tailscale; it is not meant to face the open internet. Run a single uvicorn worker. The guide's [Deploy](docs/OTHEX.md#deploy) section has an env file and a systemd unit for running it as a service.

To allow sending later, set `MESHCORE_RADIO_READ_ONLY=false` (keep protected mode on) and restart. Take a radio backup first (Radio page > Backup).

More setup (finding your serial port, every environment variable, Windows, HTTPS, Home Assistant) is in [docs/SETUP.md](docs/SETUP.md), [README_ADVANCED.md](README_ADVANCED.md) and [README_HA.md](README_HA.md).

## A USB or BLE companion through the radio link

The radio link is one Python file, `othex/radio-link/othex_radio_link.py`. It talks to the radio over BLE (needs `pip install bleak`) or USB serial, and serves it over TCP to the Othex Mesh server. By default it is read-only, listens on the Tailscale interface and accepts only the clients on its `allow` list (`127.0.0.1` to start).

- **Radio on the same Linux host (USB):** copy `othex/radio-link/systemd/usb.example.json` to `~/.config/othex-mesh/radio-link.json`, set `serial_port`, and install the user unit `othex-radio-link.service`. Then point the server at `MESHCORE_TCP_HOST=127.0.0.1` and `MESHCORE_TCP_PORT=5051`.
- **Radio paired to a Windows computer (BLE):** copy the radio-link folder and `windows/` to that computer, set `ble_address` in `config.json`, add the server's Tailscale IP to `allow`, run `install.ps1`, then pair once with `pair.ps1`. Point the server at that computer's Tailscale IP, port 5050.

Either one can also be added as an extra radio on the Radios page. Details are in the guide's [Radio link](docs/OTHEX.md#radio-link-othex-radio-link) section.

## Contributing

Bug reports, ideas, docs, tests and code are all welcome. Start with an issue or a discussion, then read [CONTRIBUTING.md](CONTRIBUTING.md). Security problems go through Security > Report a vulnerability ([SECURITY.md](SECURITY.md)).

## Credits

Othex Mesh would not exist without these open-source projects. Thank you to everyone who built them.

| Project | License |
|---|---|
| [MeshCore](https://github.com/meshcore-dev/MeshCore) | MIT |
| [MeshCore Open](https://github.com/zjs81/meshcore-open) | MIT |
| [meshcore-bot](https://github.com/agessaman/meshcore-bot) | MIT |
| [meshcore_py](https://github.com/fdlamotte/meshcore_py) | MIT |
| [MESHTop](https://github.com/HamRadioDude/MESHTop) | MIT (code), SIL OFL (emoji) |
| [Remote Terminal for MeshCore](https://github.com/jkingsman/Remote-Terminal-for-MeshCore) | MIT |
| [Florida mesh analyzer](https://analyzer.mc.flmesh.us) | Public service |
| [meshpic.org](https://meshpic.org) | Public service |
| [Leaflet](https://leafletjs.com), [OpenStreetMap](https://www.openstreetmap.org), OpenTopoMap, Esri | Per provider |

The bot's lookups use public, keyless APIs: DuckDuckGo, Google News, ESPN, Yahoo Finance, CoinGecko, gold-api.com and Wikipedia, and for the ask keywords NOAA Tides and Currents, NOAA SWPC, the National Hurricane Center, Open-Meteo, USGS, hamqsl.com, Launch Library 2, wheretheiss.at, adsb.lol, callook.info and dictionaryapi.dev. Every source is listed in [othex/NOTICE.md](othex/NOTICE.md) and on the app's Credits page.

## License

MIT (see [LICENSE.md](LICENSE.md)). The original copyright notices of the projects above are kept. Othex Mesh is an independent project, not affiliated with or endorsed by any of the projects above.

---

Brought to the mesh community by ⚡️Zany. Made by [Othex Corp](https://othexcorp.com).
