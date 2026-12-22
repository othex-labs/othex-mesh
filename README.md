<p align="center">
  <img src="frontend/public/favicon.svg" width="112" alt="Othex Mesh logo">
</p>

<h1 align="center">Othex Mesh</h1>

<p align="center">
  An all-in-one MeshCore command center, in your browser.<br>
  Web chat, live maps, network health, several radios in one history, a radio link and an AI bot that answers on air.
</p>

<p align="center">
  <a href="https://github.com/othex-labs/othex-mesh/actions/workflows/all-quality.yml"><img src="https://github.com/othex-labs/othex-mesh/actions/workflows/all-quality.yml/badge.svg" alt="All Quality"></a>
  <a href="https://github.com/othex-labs/othex-mesh/actions/workflows/codeql.yml"><img src="https://github.com/othex-labs/othex-mesh/actions/workflows/codeql.yml/badge.svg" alt="CodeQL"></a>
  <a href="LICENSE.md"><img src="https://img.shields.io/badge/license-MIT-173b41?labelColor=2a2a2e" alt="MIT license"></a>
  <a href="https://github.com/othex-labs/othex-mesh/releases/latest"><img src="https://img.shields.io/github/v/release/othex-labs/othex-mesh?label=latest&color=173b41&labelColor=2a2a2e" alt="Latest release"></a>
</p>

<p align="center">
  <a href="#features-at-a-glance">Features</a> ·
  <a href="#install">Install</a> ·
  <a href="#screenshots">Screenshots</a> ·
  <a href="#the-bot">The bot</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#contributing">Contributing</a> ·
  <a href="#credits">Credits</a>
</p>

<p align="center">
  <img src="docs/screens/chat-channel-1280x720.png" width="640" alt="Othex Mesh channel chat on a desktop">
  <img src="docs/screens/chat-channel-374x827.png" width="163" alt="The same chat on a small screen">
</p>

