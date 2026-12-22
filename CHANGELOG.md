# Changelog

## [1.2.1] - 2026-12-22

- Several radios: a radio switcher in the header (and in the phone's menu), for any number of radios under the names you gave them. The header's status, battery, name and key follow the radio you pick.
- Radio controls work for every radio, not only the main one: advert, channel slots, name, radio parameters, location, telemetry, messaging, auto-add and reboot, with a switcher at the top of the page. Each radio's controls have their own link (`#othex/radio/<id>`).
- Settings > Radio lists every radio with its state and its controls. My radios can rename any radio.
- The radio picked for sending stays picked after a refresh, on that device. A new Default radio setting (Settings > Radio and My radios) is used on every device that has not picked one, also right after it was changed on another device.
- Bot: your own radios can message the bot, by direct message or in a channel where the bot is on. Direct messages from them work also when direct messages to it are off for everyone else.
- Resend unheard channel messages (bot replies included) now tries up to three times within 30 seconds instead of once, and stops as soon as one is heard. A radio that is busy for a moment no longer costs the try.
- An advert you send in Radio controls is checked against the location setting the radio reports at that moment. When the radio does not answer, nothing is sent.
- A radio removed from the profile loses its access to the bot at once, also for a reply that is still waiting.
- The copies of an unheard channel message keep the region the message was sent with. They stop when the setting is switched off (also when it is on again right after), when the radio would send them with another region or path hash size than the message had or did not confirm which one it uses, when the radio reconnects, and 30 seconds after the message.
- Radio controls: a save (the region included), a new private key or a reboot reaches only the radio you confirmed it for. When another one is connected by then, nothing is written.
- A radio in My radios that is moved to another address or port has no access to the bot until the radio there has said who it is. What the radio before could reach no longer counts when the best radio is picked, for the main radio too.
- A setting the radio did not take is reported as not saved, on the main radio too. The same when the radio does not answer while its settings are read back, or does not confirm a new region. Radio controls then ask the radio what it holds instead of showing the values from before.
- When the main radio's link drops, the app connects anew and sets it up again, as it does for the other radios. Before, the link could come back unnoticed, also when another radio answered there.
- A bot that is switched off in the middle of a reply still puts the radio's region back. What waited to be sent stays unsent, also when the bot is on again right after. The same goes for a channel, a command or the greeting that is switched off, from the moment the message came in. A command that came in while it was off stays unanswered, and a question switched off during its lookup is not sent to the AI model.
- The repeats of a direct message that was not acknowledged go out only through the radio that sent it. When another one took its place meanwhile, they stop. They also stop when the acknowledgment comes in while a repeat is being prepared.
- After a save the radio did not confirm, the app asks the radio what it holds before the next save, and before the next channel message, because the radio's name goes out with it. Radio controls lock until the radio answers, and Read again asks at once. An automatic copy waits for a certain region and path hash size, a message with a path hash size of its own for a certain path hash size; a plain first message is still sent.
- Two pages that change the radio parameters at the same time: the second save is refused instead of putting the first one back.
- A reboot confirmed for a radio never connects one whose connection was paused meanwhile.
- Bot: tide times for a ZIP code are given only when its time zone is known.
- Saving a setting on a protected main radio never restarts it because of its clock.
- A frequency change of 1 kHz is written exactly, and seen when two pages change the parameters at the same time.
- The message box says when the radio that will send is still starting, also with a single radio, and the pick on Auto follows a radio as soon as it is ready. A main radio that is starting shows as starting instead of offline.
- A frequency or bandwidth the radio cannot hold exactly (more than three decimals) is refused before anything is written. So is a save with a path hash size on firmware without that setting: before, the rest of it was already saved.
- When another radio takes the main radio's place, everything it hears from its first message on counts when the best radio for a contact is picked.
- Bot: a reply waiting to go out is stopped when the radio got a new name meanwhile that would cut the reply off, or that others cannot tell from the text.
- A channel message too long for the radio that sends it (its name counts too) is refused with a clear message, and the text stays in the box. Before, the radio cut it off. After you rename a radio, the message box counts with the new name at once. On Auto it counts with the radios that can send now, and turns Send off only when the text fits none of your radios.
- A radio's name in My radios cannot be saved empty any more, also not through the API. The same goes for its address.
- A radio renamed on one device: the message box on the others counts the new name right away.
- The battery of every other connected radio is read again too, every five minutes when that radio is free. The main one's is still read every minute.
- The debug support snapshot leaves out the Bluetooth PIN, the public key and the name of the radio in the part before the logs. The logs at its end can still have channel names, channel keys and node names in them, so look them over before you post it. The app no longer writes the text of any message, or the words you search for, to its log (an error in the code of a bot of your own may quote some). A save in Radio controls no longer logs the radio's name and position.
- When an integration (webhook, Apprise, SQS, MQTT, map upload) or a push alert fails, its status and the log say what kind of error it was, and the server where that is known, never the full address, a header or what the server sent back. Those can hold a password or a token, and the debug support snapshot shows both. An Apprise address that is not valid is named by its number in the list. At DEBUG only the app's own messages get more detailed: the libraries behind them no longer log whole requests, and a browser that connects no longer leaves its sign-in in the log.
- After a new private key is set, the app asks the radio who it is now and goes by that right away. It says that the key was changed only when the radio reports the new one. A key of the wrong length is refused before the radio is asked.
- Radio controls show the radio's new public key right after it was replaced, also when the radio did not confirm it. Other open pages read it again when they are told of it.
- Saving a radio in My radios that was just removed on another page says so. Before, it was a server error. Two pages that save the same radio at once no longer undo each other's change.
- Certificates, keys and database copies made with the commands in the docs are ignored by Git and kept out of the Docker build, and so are the log, status and own settings of a radio link.
- Switching on the automatic copies of unheard channel messages counts from the next message, not for one that is already on air.
- Docs: going back from the password login to basic auth names the two settings that need to be there first. Without them the server has no login.
- What a radio sends in the moment it connects, before the app has finished subscribing to it, is no longer lost (up to the latest 500 of the events the app stores).
- An open chat on Auto shows another sending radio as soon as a better way to that contact is known, and asks again every half minute which radio that is.
- The radio's private key read while its connection was being paused is forgotten too. A radio that takes its place and does not give its key never runs with the key of the one before.
- A main radio whose USB port was found by itself (no `MESHCORE_SERIAL_PORT`): that port cannot be used for another radio at the same time, and the search leaves the ports of the other radios in My radios alone. The names of a port under `/dev/serial/by-id` count as that port.
- When another main radio is connected, its battery and last packet are its own from the start, not the ones of the radio before.
- Docker: the session for pictures shared through meshpic.org is kept in the data folder, so an update no longer loses it. docs/INSTALL.md (Update with Docker) has the one step to take the present one along.
- Docs: the HTTPS example in README_ADVANCED.md opens the app on this computer only, and to the network with a login.
- A resend as new goes out only from the radio that sent the message first, checked right before it is sent. This holds with a single radio too, when another one took its place.
- Nothing is sent to a radio before its start-up is through: a reboot, an advert, a new private key, a region and the settings of every radio included, also when it connects anew while a request waits for it. The repeats of a direct message wait for the start-up without losing a try. Messages waiting on the radio are read only by the start-up itself, also when it is tried again.
- A private key that is no usable key is refused before anything is asked of the radio, and the app keeps the key it holds.
- A direct message over 156 bytes is refused with a clear message, and the text stays in the box. Before, the end of it could get lost on the way.
- The message box does not send a text over the limit any more: Send is off and says why. Spaces around the text are not counted, because they are not sent.
- Contacts deleted together while the radio is starting: the request is refused and nothing is deleted. Before, they went from the app only, and the radio brought them back.
- `GET /api/radio/private-key` (off by default) is refused while the radio is starting, when the key could still be the one of the radio before it, and its answer is never cached.
- A radio without a name counts as that in the message box, not with the main radio's name.
- Settings: "Back to Chat" works right after a dialog was closed too.
- The optional login (`MESHCORE_BASIC_AUTH_…`) works with letters outside plain English in the name or the password.
- The message box counts a channel message against the full 160 bytes (your radio's name included), the same limit the server uses.
- Radio controls say "Reboot requested" after a reboot command: a radio does not confirm that it restarts.
- The service installer (`scripts/setup/install_service.sh`) asks who may open the app and by default allows only this computer. When other computers may open it, it offers a login, and warns when you go on without one. Running it again asks this too: choose the network there to keep an installation that other computers use. The login and a Bluetooth PIN are now kept in a file that only root can read, no longer in the service file; run the installer again to change an older installation over. An installer that is stopped halfway leaves the service with the login it had.
- A login name with a colon (`:`) is refused by the service installer and at the start of the app: no browser could ever sign in with it. A wrong setting that stops the app is logged without the values, so no password gets into the log.
- The Docker setup script no longer asks for a Basic Auth login that the password login replaces, and without a certificate it names the address where signing in works (localhost, or an SSH tunnel to it).
- The service installer checks for the Node.js that building the web pages really needs (20.19+ or 22.12+).
- Several installations on one host under different paths each keep their own radio pick.
- Container image: starting the app no longer checks or installs packages.
- On narrow screens the "heard by" line no longer covers the hops button above it.
- Bot: weather and the other place questions know the US ZIP codes that Open-Meteo has no place for; those are looked up at zippopotam.us.
- Repeater list: a favorite with its own quiet time is now marked quiet by that time there too, like everywhere else.
- Messages kept aside because their channel is not certain are kept 90 days, at most the newest 1000; the hourly cleanup removes the rest.
- Message delivery for one contact is found by an index instead of reading every row.
- Bot: when it is switched off (or the command, or the channel) while an `ask` or a weather question is being looked up, no further site is asked, and nothing more is sent, also when it is switched off halfway through a connection: one that is just being opened is closed again, unused. Nothing more is written to the radio either, except to put its own region and path size back. An answer of the model that then does not go out does not use up the daily limits, and the next question does not refer to it. The tokens stay counted, also those of a question that is stopped between two requests to the AI service. A bet comes back too when its reply was still waiting for the radio and is not sent. A bet also comes back when its reply cannot go out because the radio is not connected or still starting. An `ask` or a weather question first waits up to 30 seconds for such a radio; when it still cannot send, no site or AI service is asked, and neither the daily limits nor the time between replies count it. When the answer is already made and then cannot go out, because the radio was lost meanwhile or refused the channel's region, the question still counts: the sites and the AI service were asked. Any other reply that fails while the radio is only being prepared (it does not say its name, or refuses the region) counts as not sent. When two waiting replies are given back, the time between replies no longer counts from one that never went out.
- Bot: its replies leave the channel slots alone that messages still waiting in the radio belong to, also with `MESHCORE_SKIP_POST_CONNECT_SYNC`, as your own messages already did.
- Bot: on a protected radio without any channel, a command in a channel is refused before a site or AI service is asked, and the Bot page says that the channel is not on the radio. When its channels were not read yet, they are read first.
- Bot: a node is found by its name also when that begins with "Node" or "Repeater" ("who is Repeater Hill"), or is typed without its accents, or without the emoji or symbols before and after it. In `ask`, "when did we last hear Gold-7?" is understood like "when was Gold-7 last heard?". So is "when was the last time we heard Gold-7?". Such questions are answered from what your radio heard, never with a web search, whatever they ask for. A node may have a name like a word of the question ("Last", "Here"), and when nodes with different names fit, the answer has at least one of each, and otherwise up to three.
- A route or an acknowledgement that comes in while the app is still reading the radio's key at the start is kept until the key is there. Before, it was lost.
- The 30 seconds for automatic copies of an unheard channel message count from the moment it was sent, also when the same text was sent twice in a second or the radio took long to get ready.
- Looking for the main radio on the serial ports: a port where no radio answers in time is closed again. Before, it could stay open.
- A channel message with a region of its own: when the radio refused that same region at the connect, the app sets it before the message goes out, or says that it could not. Before, the message went out without it.
- Bot: whether a question about a node may be searched on the web no longer depends on the text of the answer, so a node with an odd name cannot cause a search. The words around a name made of marks ("who is node ! here") are not taken for a node. Unknown names stay on the mesh also with an underscore, at the end of a long question, or in capitals, whatever quotes, places or times are around them. So does every question that says "on the mesh", "in our mesh" and the like, wherever that stands; "is Hill on the mesh?" finds the node Hill, and `ask wiki` or `ask weather` with such words asks no site either. A node your radio knows is found with other words behind its name ("who is Hill right now", "who is Hill at the harbor", "who is Hill with the big antenna"), unless they go on with a name ("Taylor Swift") or ask for someone else ("who is Miami playing"). A greeting changes nothing any more: "Hey, who is Hill?", "tell me who is Hill" and "Right now, who is Hill?" are handled like "who is Hill?", so they look for a node called Hill first, and a name with a digit, comma or symbol in it is not searched on the web.
- A message for a radio that is switched off, picked or as the Default radio, says that it is switched off. Before, it said that there is no such radio. Resend says so too; before, it said that the radio is no longer in the profile. A main radio that is connected but not ready yet is "still starting", no longer "offline", also when Auto finds no other radio.
- A direct message or bot reply that waited for its radio takes the route that this radio has for the contact when it goes out. Before, it could take the route of the radio that was connected when it was written.
- Radio controls: a setting that the radio leaves out of its answer is no longer called confirmed.
- A serial port is closed also when the app is stopped in the middle of a disconnect, or when its driver does not get the last bytes out.
- Container image: `:latest` and the minor versions such as `:1.2` always point at the newest release, also when an older one is published again.
- Bot: a question about a node whose name contains a price or team word ("when was Gold-7 last heard") is answered from the mesh and no longer searched on the web.
- Tests: every key, name and packet in them is made up. The Python tests use a new temporary database and no radio, serial port, Bluetooth or other computer, whatever the environment says. The browser tests make a new database for every run, whatever the environment says, check that the server really uses it, and start only with a test radio you name in capitals (other spellings of the settings do not reach the server). The partner-radio test needs a second one named too.
- Docs: the README and docs/OTHEX.md now say what an `ask` sends to the AI service you set up: the question and what was looked up for it, also for a question about the mesh.
- Security updates of the server's and the build's libraries.

## [1.2.0] - 2026-12-21

- Mesh stats: the server keeps its own record of every packet the radios hear (sender, hops, path, repeaters, SNR, RSSI), written in small batches so the radio never waits. Paths already stored with messages are copied in once.
- Hop counts use the packet's own hash size. A 2-hop path with 2-byte hashes no longer shows as 4 hops.
- Direct messages: how many of ours were acknowledged, how fast, and after how many tries, by route length.
- Finished days are summed up within the hour after midnight (and caught up on start); today is counted live. Raw records are kept 30 days (a setting, 1 to 180), daily sums 400 days and message delivery a year, pruned hourly and listed in the database preview.
- New read-only views: node stats, hops per hour, message delivery, repeater activity, the watch list, a node's likely route to us, and a diagnostics snapshot that is safe to share (short keys, no positions or message text). The signal history adds advert sightings and RSSI over 7 and 30 days.
- Favorites are the watch list. A favorite that goes quiet (silent for three times its usual gap and at least 2 hours, or its own quiet time) and comes back shows a toast on open pages and, on devices that opt in, a push alert. Nothing goes quiet while the radio hears nobody at all. Days not summed up yet (just after midnight, or after the server was stopped for a while) still count.
- Analyzer lookups: the hop panel, node pages and analyzer search follow the Analyzer lookups switch too. While it is off nothing is asked, the hop panel says lookups are off, and no analyzer link is shown.
- Stats on screen. Network gets Packets/min and Nodes known tiles, a DM delivery section (by route length and by day) and Hops by hour. A node's page shows today's packets and who heard it, path stats (median, best and worst hops, route changes), its likely route to us, signal, and a quiet alert setting for favorites. The Nodes list can sort by "Carries most traffic", shows relay counts and marks quiet nodes. Settings > Statistics sets how long raw records are kept and shows a diagnostics snapshot with Copy.
- In chat: echo and hop chips show the best SNR heard, "Heard by" opens the list of radios on phones too, and favorite chats show today's packets from the watch list. Settings > Sounds and alerts adds a per-device switch for favorites going quiet or coming back.
- Map: one header row, compact controls, larger marker taps, View node and Open chat in the popup, and "Color by signal" (good at 5 dB or more, poor below -5 dB, the same bands everywhere, also on the small neighbor maps).
- Packets: stats and filters open by default only on roomy screens, three-line rows on narrow phones, on short screens the filters scroll in their own box and the stats take the feed's place, a plain "Since" summary, and packet details link to the node, its chat and (with lookups on) the packet's page on the mesh analyzer, using the same packet hash as the server.
- One name for each place everywhere (Packets, Map, Mesh visualizer, Trace, Find path, Favorite chat, Favorite node), and the phone's More sheet carries the same Tools as the sidebar, with Recently deleted. More uses short names (Controls, Radios, Visualizer, Search, Finder, Deleted) so nothing is cut off on narrow phones.
- Phones and small screens: short landscape screens use the phone layout, the menu has a close button, Settings has a back arrow and the same section order as on the computer, status words show on phones and open Network, and the More sheet keeps its spacing above the home bar.
- Look: no bold or divider lines in the touched screens, 44 px touch targets for main controls, stat tiles never cut a value, long node names wrap to two lines, a calmer selected chat row, and a wider sidebar on big screens.
- Radio and tools: Maximum hops chips, the auto-add type note said once, long radio names wrap, the bot switch sits beside "Right now", jump chips follow the open section, trace and visualizer controls at 44 px (trace hop buttons move to their own line on narrow phones), the repeater dashboard says just "On" for notifications on phones, and View node in contact info, the repeater dashboard and the visualizer. The hop panel says how many times the analyzer saw a packet ("Seen N times"), not "observers".
- Messages a radio kept while nobody was connected: each one is stored before the next is read, and it goes to the channel its slot held then, also when the link or the server went down in between. When that channel is not certain (for instance on a radio that was moved, whose slot is empty now), the message is shown in no channel but kept aside in the database, with an alert, unless its raw packet told the channel. Until that queue is read out, a command to a repeater or room server and a change of the radio's channel slots are refused (409). With `MESHCORE_SKIP_POST_CONNECT_SYNC=true` the queue stays on the main radio, so repeater and room server commands and slot changes on it are always refused; turn it off to use them.
- Bot: when the radio has no position set, answers that need a place (like sun times and tides) now use Tampa, FL as the default.
- Analyzer links share one look and stay hidden while lookups are off, including on Credits. Until a live switch change arrives, each page that shows a link asks the server again, so a stale "on" never shows one.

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
