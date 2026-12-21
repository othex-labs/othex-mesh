# Changelog

## [1.1.7] - 2026-12-21

- Your channel messages show how often the mesh analyzer saw them: "2 echoes · mesh 33", or "mesh 33" when no echo came back here but the mesh heard it. Tap "mesh 33" to open the analyzer's page for the message in a new tab.
- The analyzer is asked about 10 s and 60 s after each channel message this server sends (bot replies included), for that message's packet hash only, read-only; nothing from the radio is sent anywhere. The analyzer sees the hash and this server's IP address. At most 3 lookups run at once. Answers are kept in the app's database.
- A new server-wide switch, Settings > Mesh analyzer > Analyzer lookups, turns this on. It ships off. Turning it off cancels every lookup still waiting (turning it on again does not bring them back), and "mesh N" no longer shows anywhere. Every open page follows the switch at once, even when it was changed on another page or while the connection was down. A deleted message is never looked up.
- A count never goes down: a later "not found" for the same packet keeps the count already seen.
- A message nobody echoed back still gets its packet hash: it is rebuilt from the channel key, the time and the text, the same hash the radio's own packet has. The hop panel's analyzer link works for these messages too.
- With lookups on, Resend is offered only when neither an echo nor the analyzer heard the message after the last check, and the automatic resend waits for the first check (about 10 s) and skips a message the mesh already heard. With lookups off, both work as before.
- Message status: with no echo, it shows the analyzer's count and a link to its page. Once the mesh heard a message, only Resend as new is offered, with a note that everyone who got the first copy sees a duplicate; the server refuses an exact-copy Resend of it too (409).
- Resend puts the very same packet on air only from the radio that sent it, under the same name. After a rename or with another radio connected it is refused (use Resend as new), and the automatic resend skips the message. Resend as new stores the text under the radio's current name. The name a message went out under is the one stored with it (every message sent since 1.1.6 records it), never read from the text, so "Harbor: meeting at 9" written on a radio with no name stays the whole text.
- The analyzer's "not found" answer now counts as not found rather than as the analyzer being unavailable.
- Mines: the in-game prompts say `!mines <1-16>`, the same as the help.

## [1.1.6] - 2026-12-21

- `help` ends with `help ask for extras` when ask is on.
- `help ask` lists every ask keyword in two messages; a short room gets a third message rather than losing a keyword.
- `help wx`, `help look`, `help radio`, `help money` and `help misc`: one message each of ask examples that need no AI call.
- With ask off, `help wx` is still the weather usage and `help money` the `!bal` usage.
- `ask bands` (also `band`, `band conditions`, `conditions`, `propagation`) gives the HF band conditions, day and night. `ask band tonight` and `ask band price` still go to the AI.
- A bare keyword that needs more (`ask flight`, `ask grid`, `ask dbm`, `ask convert` and the rest) answers with a one-line example, no AI call.
- `ask define life` is a definition; `ask meaning of life` still goes to the AI.
- The bot answers who made it and whether it is an AI, from the operator name.
- The help page says `score <US team>`: other teams go to the AI, which can search.
- Bot replies stay within 155 bytes per radio message so repeaters pass them on.
- `test` replies say just `ack`; the mention in front already names the sender, which leaves more room for the route.
- The ask examples page starts with help on the air and lists every `help ask` keyword in the same order, each with an example that answers without the AI (a test keeps it that way).
- Contacts on radio counts the contacts the radio holds, including ones it adds on its own, and drops one it replaces when full.
- Radio page: the radio's auto-add settings, including replace the oldest contact when full.
- The small-screen menu matches the wide sidebar: Sections on top, chats grouped by Favorites, Channels, Contacts, Repeaters, Room Servers and Tools, plus the status, Settings and theme switch the narrow header leaves out.
- Runs on Windows 10 and 11 with USB (COM ports), Wi-Fi and Bluetooth radios; a [Windows guide](docs/WINDOWS.md) walks through it, and CI tests on Windows too.
- An [install guide](docs/INSTALL.md) for Ubuntu, Debian, Raspberry Pi OS, Arch, macOS, Windows and Docker, with start at boot, updates and backups. With HTTPS on, the Docker setup script serves on port 8444.
- Each release publishes a container image, `ghcr.io/othex-labs/othex-mesh` for x86-64 and 64-bit ARM, and a zip with the web pages already built, for installs without Node.js ([install guide](docs/INSTALL.md)).
- New README front page, issue forms, the full Code of Conduct and a social preview image.
- Review fixes: every one of the 34 `help ask` keywords typed bare skips the AI; web results count as DuckDuckGo only on duckduckgo.com itself; the control-character clean-up uses explicit ranges.
- Contacts on radio: only the radio's "not found" answer uncounts a contact; a check that times out or fails leaves the count alone.
- Radio page auto-add: the "replace the oldest" note shows only when the server allows it, a save checks it is still the same radio, and a failed read keeps Save off.
- Docker: the image builds again; password login is on from the first start; the generated `docker-compose.yml` is readable only by you; the guide covers TCP radios and that Docker listens on every address.
- Install guides: env file comments go on their own lines (systemd keeps an inline comment as part of the value), and `set-password` is given the password file. The Windows guide uses the selector event loop (needed for MQTT), starts Othex Mesh before sign-in as your own user, and pairs Bluetooth radios with the radio link's pairing helper.
- Small screens: Nodes keeps two-line rows below 1024 px, the map legend sits clear of the zoom buttons, and the header shows the radio name from 768 px.
- Tests: a repeater test no longer leaves the radio lock behind for the next test, and a timing test allows for the Windows clock tick.