Othex Mesh is one self-hosted app you open in any browser, on a small screen or a desktop. It brings many open-source mesh projects together into one tool (see [Credits](#credits)), and it is tuned to leave your radio the way you set it up: with protected mode on (the quick start turns it on), it never takes over the radio's own contacts and channels unless you ask.

The full guide is in [docs/OTHEX.md](docs/OTHEX.md).

## Features at a glance

| | |
|---|---|
| Chat | Channels and DMs, replies, `@` names, sounds and alert rules, image links, delete with Undo |
| Maps | A live map with link quality, a node directory and a page per node |
| Network health | Who hears whom, the hops on each message's path, packet feed, visualizer and trace |
| Mesh stats | Hops and routes per node, DM delivery, hops by hour, busiest repeaters, and an alert when a favorite goes quiet |
| Several radios | Any number of radios under your own names, one shared history with "heard by" details, a switcher in the header and controls for each radio |
| Radio safety | Listen-only and protected modes; every on-air action asks first |
| Radio link | Share a USB or Bluetooth companion over TCP, with an allow-list and a read-only filter |
| On-air bot | Answers on the channels and DMs you pick, in one message by default, with limits and quiet hours (ships off) |
| Alerts | Push alerts per device, also from an installed app |
| Sign-in | A hashed password, signed session cookies and login rate limits |
| Home Assistant | Devices, sensors and message events over MQTT ([README_HA.md](README_HA.md)) |
| Runs on | Linux, Raspberry Pi, macOS, Windows and Docker (x86-64 and 64-bit ARM) |

## Install

Pick your system in the [install guide](docs/INSTALL.md):

| Your system | Guide |
|---|---|
| Ubuntu, Debian, Raspberry Pi OS | [docs/INSTALL.md](docs/INSTALL.md#ubuntu-debian-and-raspberry-pi-os) |
| Arch Linux | [docs/INSTALL.md](docs/INSTALL.md#arch-linux) |
| macOS | [docs/INSTALL.md](docs/INSTALL.md#macos) |
| Windows 10 or 11 | [docs/WINDOWS.md](docs/WINDOWS.md) |
| Docker, with the published image `ghcr.io/othex-labs/othex-mesh` | [docs/INSTALL.md](docs/INSTALL.md#docker) |

The install steps were last run from start to finish for 1.1.6, on Ubuntu 24.04, Debian 13, Arch Linux, Windows and Docker.

Each release on the [Releases page](https://github.com/othex-labs/othex-mesh/releases) also has a zip with the web pages already built, for a computer without Node.js. Already at home in a terminal? See the [Quick start](#quick-start).

## What's inside

- Chat. Channels and DMs, replies and an `@` name list, copy buttons, safe links, sounds and per-device alert rules, image links through meshpic.org with metadata stripped first, and deleting your own sent messages from the archive (with Undo). Installs as an app on small screens and desktops alike, with the same sections and chat groups as the wide layout.
- A command center. Network health and a who-hears-whom graph, a live map with link quality, a node directory with a page per node, a hop panel that names each repeater on a message's path, packet feed, visualizer, search and trace.
- Mesh stats. The server keeps its own record of every packet heard and shows it back: median and best hops and route changes per node, a node's likely route to you, DM delivery by route length, hops by hour, which repeaters carry the most, and a toast (or opt-in push) when a favorite goes quiet and comes back. All of it from your own radio; nothing goes on air.
- Several radios, one history. Add extra radios on the Radios page. Messages heard by more than one radio are stored once, with "heard by" details for each. Switch the sending radio in the header, set a default one, and open the controls of each radio.
- Gentle radio modes. Listen-only mode never transmits or changes the radio's settings; it still collects the messages waiting on the radio, which takes them off it. Protected mode lets you send, and leaves the radio's own contacts, channel slots, clock and flood scope alone unless you confirm a change yourself. Every on-air action asks first, and the Radio page puts every companion control behind a confirm, including the radio's auto-add settings (which new nodes it keeps, and whether it replaces the oldest contact when full). The contacts-on-radio count shows what the radio really holds, including contacts it added on its own.
- A radio link. A small bridge (`othex/radio-link/`) that shares a BLE or USB companion over TCP, with its own allow-list and read-only filter. Handy when the radio sits next to a laptop and the server is somewhere else.
- An on-air AI bot (ships off). It answers on the channels and DMs you pick, in one radio message by default, with rate limits, quiet hours, access lists, admin commands and a test console that never transmits. See [The bot](#the-bot).
- Password login. A real sign-in page with a hashed password, signed session cookies, sign-out that revokes the session, login rate limits and cross-site checks.
- A calm dark theme as the default. Other themes are in Settings.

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

#### Images (meshpic)

<p align="center">
  <a href="docs/screens/meshpic-send-1280x720.png"><img src="docs/screens/meshpic-send-1280x720.png" width="640" alt="Send an image"></a>
  <a href="docs/screens/meshpic-send-374x827.png"><img src="docs/screens/meshpic-send-374x827.png" width="163" alt="Send an image on a small screen"></a>
</p>

Send an image: paste an image into the message box. It is cleaned of location and camera details, and the message carries a short meshpic.org link. Previews wait for a tap by default.

| | |
| --- | --- |
| [<img src="docs/screens/meshpic-link-1280x720.png" alt="Link in the message box">](docs/screens/meshpic-link-1280x720.png) | [<img src="docs/screens/meshpic-chat-1280x720.png" alt="Received images">](docs/screens/meshpic-chat-1280x720.png) |
| Link added: the image is already on meshpic.org and its short link goes in at the cursor. The radio message waits until you press Send. | Received images: previews under other people's messages, loaded straight from meshpic.org. |
| [<img src="docs/screens/meshpic-chat-tap-1280x720.png" alt="Tap to load">](docs/screens/meshpic-chat-tap-1280x720.png) | [<img src="docs/screens/meshpic-full-1280x720.png" alt="Full size">](docs/screens/meshpic-full-1280x720.png) |
| Tap to load: by default each preview waits for a tap on "Show image", because loading shows meshpic.org your address. | Full size: tap a preview to see it whole, with an "Open on meshpic.org" link. |

### Command center

| | |
| --- | --- |
| [<img src="docs/screens/network-1280x720.png" alt="Network health">](docs/screens/network-full-1280.png) | <img src="docs/screens/map-1280x720.png" alt="Live map"> |
| Network health: battery, signal and noise, send queue, traffic, who hears whom and diagnostics. Tap for the full page. | Live map: nodes, link quality and packets moving across the mesh. |
| <img src="docs/screens/packets-1280x720.png" alt="Packet feed"> | <img src="docs/screens/visualizer-1280x720.png" alt="Mesh visualizer"> |
| Packet feed: every packet heard, decrypted as soon as you hold the key. | Mesh visualizer: a live graph of nodes and links next to the packet feed. |
| [<img src="docs/screens/nodes-1280x720.png" alt="Nodes">](docs/screens/nodes-full-1280.png) | [<img src="docs/screens/node-detail-1280x720.png" alt="A node's page">](docs/screens/node-detail-full-1280.png) |
| Nodes: every node heard: filter by type, sort by last heard, hops, distance, signal or traffic carried. Tap for the full page. | A node's page: today's packets, path stats and likely route, signal history, location and one-tap actions. Tap for the full page. |
| <img src="docs/screens/trace-1280x720.png" alt="Trace"> | |
| Trace: build a loop of repeaters and trace it back to your radio, hop by hop. | |

### Radios

| | |
| --- | --- |
| [<img src="docs/screens/radio-1280x720.png" alt="Radio controls">](docs/screens/radio-full-1280.png) | [<img src="docs/screens/radios-1280x720.png" alt="Several radios">](docs/screens/radios-full-1280.png) |
| Radio controls: link, frequency, power, battery, noise floor and slots. Every action asks first. Tap for the full page. | Several radios: add more radios to one profile. They share one chat history, and a message heard twice is stored once. Tap for the full page. |
| [<img src="docs/screens/radio-travel-1280x720.png" alt="Controls for another radio">](docs/screens/radio-travel-full-1280.png) | |
| Controls for every radio: switch between them at the top, each under the name you gave it. Tap for the full page. | |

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

### On small screens

| | | |
| --- | --- | --- |
| <img src="docs/screens/chat-channel-374x827.png" alt="Chat on a small screen"> | <img src="docs/screens/map-374x827.png" alt="Map on a small screen"> | <img src="docs/screens/bot-374x827.png" alt="Bot on a small screen"> |
| Chat | Live map | The bot |

More screenshots, at small-screen and desktop size, are in [docs/screens](docs/screens).

## The bot

Turn it on, pick its channels, and anyone on the mesh can type to it. An answer fits one radio message (135 characters by default), with no apologies or refusals. Two things can take more: `help ask`, which lists every ask keyword in two messages (three when long names leave little room), and `ask` when you set its answer length above 155 characters (up to three messages).

- `ping`, `test`, `path`: hops, signal and route. `test` puts it all in one line after the sender's mention, such as `ack | 8 hops, about 40 mi | SNR -4.75 dB | RSSI -112 dBm | 69,84`: hops, rough distance, SNR, RSSI and the repeaters on the way.
- `help`: one message with the commands that are on, then `!games` (when the games are on) and `help ask for extras` (`help <cmd> for more` when ask is off). `help ask` lists every ask keyword in two messages (three in a tight room), `help wx`, `help look`, `help radio`, `help money` and `help misc` give ask examples for each topic, `help games` lists the games, and `help <command>` gives that command's usage, each in one message.
- `weather <place>`: current weather, a city or a US ZIP code.
- `nodes`, `repeaters`, `whois <name>`: from the app's own node table.
- Games, off until you turn them on (one switch on the Bot page). Play money only, every reply one radio message, and every game command starts with `!` so ordinary chat never starts one:
  - `!bj <bet>`: blackjack, then `!bj hit`, `stand` or `double`. Dealer stands on 17, blackjack pays 3:2.
  - `!mines <bet> [1-5]`: minefield on a 4x4 grid with 1 to 5 mines (3 if not given), `!mines <1-16>` digs, `!mines cash` cashes out.
  - `!roulette <bet> <red|black|odd|even|low|high|0-36>`: a European wheel.
  - `!rr <bet> <1-5>`: Russian roulette, more bullets pay more.
  - `!ttt`: tic-tac-toe against the bot, `!ttt <1-9>` moves.
  - `!work` and `!crime` (every 30 minutes), `!bal`, `!top` and `!games`. Admins can `!coins give`, `take` or `reset`.
- `ask <anything>`: answers from what it knows, or searches the web and answers in 135 characters (the length is a setting). Every form works: `ask x`, `ask: x`, `!ask x`, `@[Bot] ask x`, `hey bot ask x`.

Ask keywords are quick lookups, with no AI call:

| Topic | Keywords |
|---|---|
| Weather and sky | `tide`, `sun`, `uv`, `air`, `quake`, `storms`, `kp`, `solar`, `bands` (HF band conditions, day and night), `launch`, `iss` |
| Lookups | `flight AA100`, `call W1AW`, `define <word>`, `wiki <topic>`, `score <US team>` |
| Radio and maps | `meshmap`, `distance A to B`, `los 30 6`, `fresnel 10`, `wavelength 915`, `grid EM80`, `dbm 30` |
| Markets | `crypto`, `metals`, `stock <ticker>`, `market`, `rates`, `oil` |
| Everyday | `time <city>`, `convert 5 mi to km`, `holidays`, `joke` |

A bare keyword that needs more, such as `ask flight`, answers with a one-line example. Math, unit conversions, time zones, dates, moon phases, coin flips and dice are worked out on the server too. Anything else goes to the AI, which looks things up first (web search, news, sports scores, prices, Wikipedia) and answers in one line.

The AI part needs an OpenAI-compatible chat completions endpoint. No key ships with Othex Mesh. Put your key in a file outside the checkout (mode 600) and set `MESHCORE_OTHEX_BOT_KEY_FILE=/path/to/that/file`. Keyword lookups use a fixed list of public services; when the AI searches the web it may also open the public pages it finds. The radio's position is rounded before any of them sees it.

Every question the AI answers goes to the AI service you set up, with what the server looked up for it and, for a short follow-up, the question and answer before it. A question about the mesh is any that says "on the mesh", "in our mesh" and the like, and any that asks who a name is (not behind another question, as in "bucs score, and who is QB1"), when a node was last heard or seen, or how many nodes or repeaters there are, which are the busiest or the newest, or which were heard lately. For such a question, what was looked up includes names of nodes, the first 12 characters of their public keys, and when and how far away they were heard. The server searches the web for no such question, with one exception: "who is" and a name that no node here has and that does not look like a radio's name (unless the question says "on the mesh"). Whether a name looks like a radio's is a guess: digits, symbols or one short word in capitals. A plain question for the time or date looks nothing up. Prices and sports scores go to the services for them first, and a question about current events also goes to a news search. Any other question is searched on the web as it is, also one that mentions a node in other words.

The bot ships off, and stays off until all of these are true:

1. `MESHCORE_DISABLE_BOTS` is not set.
2. Listen-only mode is off (`MESHCORE_RADIO_READ_ONLY=false`).
3. On the Bot page, at least one channel or DM is enabled and the master switch is on. (Your own other radios are the exception: once the master switch is on, the bot answers their direct messages even with every channel and DM off. In a channel they need that channel enabled, like everyone else.)

## Quick start

Step-by-step guides for Ubuntu/Debian, Arch, macOS, Windows and Docker are in [docs/INSTALL.md](docs/INSTALL.md). The short version, for people at home in a terminal:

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

More setup (finding your serial port, every environment variable, HTTPS, Home Assistant) is in [docs/SETUP.md](docs/SETUP.md), [README_ADVANCED.md](README_ADVANCED.md) and [README_HA.md](README_HA.md).

## A USB or BLE companion through the radio link

The radio link is one Python file, `othex/radio-link/othex_radio_link.py`. It talks to the radio over BLE (needs `pip install bleak`) or USB serial, and serves it over TCP to the Othex Mesh server. By default it is read-only, listens on the Tailscale interface and accepts only the clients on its `allow` list (`127.0.0.1` to start).

- Radio on the same Linux host (USB): copy `othex/radio-link/systemd/usb.example.json` to `~/.config/othex-mesh/radio-link.json`, set `serial_port`, and install the user unit `othex-radio-link.service`. Then point the server at `MESHCORE_TCP_HOST=127.0.0.1` and `MESHCORE_TCP_PORT=5051`.
- Radio paired to a Windows computer (BLE): copy the radio-link folder and `windows/` to that computer, set `ble_address` in `config.json`, add the server's Tailscale IP to `allow`, run `install.ps1`, then pair once with `pair.ps1`. Point the server at that computer's Tailscale IP, port 5050.

Either one can also be added as an extra radio on the Radios page. Details are in the guide's [Radio link](docs/OTHEX.md#radio-link-othex-radio-link) section.

## Contributing

Bug reports, ideas, docs, tests and code are all welcome. Start with an issue or a discussion, then read [CONTRIBUTING.md](CONTRIBUTING.md). Security problems go through Security > Report a vulnerability ([SECURITY.md](SECURITY.md)).

## Credits

Othex Mesh started from [RemoteTerm for MeshCore](https://github.com/jkingsman/Remote-Terminal-for-MeshCore) by Jack Kingsman (MIT), and would not exist without these open-source projects. Thank you to everyone who built them.

| Project | License |
|---|---|
| [MeshCore](https://github.com/meshcore-dev/MeshCore) | MIT |
| [MeshCore Open](https://github.com/zjs81/meshcore-open) | MIT |
| [meshcore-bot](https://github.com/agessaman/meshcore-bot) | MIT |
| [meshcore_py](https://github.com/fdlamotte/meshcore_py) | MIT |
| [MESHTop](https://github.com/HamRadioDude/MESHTop) | MIT (code), SIL OFL (emoji) |
| [RemoteTerm for MeshCore](https://github.com/jkingsman/Remote-Terminal-for-MeshCore) by Jack Kingsman | MIT |
| [Florida mesh analyzer](https://analyzer.mc.flmesh.us) | Public service |
| [meshpic.org](https://meshpic.org) | Public service |
| [Leaflet](https://leafletjs.com), [OpenStreetMap](https://www.openstreetmap.org), OpenTopoMap, Esri | Per provider |

The bot's lookups use public, keyless APIs: DuckDuckGo, Google News, ESPN, Yahoo Finance, CoinGecko, gold-api.com and Wikipedia, and for the ask keywords NOAA Tides and Currents, NOAA SWPC, the National Hurricane Center, Open-Meteo, zippopotam.us, USGS, hamqsl.com, Launch Library 2, wheretheiss.at, adsb.lol, callook.info and dictionaryapi.dev. Every source is listed in [othex/NOTICE.md](othex/NOTICE.md) and on the app's Credits page.

## License

MIT (see [LICENSE.md](LICENSE.md)). The original copyright notices of the projects above are kept. Othex Mesh is an independent project, not affiliated with or endorsed by any of the projects above.

---

Brought to the mesh community by ⚡️Zany. Made by [Othex Corp](https://othexcorp.com).