## [1.1.5] - 2026-12-20

- `help` is one message: the commands, then `!games` and `help <cmd> for more`. `help ask` explains ask and its keywords, `help games` lists the games.
- A first-contact welcome still shows the intro (when it fits one message) and the commands.
- Replies no longer start with the bot name: the `bot:` mark in front is enough.
- `path` stays one radio message: a long route leaves out hops from the middle.

## [1.1.4] - 2026-12-20

- Bot games, off until you turn them on (one switch): blackjack, minefield, roulette, Russian roulette and tic-tac-toe for play coins, plus `!work`, `!crime`, `!bal` and `!top`.
- Every game command starts with `!`, every reply is one radio message, and nothing is sent unless someone plays.
- Coins and games are kept per wallet: by name on a channel, by key in a DM; a game left for 15 minutes ends and its bet comes back.
- A bet is saved only when its reply goes out; balances stop at 1,000,000,000,000 coins.
- Admins can give, take or reset coins by DM with `!coins`.
- `help` adds one message listing the games when they are on; `help games` sends just that one. `help ask` is one message.
- Every `help` message is at most 135 characters.
- `help` stays one radio message: a long intro is left out when it does not fit.
- `test` and `ping` with zero hops read "direct, 0 hops".
- `test` leaves out an RSSI of 0 (the radio did not measure it).

## [1.1.3] - 2026-12-20

- Ask keywords: one quick lookup each, no AI call. Tides, sun, UV, air quality, earthquakes, tropical storms, Kp and band conditions, launches, the ISS, flights, US callsigns, definitions, Wikipedia, sports scores, a mesh map, distances, line of sight, Fresnel zones, wavelengths, grid squares, crypto, metals, stocks, the market, rates, oil, time, conversions, holidays and jokes.
- `test` answers in one line: hops, a rough distance, SNR, RSSI and the route.
- `help` now sends three messages: the commands, how `ask` works, and the ask keywords. `help ask` sends the last two.
- Open for contributors: contributing guide, pull request and issue templates, security policy, code of conduct.
- Every quality check is green (type fixes, a test-only window error).
- New screenshots of every section.

## [1.1.2] - 2026-12-20

- Direct answers worked out on the server, with no AI call: math, unit conversions, times and dates, true moon phases, jokes, the magic 8-ball, prices and market quotes.

## [1.1.1] - 2026-12-20

- Live web lookups for `ask`: web search, news, sports scores, prices and Wikipedia.
- Every natural ask form works; who-is questions; `ask temp` with a ZIP code is the weather.
- Bot reply loops fixed; reply polish.

## [1.1] - 2026-12-20

- First public release: password login, the command center (network health, map, nodes, hop panel, radio controls), several radios in one history, the radio link, the on-air bot with its command center and test console, meshpic.org image links, per-device alerts and the calm dark theme.
