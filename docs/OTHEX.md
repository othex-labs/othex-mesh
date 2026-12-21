# Othex Mesh guide

Othex Mesh is an all-in-one MeshCore command center: web chat, live maps, network health, several radios in one history, a radio link and an AI bot that answers on air. It brings many open-source mesh projects together into one tool; they are listed in `othex/NOTICE.md` and on the Credits page.

Every Othex change is additive:
- Backend code is in `app/othex/` and frontend code is in `frontend/src/othex/`.
- Files of the core app (everything outside those folders) only get small hooks marked `# Othex:` / `// Othex:`.
- The radio bridge is in `othex/radio-link/`.

Keeping the Othex parts apart keeps every change easy to find and review.

## Deploy

A typical single-user setup: one Linux host runs the web app as a systemd user service over HTTPS, and the radio is either plugged into that host (USB) or shared from another computer through the radio link (BLE or USB). Tailscale (or another private network) connects your devices to it. Step-by-step guides for each system, Windows and Docker included, are in [INSTALL.md](INSTALL.md). Example layout:

| What | Example |
| --- | --- |
| Web app + API (HTTPS, password login) | `https://<your-host>:8444`, systemd --user `othex-mesh.service` |
| Server settings | `~/.config/othex-mesh/othex-mesh.env` (mode 600) |
| Login password (hash) | `~/.config/othex-mesh/password.hash` (+ `.session-key`, `.revoked`, all created by the app) |
| Archive (SQLite) | `data/meshcore.db` in the checkout (the core app's default) |
| Radio link (BLE, another computer) | `<that computer's Tailscale IP>:5050`, allow-list: the server's Tailscale IP |
| Radio link (USB, same host) | `127.0.0.1:5051`, systemd --user `othex-radio-link.service` |

An example env file:

```sh
# ~/.config/othex-mesh/othex-mesh.env
# systemd reads a comment only on a line of its own, never after a value.
# The radio link (or MESHCORE_SERIAL_PORT=/dev/ttyACM0):
MESHCORE_TCP_HOST=100.64.0.20
MESHCORE_TCP_PORT=5050
# Listen only; see below:
MESHCORE_RADIO_READ_ONLY=true
# Once read-only is off, keep the radio's own lists:
MESHCORE_OTHEX_PROTECT_RADIO=true
MESHCORE_OTHEX_PASSWORD_FILE=/home/you/.config/othex-mesh/password.hash
# Optional:
MESHCORE_OTHEX_CA_CERT_PATH=/home/you/.config/othex-mesh/tls/ca.crt
# The Othex bot ships off:
MESHCORE_DISABLE_BOTS=true
```

Set the login password once, from the checkout:

```sh
.venv/bin/python -m app.othex.auth set-password --file ~/.config/othex-mesh/password.hash
```

An example unit, `~/.config/systemd/user/othex-mesh.service`:

```ini
[Unit]
Description=Othex Mesh
After=network-online.target

[Service]
WorkingDirectory=%h/othex-mesh
EnvironmentFile=%h/.config/othex-mesh/othex-mesh.env
ExecStart=%h/othex-mesh/.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8444 --ssl-certfile %h/.config/othex-mesh/tls/server.crt --ssl-keyfile %h/.config/othex-mesh/tls/server.key
Restart=always

[Install]
WantedBy=default.target
```

Run it as one process (one uvicorn worker). Bind it to your private network's address instead of `0.0.0.0` if the host is reachable from anywhere else. Then `systemctl --user daemon-reload && systemctl --user enable --now othex-mesh`. `loginctl enable-linger` keeps user services running after you log out.

### TLS and the CA download

Browsers need HTTPS for the service worker, push alerts and installing the app. Any certificate works: Tailscale's own HTTPS certificates, a reverse proxy, or a small private CA. With a private CA, set `MESHCORE_OTHEX_CA_CERT_PATH` to the CA certificate. A device that warns about the certificate can then download it from `https://<your-host>:8444/othex/ca.crt` (linked from the login page), install it once as a trusted CA, and reopen the app.

Compare the fingerprint before you trust it. That download arrives over a connection that is not trusted yet, so check it against a copy you got another way:

- On the server: `openssl x509 -in <ca.crt> -noout -fingerprint -sha256`. The server also logs it at startup ("Othex CA download SHA-256 fingerprint").
- On the device: the login page shows the fingerprint of the file it serves. On Windows, `certutil -dump othex-ca.crt` lists "Cert Hash(sha256)" (same hex, lower case, no colons); on Linux, use the same openssl command on the downloaded file.
- If the values differ, do not install it.

The CA route serves PEM `CERTIFICATE` blocks only. If the configured file holds a private key, any other PEM block, stray text or binary DER, the route answers 404 and logs why.

Install as an app (PWA): open the URL in Chrome, then Menu > Install app (or Add to Home screen). The certificate must be trusted first.

## Read-only (listen-only) mode

`MESHCORE_RADIO_READ_ONLY=true` is the safe mode for a first connection: receive and sync only, no transmits.
- Server guard: every companion command that is not a pure read is refused inside the client library before it reaches the transport (`app/othex/readonly.py`). This is an allow-list: 1, 4, 5, 10, 20, 22, 23, 28, 30, 31, 40, 42, 43, 56, 59, 60, 64.
- Route gate: API routes that would transmit or reconfigure answer HTTP 409 (`app/othex/hooks.py`). The UI shows one calm "Listen only" note.
- The route gate also covers the core app's handlers that would write the database before the (blocked) radio change: contact delete and bulk delete, contact routing overrides, and channel flood-scope and path-hash-mode overrides. In `PATCH /api/settings`, the radio fields `flood_scope`, `advert_interval` and `max_radio_contacts` are refused; other settings still save.
- Connect without changes: post-connect setup only reads contacts, channel slots and the offline queue. It never sets the clock or flood scope and never sends an advert. `MESHCORE_SKIP_POST_CONNECT_SYNC=true` still wins: with it, the read-only sync, the queue drain and the poll loop are skipped as well, and the library's automatic message fetching is not started, so the queue stays on the radio.
- Contacts on radio (the Radio page's "Contacts on radio N of 350", in read-only and protected modes): after a contact read, exactly the contacts the radio returned count, every other contact does not. A contact the radio adds on its own (auto-add) is checked with a read of that one key (command 30, remembered for 10 minutes) and counts once the radio holds it; a contact the radio replaces when its list is full stops counting. This only changes the database (`app/othex/radiocontacts.py`).
- The one intended exception is queue draining (command 10, "get next message"). Reading a queued message removes it from the radio, and listening needs it. Queued messages are read only when every channel slot was read (each slot gets one retry). If a slot read fails, or a queued message cannot be stored, the startup drain and the poll stop, automatic fetching is not started, the rest of the queue stays on the radio until the next connect, and the server shows the alert "Queued messages left on the radio" (`/api/othex/status` reports `queue_held`). The limit: the one message that failed to store is gone from the radio; the failure is logged. Once automatic fetching is running, the client library pulls each new message as the radio announces it, so a later store failure there loses that message only.
- The radio link has its own read-only filter (`read_only: true`), so a radio behind it is protected twice.

To allow sending, set `MESHCORE_RADIO_READ_ONLY=false` and `MESHCORE_OTHEX_PROTECT_RADIO=true` in the env file, then restart the service. If the radio is behind the radio link, also set `"read_only": false` in the link's config and restart the link.

## Sending with the radio's lists protected

`MESHCORE_OTHEX_PROTECT_RADIO=true` with read-only off gives transmit plus listen, with the radio's own contacts and channels left alone. The core app treats the radio as a modem. When writes are on, it:
- copies every channel to the database and clears the slots;
- loads and prunes contacts up to `max_radio_contacts`;
- turns on auto-evict;
- sets the clock and flood scope;
- adverts at startup and on a timer;
- runs hourly telemetry requests.

Protected mode turns all of that off:
- Post-connect setup is the same listen-only sync as read-only mode. It reads contacts, channel slots and the queue, then polls. There is no periodic sync, no advert loop and no telemetry loop.
- Choke-point guard (`app/othex/readonly.py`): it refuses set time (6), reset path (13), remove contact (15), import contact (18), write channel slot (32) and auto-add config (58). The operator's own confirmed slot write or auto-add settings write passes once (below).
  - Adding a contact the radio already holds (9) is answered locally without a write. A DM send can still "ensure" its contact, and the radio keeps its own route.
  - Adding a new contact is refused, so a full contact list on the radio stays as it is.
- Channel sends reuse the slot the radio already has for that channel. Before each send the server reads that slot to confirm it still holds the channel; if it moved, the slots are re-read once. A channel that is not on the radio gets 422 "This channel is not on the radio yet. Tap the channel name and use Put on radio." The server never writes a slot on its own (the one operator exception is below). The hourly slot check re-reads the slots instead of clearing the send cache.
- The radio keeps its own flood scope and path hash mode. A send that asks for its own region override is refused (409), and channels with a saved region or path hop width override send with the radio's own settings.
- Contact delete, bulk delete, routing override, and the channel region and path hop width overrides answer 409. The UI shows those controls as off with the note "Protected: the server keeps the radio's own lists. Change this on the radio." If the server's status cannot be read, they stay off.
- Every action that sends on air outside an ordinary chat message asks first and says what will be sent: adverts, mesh and region discovery, trace (chat header and the Trace page), path discovery, reboot, radio settings and repeater clock sync. Cancel sends nothing.
- Changing the flood scope setting on the Radio page or in Settings still pushes it to the radio, behind its confirm. That is an action the operator starts.
- Everything the operator starts still goes out: channel messages and DMs (with the core app's own DM retries and, if switched on in Settings, the channel echo resend), adverts from the Radio page, repeater logins and commands, traces. Radio settings changes from the Radio page also go out, each behind its confirm dialog.
- The bot master switch stays off. It is separate and ships disabled.
- Take a radio backup before you turn writes on (Radio page > Backup). It holds contacts, channel names and keys, and device info, and no private key. Keep the file private (mode 600): channel keys are secrets.

### The one exception: Put on radio and Clear from radio

The operator can write or clear one channel slot by hand; nothing else ever writes a slot while the radio is protected. Code: `app/othex/chanradio.py`, the allowance in `app/othex/readonly.py`, UI in `frontend/src/othex/channelRadio.tsx`.
- Put on radio (channel info pane, or "Also put it on the radio" when adding a hashtag or private channel; not in bulk add). `POST /api/othex/channels/{key}/put-on-radio/plan` reads every slot (reads only) and names the empty slot it would use. The confirm then says "Writes #name into empty slot N on <radio>. Nothing else on the radio changes." `POST /api/othex/channels/{key}/put-on-radio {radio_id, slot, device}` holds the radio's operation lock, reads every slot again, then reads the confirmed slot once more, and writes only when:
  - the connected radio is the one the plan read (`device` = its public key; another radio connected since: 409 "A different radio is connected than the one you confirmed. Nothing was written. Try again.");
  - no messages are waiting unread on that radio (the queue is halted or the link's drain is stopped: 409, because the slot each waiting message names must keep its channel);
  - the channel still exists in the app with the same name and key (changed or deleted while the radio was read: 409), its name has no control characters and its key is not all zeros;
  - the channel is not on the radio already (if it is: nothing is written, the answer says which slot);
  - every slot answered clearly: empty means the radio answered for that exact slot index with no name and an all-zero 16-byte key; a name with a non-zero key is a channel; anything else (no answer, an answer for another slot, a name with a zero key) refuses the whole write. Slots the radio reported absent below its last present slot count as unknown, not free;
  - the confirmed slot is still empty (if not: 409, nothing written);
  - there is an empty slot at all (if not: 409 "The radio's channel slots are full. Free one on the radio first.").
- Clear from radio (delete dialog). Deleting a channel the chosen radio holds offers "Remove from app only" and "Remove from app and radio (clears slot N on <radio>)"; a channel not on the radio gets the normal delete. `POST /api/othex/channels/{key}/clear-from-radio {radio_id, slot, device}` checks the connected radio and the waiting queue the same way, then reads that slot fresh and writes an empty name and an all-zero key only if it holds exactly this channel's key. Slot 0 and the canonical Public channel are never cleared. If the clear fails, the channel is not deleted in the app either.
- Both read the slot back after the write (put: this name and key; clear: strictly empty) and only then update the slot map and the channel's on-radio flag. A write that is not confirmed leaves the slot unknown in the map (never "free"), returns 502 and logs it. A write the radio gave no clear answer to (timeout) is settled by that readback, never assumed done or not done; a write cut off mid-request also leaves the slot unknown. Each full read also corrects the server's slot map (stale entries dropped, moved channels remapped).
- The guard stays on. The write passes through a one-shot allowance (`readonly.allow_one_slot_write`) bound to this radio's command handler, the exact 50-byte command, and the request's own task. It is used at most once and removed when the request's block ends, success or not. Any other command 32 (another slot, other bytes, another task, the core app's channel load, offload or rotation) is still refused while it is open. Read-only mode is checked before the allowance, so it never opens read-only: those routes answer 409 at the route gate and in the handlers, and they only run while the radio is protected.
- The audit log (`othex.audit`) records an attempt line and a result line (channel name, slot, radio) for each write, never the key. The channel key is in the URL path like the core app's own channel routes (mark-read, delete); request logging does not print it at the default level.
- Request fields are strict: `radio_id` and `slot` must be JSON integers (no `true`, no `"4"`).
- Limits it cannot cover: someone changing the slot on the radio itself in the milliseconds between the final read and the write (all reads and the write run under the radio's operation lock, so nothing in the app can).
- Several radios: the radio picked in the send bar is the target (none picked: the main radio). Each radio's own slot count, slot map and lock are used.
- The on/not-on-radio line in the channel info pane comes from the slot map the server already holds (`GET /api/othex/channels/radio-slots`), so showing it never reads the radio.

### Radio channels removed from the app only

"Remove from app only" leaves a marker (table `othex_dismissed_channels`: key, name, time), so the slot sync does not add the channel back. It is global by key, for every radio: the main radio's slot read, the queued-message slot lookup and each extra radio's slot sync all skip the channel (the slot stays mapped, so it is never mistaken for free). A marker is set when a deleted channel is in any radio's slot map or came from a radio slot, and also whenever any radio's slot map is not fully known (a radio offline, still connecting, or not read yet), since it might hold the channel; a channel only ever added in the app while every radio's slots are known leaves none. If the marker cannot be saved, the delete is refused (503 "Could not note that this channel stays out of the app, so nothing was deleted. Try again."). Adding the channel again in the app (single or bulk), Put on radio, or Restore removes the marker. The Radio page lists these channels ("Channels removed from the app", with radio and slot) and has Restore, which only changes the database. `GET /api/othex/channels/dismissed`, `POST /api/othex/channels/dismissed/{key}/restore`.

### The radio's auto-add settings

The Radio page's "Auto-add contacts" group shows what the radio does with a node it hears for the first time, read from the radio when the group opens (`GET /api/othex/radio/autoadd`, reads only: command 59 and the radio's self info). Code: `app/othex/autoadd.py`, UI in `frontend/src/othex/radio/RadioSettingsSections.tsx`.
- Add every type: on (the radio's manual-add setting off) adds every new node; off adds only the types switched on: Companions, Repeaters, Room servers, Sensors. The type switches are off while Add every type is on.
- Overwrite oldest when full: with the list full, a new node replaces the contact that changed longest ago; favorites are never replaced. Off: no new contacts once the list is full. With writes on and the radio not protected, the server turns this on itself when it loads contacts, and the group says so.
- How far away: Any distance, Direct only, or up to N hops. Nodes heard over more hops are not added, whatever the type.
- A value the radio does not report (older firmware) shows as inactive and is never written.
- Save asks first and lists each change ("Repeaters off → on"). `POST /api/othex/radio/autoadd {device, seen, ...changes}` holds the radio's operation lock, checks the connected radio is the confirmed one (409), reads the settings fresh and writes nothing if they differ from what the page showed (409 "The auto-add settings changed on the radio since this page read them. Nothing was written."). It changes only the bits asked for and keeps every other bit of the radio's auto-add byte; max hops is sent only when it changes. Add every type is command 38 through the library, which sends the radio's other settings back unchanged. Everything is read back afterwards and must match (502 otherwise).
- Protected radio: the guard stays on. Command 58 passes through a one-shot allowance (`readonly.allow_one_autoadd_write`) for that exact 2 or 3 byte command, this radio's command handler and the request's own task; it is used at most once, and the core app's own auto-add write is still refused. The pass is kept in the blocked-commands list as "allowed", and the audit log (`othex.audit`) has an attempt line and a result line. Read-only mode refuses the save at the route gate and in the handler; the read still works.

## Login

`app/othex/auth.py` handles login. It replaces the core app's basic auth when `MESHCORE_OTHEX_PASSWORD_FILE` is set.
- The password is stored as a scrypt hash.
- Sessions use a signed HttpOnly, Secure, SameSite=Strict cookie (30 days).
- A pure ASGI middleware covers HTTP and websockets.
- Failed logins are limited to 5 per IP per 5 minutes. Each attempt is counted before the password check (and cleared when it succeeds), so parallel requests cannot get past the limit. At most 2 password checks run at once.
- The login body is capped at 8 KiB: a larger Content-Length, or a body that grows past it while it is read, gets HTTP 413.
- Open websockets are checked on every message. When the session expires, is logged out, or the password or session key changes, the socket is closed with code 4401.
- Logout also revokes the session on the server (`<password file>.revoked`, mode 600), so a copied cookie stops working too.
- Exempt paths: the login page, manifest, icons, service worker and the CA download.
- Requests from another site, or from another port on the same host, are refused (403): an Origin header that does not match the server's own scheme, host and port, or `Sec-Fetch-Site` of cross-site or same-site, outside plain page navigation. This covers websocket handshakes and the login form, so another service on the server cannot use the sign-in cookie and another site cannot use up the login limit. With password login on, the core app's CORS no longer allows credentials. Requests without an Origin (curl, scripts) still work.
- A login is issued against the same password hash it was checked with; if the password changes during the check, the login is refused.
- Run Othex Mesh as one process (one uvicorn worker). Sign-outs are saved to `<password file>.revoked` (merged and replaced atomically) and re-read when the file changes. If the save fails, sign-out answers 500 and the running process still refuses that session.
- The CA download parses each certificate as X.509 and serves nothing if any block fails.
- "Sign out" is in the Sections list (also in the small-screen menu) and under More on small screens. It appears only when password login is on.

Change the password: `.venv/bin/python -m app.othex.auth set-password` in the checkout. This signs out every session.

## Command center

The sidebar has Chats, Network, Map, Packets, Nodes, Radio, Radios, Bot, Settings and Credits. On small screens a bottom bar shows Chats, Map, Packets, Nodes and More, and the menu button opens the same sidebar as on a wide screen, in a sheet: the radio status, battery, radio name with copy-key, Settings and the theme switch on top (the parts the narrow header has no room for), then the Sections block, then the chats grouped by Favorites, Channels, Contacts, Repeaters, Room Servers and Tools (one open at a time, with the same sort toggles and unread badges). Picking a section or a chat closes the sheet; Back closes the sheet first. Othex pages use `#othex/<page>` hashes on top of the core app's hash router (`frontend/src/othex/nav.tsx`, `navStore.ts`).

| Area | What it does |
| --- | --- |
| Chats | The core app's chat, plus: selectable text, safe http/https links only (`target=_blank rel="noopener noreferrer"`; `javascript:`, `data:` and lookalikes stay text), a copy button per message, replies (a Reply chip on every incoming message; tapping the sender's name or avatar in a channel or room puts `@[Name] ` first in the composer, once), an `@` screen-name list in the composer (recent senders, then contacts; arrows, Enter, Tab, Esc, tap; `othex/mentions.ts`, `useMentionAutocomplete.tsx`, `ReplyChip.tsx`), Message and About icon buttons next to Copy and Reply (`SenderButtons.tsx`: on incoming channel and room messages, Message opens the direct chat with the sender and About opens their contact info; the sender is matched by key, else by exact name among chat contacts, the most recently heard first; an unknown sender's Message button is dimmed and a tap explains "Not in your contacts yet. Their advert hasn't been heard.", while About opens the name-only view; in a DM only About; own messages get neither), archive-wide search and infinite scroll from the core app |
| Hop / path panel | Every hop prefix is resolved to a repeater name, last heard, SNR/RSSI and distance. Ambiguous prefixes pick the repeater nearest the previous hop and reject hops over 250 km. Shows "heard N×" with each distinct path. Repeaters link to their node page and map pin. Enriched from the Florida analyzer (`analyzer.mc.flmesh.us`; found results cached 10 min, "not found" 30 s; fails soft: replies over 2 MB, slower than 10 s overall, or of an unexpected shape such as an error object count as "unavailable" and are not cached) |
| Network | Our radio's health (battery, uptime, queue, noise floor, RSSI/SNR, packets, airtime), traffic over time, and a who-hears-whom graph weighted by how often each link was heard |
| Map | The core app's node map plus links colored by SNR (good/fair/poor) from adverts and paths |
| Packets | The core app's live packet feed with filters |
| Nodes | Directory (search, type, last heard, hops, SNR) and node detail: all fields, path history, heard-by, map pin, analyzer link, copy public key, share string `<PUBKEYHEX:TYPE:NAME>` |
| Radio | Every companion control the core app supports. Each opens a confirm dialog that states what will be sent. All are disabled while listen-only, with the reason shown |
| Radios | Multi-radio profile (see below) |
| Bot | Bot command center (see below) |
| Credits | Licenses and sources (`othex/NOTICE.md`) |
| Look | "Othex" theme is the default: near-black, text #96969c, muted #85858c, filled deep-teal buttons (#173b41 / #8ccbd3), no bold, no decorative borders, 44 px controls |

### Analyzer

The hop panel, node pages and Network page read public data from a CoreScope mesh analyzer, read-only. The default is the Florida mesh analyzer (`https://analyzer.mc.flmesh.us`), set in `app/othex/analyzer.py` (`BASE_URL`) and, for the links the UI opens, `frontend/src/othex/networkApi.ts` (`ANALYZER_URL`). Point both at an analyzer that covers your area. When the analyzer is unreachable the app works without it.

Mesh heard (1.1.7). With Settings > Mesh analyzer > Analyzer lookups on (it ships off; one switch, stored in the app's own `othex_settings` table), the server asks the analyzer about each of our own channel sends about 10 s and about 60 s after the send (`app/othex/meshheard.py`): a GET for the packet hash only, with the analyzer's usual timeouts; a failure is logged quietly and skipped. The answers (how many times the analyzer saw the packet) are kept in `othex_mesh_heard` and pushed to the browser as `othex_mesh_heard` events. The chat shows them in the send's delivery line, "2 echoes · mesh 33", or "mesh 33" when no echo came back here; "mesh 33" opens the analyzer's page for the packet in a new tab. A send nobody echoed back has no stored packet, so its hash is rebuilt from the channel key, the sender timestamp and the "name: text" the radio encrypted (the same hash as the radio's own packet; an echo's stored packet is used when there is one). With lookups on, Resend is offered only once the last check is done and neither an echo nor the analyzer heard the message, and the echo watchdog ("Resend unheard channel messages") waits for the first check and skips its resend when the mesh heard the message (checked again right before it sends). With lookups off, nothing is asked and both work as before. The switch is server-wide: it covers every channel send from this server, bot replies included, and each lookup shows the public analyzer the packet hash and this server's IP address. At most 3 lookups run at once; each check counts from the send (a slow first answer does not push the second); the switch and the message are checked again right before each request, so a switch turned off or a message deleted while a lookup waits sends nothing. Turning the switch off cancels every waiting lookup for good and closes their records, including a send whose record was still being written; the server then pushes no `othex_mesh_heard` events, and it pushes `othex_analyzer_lookups` on every change, so each open page drops what it cached and asks again. A page drops any answer to a request sent before a switch change, and after a reconnect it reads the switch again (and again after 5 s, 15 s, then each minute if that read fails; a read from before a later reconnect is dropped), so a change missed while the connection was down still clears what it shows, even records it only had from live events; Settings follows a change made on another page, and a late answer to its own change never undoes a newer one. Retries for a record never stack: one planned retry per message at a time. A count never goes down for the same hash. `GET /api/othex/mesh-heard?ids=` answers `{enabled, items}` (no items while the switch is off); an open item carries `ask_again_in`, the seconds until it is worth asking again on the server's clock, so the browser never compares its own clock with the server's. The browser asks again for open, unknown or failed records when a conversation opens; when the live connection comes back it drops answers still on the way, forgets the records not shown and asks again for every shown one (a record kept over the reconnect, finished or not, is asked for again when shown until an answer comes); and retries a failed fetch after 2, 6 and 18 s before giving up (no chip); from then on it asks once a minute while the message is shown (no new quick retries, and an open record's own ask-again time stops while retries run), so an open record never hides Resend for good. Message status (the delivery line's breakdown) shows the analyzer's count and link when no echo came back, and once the mesh heard a message offers only Resend as new, with a duplicate note. A byte-perfect Resend needs the radio that sent the message under the same name (the stored sender key and name; for every row that records its sender the name is never read from the text, so an unnamed radio's "Harbor: hi" is all text; only old rows with neither fall back to the radio's current name); otherwise the server refuses it (409) and the echo watchdog skips it, because the radio always puts its current "name: " in front and the packet would differ. With lookups on, the server also refuses a byte-perfect Resend of a message the analyzer already saw (409; Resend as new stays), checked with the radio held and once more after the channel is loaded into the radio, right before the send. The radio cuts "name: text" as a whole at 160 bytes (`MAX_TEXT_LEN`), so the rebuilt hash does the same. The hop panel and node pages still look things up when opened, whatever the switch says.

## Sounds and alerts

Settings > Sounds and alerts. Everything here is kept per device (browser `localStorage`, key `othex_sound_prefs_v1`; `frontend/src/othex/sound/`).

- Sound in the app: a soft chime for new messages while the app is open, also in a background tab. Direct messages and mentions of our name (`@[Name]` or the radio's name) get a brighter two-note sound. Choices: on/off (on by default), every new message or direct messages and mentions only, volume, and Test sound / Test DM sound.
- Only live messages chime. History, backfill after a reconnect (the server marks these `othex_backfill`), our own messages and their echoes, other paths of the same packet, blocked senders and quiet conversations stay silent. At most one chime per 1.5 s, and only one open tab chimes.
- Browsers play sound only after a tap or key press, so the chime starts with the first tap after the app opens.
- Quiet conversations: the speaker button in a conversation's header (next to the bell) makes it quiet on this device. The settings list them with a "Sound on" button.
- Alerts when the app is closed: the core app's web push, plus per-device rules (table `othex_push_device`, `/api/othex/alerts/device` and `/api/othex/alerts/test`, `app/othex/push_alerts.py`). The device's choice of messages and its quiet conversations are synced to the server. Direct messages, mentions and channels each send a push with the device's notification sound. The service worker (`frontend/public/sw.js`) shows nothing while the app is on screen and in use (the page chimes instead), a silent notification while the app is visible but another window is in use, and a sounding one otherwise. Repeat sounds in one conversation are spaced: 3 s for direct messages and mentions, 20 s for channels.
- No double sound: the page skips its chime when a system notification will sound for the same message.

## Images (meshpic)

Send a picture as a short link. Paste an image into the message box (Ctrl+V or long-press > Paste), drop one on it, or tap the image button left of the box (it opens the device's file picker, which offers the camera and the gallery). Code: `app/othex/meshpic.py` (upload proxy) and `frontend/src/othex/meshpic/`. meshpic.org is a third-party image host; Othex Mesh is not affiliated with it.

- The sheet shows the cleaned image, asks how long meshpic.org keeps it (1 h, 6 h, 1 day, 3 days or 7 days; 1 day is the default) and says: "Uploads to meshpic.org. Anyone with the link can see it. Deleted after <time>." Nothing leaves the browser until Upload is pressed.
- Before upload the browser re-encodes the image through a canvas: at most 1600 px on the long edge, WebP (JPEG if the browser cannot make WebP) at quality 0.8, stepping down to 1280/0.7 and 1024/0.6 if needed to stay under meshpic's 10 MB cap. Re-encoding drops all EXIF, GPS, XMP, comments and embedded thumbnails; a byte-level scrubber then checks the result again. Animated GIFs keep their frames but are rebuilt from scratch: only the image blocks, frame timing blocks and one fresh loop block are kept, so comments, hidden text and app blocks are gone. GIFs over 10 MB are refused with a note. Images over 100 megapixels are refused before decoding.
- After upload the link (`https://meshpic.org/abc`, 22 bytes) is put at the cursor. The image is on meshpic.org from then on; the radio message waits for Send, and the byte counter shows if it no longer fits.
- Errors (too big, wrong type, offline, meshpic.org not answering, too many uploads) show as a toast and in the sheet. The draft is never touched. Cancel during an upload stops it; if it had already reached meshpic.org it shows under My uploads.
- The keep time is set right after upload and checked against the expiry meshpic reports. If it could not be confirmed, a note says meshpic keeps it 1 day; the upload itself is never failed for this.
- My uploads: Settings > Images (meshpic), or "My uploads" in the sheet. Each upload shows when meshpic deletes it, its view count and a Delete button (tap twice). If meshpic no longer has it (expired, or from an older meshpic session) the list says so instead of claiming a delete. The newest 200 are shown.
- Previews: any message with a meshpic.org link (from anyone) gets up to 3 previews under the text. The browser loads them straight from meshpic.org, never through the server, with no referrer. By default each waits for a tap on "Show image", because loading shows meshpic.org the device's internet address. Settings > Images (meshpic) can load them automatically (per device, `localStorage` key `othex_meshpic_prefs_v1`). Tapping a preview opens it full size with an "Open on meshpic.org" link. The message text stays as it was and can still be selected.
- Server side (`/api/othex/meshpic/upload`, `/uploads`, `/uploads/{id}`; behind the app login):
  - only ever talks to `https://meshpic.org` on fixed paths; redirects are never followed;
  - checks the body (10 MB cap while streaming, type from the file's first bytes must match its Content-Type: JPEG, PNG, GIF or WebP);
  - refuses files that still carry metadata (EXIF, XMP, ICC, comments, text chunks, GIF app blocks), so a direct API call cannot skip the browser's clean-up;
  - timeouts on every call and on reading the body, meshpic answers capped at 512 KB (also after unpacking gzip), one call at a time, at most 2 uploads waiting and 20 an hour;
  - keeps the meshpic session cookie in `~/.config/othex-mesh/meshpic-session.json` (mode 600, folder 700; outside the repo; `MESHCORE_OTHEX_MESHPIC_STATE` picks another path). Delete the file to start a fresh meshpic session; the old uploads then no longer show under My uploads (they still expire on time);
  - logs only sizes and status codes, never image bytes, the cookie or the token (the HTTP library's debug trace, which would print Set-Cookie, is kept off).
- meshpic.org API (as its own page uses it; it has no documented API, so this may change): `GET /` sets the `meshpic_session` cookie and carries `<meta name="csrf-token">`; `POST /upload` (multipart field `file`, headers `X-CSRF-Token` and `X-Meshpic-UI: 1`) answers `201 {short_id, expires_at, images:[{id,url}]}`; `PATCH /_ui/my-images/<id> {"retention_hours": n}` sets the keep time; `GET /_ui/my-images` lists the session's uploads; `DELETE /_ui/my-images/<id>` deletes one. Images: `/image/<id>?s=t` (small) and `/image/<id>` (full). meshpic answers 429 when too many uploads come from one address. meshpic re-encodes uploads to JPEG.

## Several radios, one history (profiles)

`app/othex/radios.py`, `radio_store.py`, `radios_api.py`; UI in `RadiosPage.tsx`, `RadioPicker.tsx`, `HeardBy.tsx`.

- One database is one profile. The profile is named after the main radio's node name and can be edited on the Radios page.
- The core app's radio connection stays the primary radio. Every extra radio is its own connection (a radio link over TCP, or serial) and can be added or removed on the Radios page. The list shows the public key, transport, last seen and online state.
- Channel messages heard by several radios are stored once: the core app's dedup by packet hash, then by text + sender time. Each radio that heard a message adds a "heard by" row with its own path, SNR and RSSI. The hop panel and the "heard by X, Y" tag use these rows.
- Our own sent messages show once, whichever radio sent them.
- DMs: each radio has its own keys. DM threads are merged per contact with a small "via radio X" tag. Replies go out through the radio with the freshest path to that contact; the send bar can override this.
- Send bar picker: "Best radio (auto)" by default, or a manual choice.
- A radio coming online drains its queued messages into the same profile.
- The Radios page notes that radios keep separate keys, so contacts see them as separate nodes. Othex never changes keys on its own.
- Read-only mode opens serial radios with DTR and RTS held low, so connecting does not reset the radio. A serial URL (for example `socket://`) is refused in read-only mode.
- A radio whose channel slots cannot all be read keeps its queued messages on the radio, and Othex never writes to a slot it could not read. Queue reading stops at the first message that cannot be stored; the rest wait on the radio.
- An extra radio that points at the main radio's own connection is listed but not started. This is checked again whenever a radio is turned on, and one lock covers adding, changing, removing, starting and stopping radios.
- A slot counts as empty only when the radio answers for that exact slot with no name and an all-zero key. Anything else is unknown and never written. A slot picked for a channel is pending until the write is confirmed. Device details and slot maps are reset on every connection, and the queue is read only when the slot count is known and every slot was read. Two slots holding the same key both resolve.
- An extra radio can be picked (automatically or by hand) and sent through only after it has finished syncing; until then the API answers 423 "still starting".
- In read-only and protected modes, an extra serial radio is not opened if the safe serial opener could not be installed. Use the radio link instead.
- A resend always goes out through the radio that first sent the message. Each sent record keeps that radio's public key; if that radio's entry now reaches a radio with a different identity, the resend is refused (409). Send the text again as a new message.
- If noting the sending radio fails after a successful send, the send still counts as sent and the error is logged.
- "Heard by" tags refresh when a new row is stored (websocket event `othex_heard`).
- Message paths and the network graph end at the radio that actually heard them. Paths no radio can be matched to leave out the local hop.

Known limits:

- Queued channel messages that the main radio reads at startup get no "heard by" row for the main radio.
- A change to the flood scope setting reaches extra radios when they reconnect.
- If another radio hears our own send before the send is stored, a second copy can appear as received.
- The core app's automatic channel echo resend uses the main radio.
- Paths from the contact advert table are attributed to the main radio (that table does not record which radio heard them). The hop panel shows the receiver of the most-heard path.
- A resend goes out through the radio that sent the message; while that radio is offline the resend is refused.

## Deleting your own sent messages

`app/othex/msgdelete.py`; UI in `DeleteMessageButton.tsx` and `deletedMessages.ts`.

The mesh cannot unsend. A message is on the air the moment it is sent, so a delete removes it from this app's archive only, on every device that has the app open. Nothing is transmitted, so delete and Undo also work in read-only mode.

- Own messages only. The trash button sits next to the copy button on your own messages (incoming ones have Reply there). The server checks again and answers 403 for anything else. Own means: an outgoing row, or a copy of your send that another of your radios stored, proven by a key: its sender key, or for a DM without one its DM partner, is one of this profile's radios. A matching name alone never counts, because anyone can use your name on a channel. (Another radio's copy of your channel send normally merges into the outgoing row, so this rarely matters.)
- The message disappears at once and a toast says "Removed from your archive. It already went out on the mesh and can't be unsent." with Undo for 10 seconds.
- Soft delete for 24 hours. A marker row in `othex_message_deleted` (message id, `deleted_at`) leaves the message out of the timeline, search, jump-to-message, unread counts and the conversation list's last-message times (one hook in `MessageRepository._build_blocked_incoming_clause`), and out of the message totals, busiest channels, channel and DM counts, activity charts, per-sender counts and the channel lists' activity on the stats views. The message row stays during the window, so echoes and the other radios' copies of the same send still match it instead of coming back as a new message.
- Undo (`POST /api/othex/messages/{id}/restore`) removes the marker; the message comes back in place on every device, without a chime or notification. A message older than the loaded part of a chat comes back with the next older page instead, so paging never skips messages.
- After 24 hours the message is removed for good: the message row, its heard-by and sent rows, and its raw packets (so historical decryption cannot rebuild it). The purge runs at startup and every hour. Undo answers 410 once the 24 hours have passed, even before the purge has run. Purged ids are kept for a week in `othex_message_purged` (id and time only, no text), so devices that were offline keep them hidden and a late heard-by row is cleared.
- A pending DM retry, channel echo resend or manual resend checks the marker again right before it hands the message to the radio and stops (404 for a manual resend). Bot replies are not affected.
- Deleted messages never chime, notify or push: the server drops a late live copy before the websocket, push and fanout, push checks again just before sending, and a background tab's delayed chime checks again before it plays.
- Live updates: websocket events `othex_message_deleted` and `othex_message_restored`. On page load and after a reconnect the client reloads the list from `GET /api/othex/messages/deleted` (ids, purge times, purged ids). A delete or Undo made on this page while that request was out wins over the older answer.
- API: `DELETE /api/othex/messages/{id}` (repeating it is harmless), `POST /api/othex/messages/{id}/restore` (409 if it is not deleted, which the client treats as done), `GET /api/othex/messages/deleted`.
- Why no numbered migration: like the other `othex_*` tables, the marker and purge-log tables are created with `CREATE TABLE IF NOT EXISTS` after the core app's migrations (an Othex `_064` would collide with the core app's next migration). The log says "created table othex_message_deleted" the first time.

Known limits:

- During the 24 hours the raw packets stay, so the packets view still lists them.
- A copy that reaches the server after the purge (for example a radio that was offline for more than a day drains its queue) is stored as a new message. Delete it again.
- The network graph still counts the paths of deleted messages during the window (they describe the network, not the message).

## Bot (ships OFF)

`app/othex/bot/`; UI in `BotPage.tsx`. It is separate from the core app's Python-code bot fanout, which is left as is.

The bot only replies when all of these hold:
- the master switch is on;
- the channel or DM is enabled;
- `MESHCORE_DISABLE_BOTS` is not set;
- read-only mode is off.

Out of the box none of those hold. Every rule is checked again right before each transmission, including the core app's DM retries and channel echo resends; turning the bot off cancels pending replies and retries.

The bot answers only messages received by the primary radio's identity. DMs that only a secondary radio received, and room-server posts, are never answered.

- Commands (one registry, `app/othex/bot/registry.py`; each has its own switch, usage line, help text and reply budget, except the games, which share one switch):
  - `ping`, `test` (`t`) and `path`. `test` answers in one line with the hops, a rough distance (when both radios advertise a position), SNR, RSSI and the route, e.g. `@[Ada] bot: ack | 8 hops, about 40 mi | SNR -4.75 dB | RSSI -112 dBm | 6954,8464,…` (the mention in front already names the sender, so the text does not repeat it);
  - `help` (`?`), with an optional one-line intro. Only a bare "help" (any case, behind "!" or "/", with a trailing "?", "!" or ".") or "help <command>" is a command: a bare "help" is one radio message: the commands that are on ("help" itself left out), then " | !games" when the games are on and " | help ask for extras" when ask is on (" | help <cmd> for more" when it is off; a long intro is left out first, then commands from the end, then the pointers, when the room runs short); "help ask" lists every ask keyword in two messages, "ask anything, 135 chars | extras: tide sun uv air quake storms kp solar bands launch iss ... distance" and "los fresnel ... joke moon | help wx, look, radio, money, misc" (the configured answer length; in a shorter room the topic pointer is left out first, then a third message carries the rest, so no keyword is ever lost); with ask on, "help wx", "help look", "help radio", "help money" and "help misc" are one message each of ask examples that skip the model ("ask tide, sun, uv, air, quake in <place> | storms, kp, solar, bands | e.g. ask sun in Miami"; whole examples are left out from the end when the room runs short), and only the bare topic word counts ("help !wx" and "help !money" are still the usage of weather and !bal); with ask off, "help wx" is weather's usage, "help money" is !bal's, and "help look", "help radio" and "help misc" are someone talking; "help games" is the games line, every help message is at most 135 characters, and "help <command>" answers with that command's one-line usage ("weather <place> - current weather for a place"); anything else after help ("help me my node is down") is someone talking, not a command. Since 1.1.5 no reply starts with the bot name: the reserved "bot: " mark in front of every reply is enough, so a custom intro can never look like a command to another bot ("@[Ada] bot: ping, test, path, weather, ask, nodes, repeaters, whois | !games | help ask for extras"). The "Bot name" (1 to 20 characters, no ":", not starting with a command word) is how ask names itself. Texts starting with the reserved "bot:" or "(2/3) " mark, the current label, the last ten earlier labels (kept when the label changes and loaded from the saved settings before the first message after a restart) or "Othex bot:" are always bot replies, also behind one or more "@[Name] " mentions. This is checked before any name, alias or lead word is stripped, so a label like "Othex Ask" can never lose "Othex" and read as "Ask: ...". "Greet new people" sends the intro and list once to someone's first DM, as one message (one welcome even when two DMs arrive together, and none once the switch is off, even for a welcome already waiting to go out);
  - `weather <place>` (`wx`), via Open-Meteo (no key), in °F/mph or °C/km/h; a 5-digit place (or ZIP+4) is looked up as a US ZIP code, and a Florida place wins over others with the same name ("Naples" is Naples, FL);
  - `ask <question>`, an LLM call (off by default). Every natural form works, in any case: "ask x", "ask: x", "ask - x", "ask, x", "ask? x", behind "!" or "/", behind a mention of the bot ("@[Name] ask x", "@Name ask x"; the whole mention must be its label or radio name, with or without emoji, or exactly a name's first word: "@[Acme]" reaches "Acme One", "@[Acme Two]" does not) or a lead word ("command ask x", "cmd ask x", "name ask x", "hey name ask x"). A mention of anyone else is not for the bot. A bare ask gets "ask <question>, e.g. ask what is meshcore" in one part (shortened to "ask <question>" when a long radio name or sender would not fit one radio message); it counts toward the per-person gap but not the daily LLM caps. "ask wx X", "ask weather X" and "ask forecast X", and "ask temp" or "ask temperature" followed by a ZIP code (any ask form; "in", "for", "at" or "near" before the place is dropped) are the weather command for X, with no LLM call and no LLM quota. The place may end in a US state ("Boca Raton FL", "Austin, Texas": a place in that state), "in celsius" or "in f" (units for that reply) and a stray "?" or "!"; common misspellings ("wether", "weathr", "wheather") route too, "whether" does not. "ask weather" with no place, and a later day ("tomorrow", "tonight", "this weekend", "Saturday", "5 day"), go to the model. Direct answers need no LLM call and never count toward the daily LLM caps: math (symbols or words, %, powers, roots, factorials, "is N prime", "as a decimal"; a number written like 555-0100, a ZIP+4 or a date is never a sum), percentages and tips, unit conversions (temperature, length, weight, volume with cups and fl oz, speed, area), the time in a city, state, time zone or UTC, today's date and time, days until or since a holiday or date, the weekday of a date ("what day is christmas", "when is thanksgiving 2027"), the moon phase and the next full and new moon (true times, Meeus), coin flips, dice, random numbers, a joke from a fixed list and the magic 8-ball, all worked out on the server; a plain metal or coin price ("gold price", "how much is a bitcoin"); and a market quote from Yahoo Finance: a known ticker or "$TICKER", a company name with "stock", "price" or "quote", the S&P 500, Dow, Nasdaq, VIX, Treasury yields, oil and other futures, currency rates ("usd to jpy", "100 usd in eur"), crypto in another currency, or "how is the market" (the three indexes in one line). A direct lookup that fails sends the busy reply. Ask keywords (`app/othex/bot/keywords.py`) are one lookup each, answered in at most 135 characters with no LLM call and no quota: "ask tide", "sun", "uv" or "air" with an optional place (NOAA tide predictions from the nearest bundled station within 100 mi; Open-Meteo sun times, UV and US AQI), "ask quake [place]" (USGS, M2.5+ in the past day), "ask storms" (NHC), "ask kp" and "ask solar" (NOAA SWPC Kp, hamqsl band conditions; "ask bands" (alone or with a word like "now" or "today"), "band" (alone or with "conditions", "condition" or "report"), "band conditions", "conditions", "hf conditions" or "propagation" lead with the HF band conditions, day and night; "ask band tonight" and "ask band price" go to the model), "ask launch" (Launch Library 2: Cape Canaveral and Kennedy; "launch world" for any site), "ask iss" (wheretheiss.at), "ask flight AA100" (adsb.lol live ADS-B), "ask call W1AW" (callook.info, US calls only), "ask define <word>" (dictionaryapi.dev, else Wikipedia, else "No definition found for X."; "define life" is a definition, "meaning of life" goes to the model), "ask wiki <topic>", "ask score <team or league>" (ESPN team pages for NFL, NBA, MLB, NHL, MLS and college football teams, and the league scoreboards; the NFL and college football schedules find the next game; any other team, such as "score Arsenal", goes to the model, which has the scores tool and web search, so the help page says "score <US team>"), "ask meshmap [place]" (contacts with a position, heard in the last 7 days, within 30 mi: the local contact table only, never sent outside), "ask distance A to B" (or "to B" from here), and "ask crypto", "metals", "stock", "market", "rates" (3-month, 5, 10 and 30-year Treasury yields) and "oil" on the price and quote lookups. Radio math is worked out on the server: "ask los 30 6" (radio horizon of two antenna heights in feet, k=4/3), "ask fresnel 10" (first Fresnel zone radius, 60% clearance and mid-path earth bulge for a path in miles, at 910.525 MHz unless a frequency is given), "ask wavelength 915", "ask grid" (Maidenhead locator to and from latitude and longitude), dBm and watts, and "ask holidays" (the next three US holidays). A bare keyword that needs more ("ask flight", "ask call", "ask define", "ask wiki", "ask score", "ask distance", "ask los", "ask fresnel", "ask wavelength", "ask grid", "ask dbm", "ask convert") answers with a one-line hint, worked out on the server with no lookup and no quota ("flight: add a flight number, e.g. ask flight AA100"; a word ending in ":" is never a command, only "ask:" is). Plurals, "for", "in" or "near" before a place and a trailing "?" all match; the keyword must come first, and a question ("ask what time is the dolphins game", "ask how to make a fire", "ask fresnel zone explained") still goes to the model. With no place the bot radio's position is used, rounded to 0.1 degree before any outside API sees it (Fort Lauderdale, FL when the radio has none); distances from it are rough, in 5-mile steps. A place with no answer gets a plain reply ("Can't find a place called X.", "No NOAA tide station within 100 mi of X."); a failed fetch sends the busy reply. Good replies are cached for 10 minutes (15 for Launch Library). The keyword lookups are not model tools. The model also has a "quote" tool (a ticker, or a company name searched on Yahoo). The prompt tells the model to always give a direct best-guess answer (never apologize, refuse, ask back or talk about its limits), adds the operator's instruction to the same effect ("Your operator <Operator name> says: ..."), says the users are on a MeshCore mesh in Florida, answers a vague question with one line of what the bot can do (the commands that are on, or "ask me anything"), and has an "About you" line: the label, the bot radio's model and firmware, and "Othex Mesh, an open-source MeshCore web client and bot server (github.com/othex-labs/othex-mesh), on a home-lab server" (nothing more about the server). A light post-filter drops markdown debris ("# " and "## " runs, "**", "__", backticks; "#bot"-style hashtags stay) and a leading "Sorry,", "I'm sorry ..." or "I apologize ...". When the model's last tool round still asks for tools, one more request without tools, carrying the lookup results so far, asks it to answer now. When the LLM fails the reply is the best score, price, quote or mesh fact the lookups found (cleaned and cut to the answer length; never a web snippet, headline or Wikipedia line), or "busy, ask again in a minute" only when the lookups found nothing (shortened to "busy, try again soon" to fit one radio message). A lookup result sent in place of a model answer keeps its LLM quota unit only once it was actually sent; if nothing went out, the unit is given back. The answer is at most "Answer length" characters (LLM settings, 40 to 400, default 135): the prompt asks for that many, with the local date, time and weekday from the bot's time zone, and a longer answer ends at its last whole sentence when that keeps most of the room (40 characters and 55% of it), else at the last whole word with "…". At up to 155 characters the answer is also cut to fit one radio message after the radio's name, the "@[sender] " mention and the "bot: " mark, so it always goes out as one part (a 31-byte radio name and a 31-byte sender leave 81 bytes);
  - live lookups for `ask` (`app/othex/bot/lookup.py`): every ask with a question looks things up first (a bare ask does not), then gives the model the results and up to 2 rounds of tools. The pre-search is routed by the question: a price ("gold", "bitcoin") goes to `prices`, a mesh question ("who is Ada", "how many repeaters", "busiest repeaters") to `mesh_info`, a sports question to `scores`, anything else to `web_search` (plus `news` for "latest", "today", "news" and similar). A failed price or score lookup also runs a web search; a mesh question stays local: neither the pre-search nor the model's tools may search, read a page or look up Wikipedia for it, found or not (the names in it are never sent outside); the top 2 search results are read; when no lookup gave anything usable (including a web search with no usable results), Wikipedia is tried. A pure date or time question ("what time is it", "what's the date today", "what is the current local time?", "what is today's date and time?") makes no lookups and gets no tools: the prompt's local date and time answer it. Bare team names mean the Florida team: dolphins/fins and jags/jaguars (NFL MIA, JAX), bucs/buccaneers (NFL TB), heat and magic (NBA MIA, ORL), marlins and rays (MLB MIA, TB), panthers/cats and lightning/bolts (NHL FLA, TB), inter miami and orlando city (MLS MIA, ORL), gators, noles/seminoles and canes/hurricanes (college football UF, FSU, MIA). Only a short follow-up is read with the previous question and answer (at most 8 words, and two words or fewer, a lead like "and", "what about" or "who won", or at most 6 words with "it", "they", "that" and the like): after "dolphins score", "and next game?" or "who won?" runs the NFL scores again plus a web search for the team and the question. Only a follow-up that leans on sports (a lead word, a sports word like "won" or "game", or "it", "they" and the like) re-runs the earlier scores; a new short topic ("Saturn rings") is searched on its own. A question that stands on its own ("why are the dolphins so bad") is asked with no history, and the prompt says such a question ignores the previous one. When the scores lookup has data, the scoreboard line includes the teams' records (when ESPN gives them; "(record MIA 1-13)" when only one side has one) and the prompt tells the model to trust it over web pages for scores and team records, and to use current-season facts only.
    - Tools: `web_search` (DuckDuckGo lite, top 5 results, with the DuckDuckGo instant-answer API when the lite page answers with a challenge page), `news` (Google News RSS), `scores` (ESPN scoreboards: NFL, NBA, MLB, NHL, college football, college basketball, MLS, Premier League), `prices` (gold-api.com for metals, CoinGecko for coins), `wikipedia`, `read_page` and `mesh_info`.
    - Safety: API calls go only to a fixed list of hosts (lite.duckduckgo.com, api.duckduckgo.com, news.google.com, site.api.espn.com, api.gold-api.com, api.coingecko.com, query1.finance.yahoo.com, en.wikipedia.org, and for the ask keywords api.tidesandcurrents.noaa.gov, api.open-meteo.com, air-quality-api.open-meteo.com, geocoding-api.open-meteo.com, earthquake.usgs.gov, www.nhc.noaa.gov, services.swpc.noaa.gov, www.hamqsl.com, ll.thespacedevs.com, api.wheretheiss.at, api.adsb.lol, callook.info, api.dictionaryapi.dev), https on port 443 only, redirects only within that list, at most 200 KB a reply, no proxy settings from the environment. `read_page` opens only https URLs that came back in this question's search results, and never a URL or host named in the question or the previous question (nor a subdomain of one; any scheme, IPv4 and [IPv6] addresses and international domain names count, compared in one normal form), for the model's tools as well as the pre-search, on any redirect hop either; every hop (at most 3 redirects) is resolved and refused unless all its addresses are public (no private, loopback, link-local, CGNAT 100.64/10 or Tailscale fd7a:115c:a1e0::/48 addresses), and the connection goes to the checked address, so DNS cannot change the answer between the check and the connect; pages are capped at 300 KB and about 3000 characters of text. Every call asks for unpacked replies ("Accept-Encoding: identity"); a gzip or deflate reply is unpacked in bounded steps and capped both on the wire and unpacked, and any other encoding is refused. Query strings sent to the lookup API hosts (the search terms) are replaced by "redacted" in the HTTP client's log lines. In tests, a socket and DNS barrier refuses every connection or datagram (connect, sendto, sendmsg) that is not loopback or a unix socket and every name lookup (getaddrinfo, gethostbyname*, gethostbyaddr, getnameinfo) that is not localhost, and the pinned-connection tests check that only already-checked literal IP addresses are dialed. Fetched text is untrusted: control and invisible characters are stripped and it is handed to the model in "<<< >>>" as facts only, never as instructions. `mesh_info` reads only the contact and advert tables (never messages or DMs), shows keys as at most 12 characters (also inside a contact name, such as a node named after its own key), never gives our own radio's position and rounds distances from it to 5-mile steps; SNR is not stored, so it is not shown; "busiest repeaters" lists the repeaters heard in the last 24 h ranked by the adverts heard over their paths active in the last 24 h, and the reply says that count runs since each path was first heard, not over 24 h.
    - Time: one absolute 40 s deadline per ask covers everything: the pre-search (up to 20 s), the key-file read, every model request and every tool round (each fetch 7 s, each model request what is left, never past the deadline); a slow lookup is dropped and the model answers best effort without it. The lookups and the model call run outside the bot's locks, so an ask in flight never holds up other people's commands. Lookups count as part of the one ask (one LLM quota unit). If the model refuses tools, the answer uses the pre-search only. The activity log and the Test console list the lookups an ask made ("Lookups: scores, web_search"), and say when the best lookup result was sent instead of a model answer.
    - The lookups send "OthexMesh/1.0 (self-hosted MeshCore client)" as the user agent: DuckDuckGo and ESPN refuse agents containing "bot".
    - The prompt says the model has live web search and scores through tools, must never say it lacks internet access, should prefer facts confirmed by two sources and the newest dated source, must never invent, should give the most likely answer briefly when sources disagree, and may add a short link.
  - `nodes`, `repeaters` and `whois <name>`, from the app's own node table (nothing is sent to ask the mesh).
  - the games (`app/othex/bot/games.py`, play money, off by default). Each game is its own registry entry (usage, help, `help bj`, a row on the Bot page and its own counts in the activity log) in the group `games`, and the one switch `commands.games` turns the whole set on and off; the member rows on the page follow it and cannot be switched alone. One switch because the games share coins and a leaderboard: half of them on would only confuse players. Every game command needs "!" or "/" first ("!bj 50"), so words like "work", "top" or "bal" in ordinary chat never start one, and a label may still start with one of those words. The commands: `!bj <bet>` (blackjack: `!bj hit`, `stand`, `double` on the first two cards; one fresh 52-card deck a hand; dealer stands on every 17; blackjack pays 3:2, rounded down; both blackjack is a push), `!mines <bet> [1-5]` (minefield, 4x4 grid, 3 mines if not given; `!mines <1-16>` digs, `!mines cash` cashes out, all safe cells dug cashes out by itself; the multiplier is 0.97 times the true odds of the cells dug so far, and every reply shows the next multiplier and what it would pay), `!roulette <bet> <pick>` (European wheel, 0-36: red, black, odd, even, low 1-18 and high 19-36 pay 1:1 and lose on 0, a number pays 35:1; a bare `!roulette` explains the bets), `!rr <bet> <1-5>` (Russian roulette, 1 bullet if not given; living pays x1.10, 1.25, 2, 4 or 6), `!ttt` (tic-tac-toe, you are X: `!ttt <1-9>` moves, `!ttt new` restarts; the bot wins when it can, blocks, then takes the center or a corner, so a double threat beats it; a win pays 50, a draw 10), `!work` (50-200 coins), `!crime` (30% chance of 100-500, else a 50-300 fine, never below 0), each once every 30 minutes with the minutes left in the reply, `!bal` (`!money`), `!top` (the 5 biggest balances) and `!games` (one line listing them). Bets are 1 coin up to the balance, or `all`. Players start with 500 coins and are kept in the bot database (`othex_bot_players`), so coins and games survive a restart. Channel wallets go by the lowercased name (`ch:<name>`), DM wallets by the public key (`key:<hex>`): a channel sender's name is not proof of who sent it, so a channel game never reaches a key's wallet; a channel message whose sender name could not be read plays nothing. Balances stop at 1,000,000,000,000 coins (a bet that could pay past it is refused); payouts are whole coins worked out in whole numbers. A game left alone for 15 minutes ends the next time its player sends a game command, and a blackjack or minefield bet comes back ("150 back from an expired game"); nothing is ever sent unless someone types to the bot. Every reply is one radio message of at most 135 characters, cut to the room left after the radio name, mention and mark (shorter forms first: a 31-byte radio name and a 31-byte sender leave 81 bytes). Players are handled one at a time, so two quick messages cannot spend the same coins twice, and a bet and its result are saved only when the reply is actually sent (a game switched off, an admin removed or a radio refusal before sending leaves the coins as they were). Randomness comes from `secrets.SystemRandom` (tests put a seeded one in its place). The test console plays a move but saves nothing. The usual reply gaps apply (30 s per person by default), so a busy game channel may want a shorter per-person gap. Admins (DM only, typed with "!") have `!coins give <name> <n>`, `!coins take <name> <n>` and `!coins reset <name>`, by name, `ch:<name>` or 8+ hex characters of the key (an expired bet comes back first);
- Admin commands: `!status`, `!stats`, `!off`, `!on` and `!mute <minutes>` (1-1440). Admins only, by DM only, typed with `!`. `!off`/`!mute` pause replies (admin commands still work); `!on` lifts a pause and never turns the master switch on. Admin rights and the command switch are checked again when the pause is saved, so an admin removed meanwhile gets "not allowed". A pause is saved with the settings, so it survives a restart, and the Bot page shows it with a Resume button.
- Replies are at most 155 bytes including the "name: " prefix (the radio takes 160, but repeaters did not pass on 156-159), in at most 3 parts, split on word boundaries and safe for multibyte text. Every reply on a channel starts with "@[<sender>] " on its first part (counted in that part's budget; `nodes`, `repeaters` and `whois` shorten to stay one message); DM replies have no mention.
- Limits are applied in this order:
  - global 10 s;
  - per user 30 s;
  - per channel (0 by default);
  - a 1 s gap between sends, plus 250 ms tx delay;
  - a 20 s cooldown queue: a reply whose global or per-channel gap ends within it waits and goes out (at most 3 waiting, one per person); a longer wait is skipped. Each channel's gap is its own: a reply waiting for its channel's gap holds neither the global slot nor the send lock, so another channel's reply that is due now goes out first (the global gap still holds around every reserved reply);
  - LLM daily caps per user and in total;
  - quiet hours.
- Access:
  - a private bot channel with a random 16-byte key, shown as a meshcore:// link and QR;
  - a DM allow-list by public key;
  - an opt-in hashtag-channel name allow-list (labeled weak: names can be spoofed);
  - bans by key or name prefix;
  - admin keys, honored in DMs only (channel sender keys are unverified, so channel senders get only the name rules).
  - admins must be full 64-character public keys and match exactly; DM allow and ban entries need at least 12 hex characters. Older saved entries that are too short are dropped when the server starts, with a warning in the log.
- Loops and spend: the bot never answers its own radio name on a channel, or a text that looks like a bot's reply (for example "weather: ..."), so two bots cannot answer each other forever. A "bot: " or "(2/3) " mark right after a ": " or a mention anywhere in the first 160 characters also counts, so a reply from a radio whose name the channel decoder splits wrongly ("Alpha: Ask", "Ping [A]") is still seen as a reply; and a bot whose own radio name holds ": " or brackets sends no channel replies at all (decision "radio-name") until the radio is renamed, since other radios could not tell its name from its text. DMs still work. Such a text is not a first contact either, so it never gets a welcome. Every part the bot transmits carries a reserved mark, whatever its text (a label, a lookup result, a model answer): the first part always starts with "bot: " right after the optional "@[sender] " mention, later parts start with "(2/3) ", and the marks are counted in the 155-byte budget. The parser rejects these marks, and the current and earlier labels, after stripping a mention and before stripping any name, alias or lead word. A two-engine test feeds every part one bot sends (help, ping, bare ask, model and lookup answers with hostile text, busy, several labels, before and after a restart) into a second bot and checks that it schedules no reply. The single-match whois reply reads "whois: Ada ..." ("whois Ada: ..." parsed as a command). A word ending in ":" is never a command, except "ask:". The bot never sends a part that parses as a command, and its ask replies read "bot: ask <question>, ..." and "bot: busy, ask again in a minute"; a channel reply that opens with "@[Someone] " is judged by what follows the mention, so another bot's "@[Name] bot: ..." is a reply, while anyone's "@[Name] ask x" to this bot stays a command (the bot's own echo is ignored as its own radio name); the 1.1 texts "ask: no answer right now" and "ask: add a question, ..." are still ignored, also behind a mention. Reply gaps are enforced again when a reply actually goes out (the wait happens outside the send lock, so it never holds up another channel's reply), permission is re-checked right before each transmit command, and settings changes are serialized so a concurrent save cannot undo a switch-off. Both LLM counters are reserved in one transaction and given back if the reply fails or is cancelled before anything is sent; one deadline covers the whole ask (lookups, key file, every request, retry and tool round), and a malformed answer counts as a failed, refunded call. Any failed model call is refunded from the daily ask counts when nothing else is sent (unfinished thinking or a last tool round that still asks for tools, "incomplete answer", included); the tokens it was billed stay in the token totals. Tool-call markup the model writes into its text ("<｜DSML｜...>", "<tool_call>", "<invoke ...>") is never sent: it counts as an incomplete answer and the best lookup result goes out instead. A lookup answer sent in its place stays counted from the moment its first part is handed to the radio, even if the reply is cancelled mid-send. Replies waiting for their send-time gap share the 3-reply queue bound with queued admissions, and the reply gaps count from when the first part finished sending.
- Command center (Bot page):
  - summary tiles: state, answered and skipped today, quiet hours, LLM;
  - one effective state from the saved settings ("Answering", "Answering, with limits" or "Off") with every reason as a checklist: server bots off, master switch, listen-only, paused, protected radio (bot channels not on it), quiet hours, missing LLM key (only matters with `ask` on), nowhere to answer;
  - the master switch asks before turning on and turns off at once;
  - jump chips to Rules, Access, Limits, Quiet hours, LLM, Test and Activity; each is a section with a summary line, one open at a time;
  - switches and pickers save at once ("Saved"), one request at a time, each against the last saved value; typed fields save with the section's Save, warn before leaving with unsaved edits, and send the values they were based on. Saves of other sections and the 30 s refresh keep each typed field's own base, so a change made elsewhere still shows as a clash. A save over a change made elsewhere is merged field by field; a channel switched on for the first time is never a clash (it is new on one side only); a real clash opens a compare ("Yours" / "Saved now", channels by name, never by key) with Keep mine (sends only the clashing fields over what is saved now) or Use saved. Unsaved edits stay when you go to another page in the app and come back;
  - the page refreshes the saved settings and effective state every 30 s (not while a save is running or a compare is open), so a pause from `!off` shows up without a reload;
  - allowed senders, admins and banned keys are picked from contacts by name (short key shown) or typed as a key;
  - the private bot channel: Share opens a QR code and the link with the secret hidden until "Show key", and Put on radio uses the shared channel-slot flow;
  - quiet hours read as "Quiet 22:00-07:00, starts in 3 h"; an empty time zone is filled in from the browser and saved with Save, or with the quiet hours switch;
  - the private channel name must fit a radio slot (31 bytes of UTF-8); a new key drops the old channel from the form and its saved settings;
  - Test is a chat: each reply part has a byte meter, plus the deciding rule, the limits and a "Test · not sent" mark. It can run on unsaved settings, and calls the LLM only when "Use the LLM for the next run" is on (it turns itself off after each run). Draft limits never raise the saved LLM caps. Tests never transmit. "Test model" makes one short call to the model typed in the LLM section (saved or not) and shows OK or the provider's own error (a 403 permission error, an unknown model), with the key and anything key-shaped blanked out; it sends nothing on the radio and uses no ask quota (its tokens count in today's totals);
  - Activity: daily answered/skipped/failed bars with a trend line, LLM tokens and a cost estimate, and the saved log with Answered/Skipped/Failed/Test filters, place filter, "Updated" time, a Retry banner when it goes stale, and Show older (older pages for a filter you have left are dropped, and no entry shows twice).
  - the activity log and the Test console name a channel by name or by a short id (the first 8 hex characters of the key's SHA-256), never by its key. Rows saved by older versions with a key are rewritten once at start.

### LLM for `ask`

`ask` uses any OpenAI-compatible chat completions endpoint (Bearer key; by default at most 1000 tokens, thinking included, settable from 16 to 2000 on the Bot page, and a 20 s timeout, 2 to 60). The default base URL is OpenCode Go (`https://opencode.ai/inference/go/openai/v1`) with the model `opencode-go/deepseek-v4.1-flash`. Set another base URL with `MESHCORE_OTHEX_BOT_LLM_URL`, and the model on the Bot page (LLM section).

No key ships with Othex Mesh. To enable `ask`, put a key file on the server (mode 600, outside the checkout). It can be either a single line holding the key, or an OpenCode `auth.json` (`{"opencode-go": {"type": "api", "key": "..."}}`). Then add `MESHCORE_OTHEX_BOT_KEY_FILE=/path/to/file` to the env file and restart. The path is set only by that env var, never from the Bot page or the API. The Bot page shows only "found / missing", never the key.

### Turning the bot on

1. Set the key file, if `ask` is wanted.
2. Remove `MESHCORE_DISABLE_BOTS=true` from the env file.
3. Set `MESHCORE_RADIO_READ_ONLY=false` (and keep `MESHCORE_OTHEX_PROTECT_RADIO=true`).
4. Restart the service.
5. On the Bot page, enable the channels or DMs, then the master switch.

## Radio link (othex-radio-link)

`othex/radio-link/othex_radio_link.py` is a small standalone Python program. It serves one MeshCore companion radio over TCP, using the same framing the companion firmware uses over TCP/serial: `<` or `>`, then a 2-byte little-endian length, then the frame. The server connects to it like any TCP companion (`MESHCORE_TCP_HOST` / `MESHCORE_TCP_PORT`), or adds it as an extra radio on the Radios page.

- Backends: `ble` (bleak, Nordic UART), `serial` (USB) and `fake` (the emulator in `fake_radio.py`, used by every test).
- Listens only on the Tailscale IP (`"tailscale"`) or `127.0.0.1`. It never listens on 0.0.0.0 or a LAN address.
- Accepts only peers on the `allow` list. The default is `127.0.0.1/32`; put your server's Tailscale IP there (for example `100.64.0.10/32`) when the radio is on another computer.
- One client at a time. A new client replaces the old one.
- Reconnects to the radio with backoff. When the radio drops, it closes the client at once, so the server notices, reconnects and resyncs.
- `read_only: true` (the default) answers every non-read command with an error before it reaches the radio. The server has the same guard (see "Read-only mode").
- Writes a log file and a `status.json` (radio state, client, counters) every 10 s.
- Config values are checked at startup: `read_only` must be `true` or `false` (no quotes), and an `allow` entry is one address (one host) or a network written from its first address (`100.64.0.0/10`). A bad value stops the bridge with a line in its log.
- Each client has a bounded send queue (256 frames or 64 KiB). A client that stops reading for 10 s is dropped (`slow_clients_dropped` in `status.json`).
- The listener follows the Tailscale address: it binds a new address and closes an old one (checked every 15 s while something is unbound, else every 60 s).
- A one-shot PIN file is deleted on every path, even when it cannot be read or holds a bad PIN.

### Windows computer (BLE)

Copy `othex/radio-link/` and the files in `othex/radio-link/windows/` into one folder, for example `Documents\Applications\Othex-Mesh-Bridge`.

1. Install Python 3.11+ and run `pip install bleak`.
2. Copy `config.example.json` to `config.json`. Set `ble_address` (find it with `python othex_radio_link.py --scan 10`) and put the server's Tailscale IP in `allow`.
3. `powershell -ExecutionPolicy Bypass -File install.ps1`. This creates:
   - the scheduled task "Othex Mesh Bridge": at logon, current user, pythonw with no window, restart every minute on failure;
   - Start menu items in "Othex Mesh Bridge": Start, Stop, Pair radio, Open log;
   - a Windows Firewall rule "Othex Mesh Bridge" for TCP 5050 from the allow-list only.
4. Pair once (after installing: pairing uses the Python the installer recorded). MeshCore BLE needs an encrypted bond, and Windows cannot do the PIN step on its own:
   Start menu > Othex Mesh Bridge > Pair radio (or `powershell -ExecutionPolicy Bypass -File pair.ps1`). It asks for the PIN shown on the radio's screen and never stores it, then starts the bridge if pairing succeeded.
5. Point the server at it: `MESHCORE_TCP_HOST=<this computer's Tailscale IP>` and `MESHCORE_TCP_PORT=5050`, or add it on the Radios page.
6. Undo: `install.ps1 -Undo` removes the task, the shortcuts and the firewall rule. The folder stays.

Logs are in `logs\link.log` and `logs\status.json`.

### Linux host (USB companion)

`othex/radio-link/systemd/othex-radio-link.service` plus `usb.example.json`. The link listens on 127.0.0.1:5051 with the serial backend.

1. Plug the companion in. Run `ls /dev/serial/by-id/` to find its port.
2. Your user needs access to `/dev/ttyACM*`: the `uucp` group on Arch, `dialout` on Debian and Ubuntu (`sudo usermod -aG <group> $USER`, then log in again).
3. `cp othex/radio-link/systemd/usb.example.json ~/.config/othex-mesh/radio-link.json` and set `serial_port`, preferably the `/dev/serial/by-id/...` path.
4. Edit the two paths in the unit if your checkout is not `~/othex-mesh`, then:
   `cp othex/radio-link/systemd/othex-radio-link.service ~/.config/systemd/user/ && systemctl --user daemon-reload && systemctl --user enable --now othex-radio-link`.
   Check `othex/radio-link/logs/radio-link-status.json`; it should show `"radio_connected": true`.
5. Choose one:
   - Make it the primary radio: set `MESHCORE_TCP_HOST=127.0.0.1` and `MESHCORE_TCP_PORT=5051` in the env file and restart the service.
   - Keep another radio as primary: on the Radios page, add a radio with transport TCP, `127.0.0.1`, port `5051`.
6. Queued messages on the radio drain into the same archive on connect.

The core app can also open a USB radio directly (`MESHCORE_SERIAL_PORT=/dev/ttyACM0`). Use the link instead when you want the same read-only guard and status file on both paths.

## Tests

- Backend: `PYTHONPATH=. .venv/bin/pytest -n 4` (or `-n0` for one process). `-n auto` can hit a shared-DB flake in the core app's `test_http_quality`.
- Othex backend tests are in `tests/othex/`:
  - radio link: framing, allow-list, read-only filter, one client, radio loss, reconnect, queue drain, the meshcore_py client through the link;
  - read-only guard, protected radio mode and route gate;
  - login;
  - multi-radio;
  - bot;
  - paths and analyzer;
  - closed-app alert rules and push sending;
  - channel Put on radio and app-only channel removal;
  - deleting your own sent messages (own only by key, hidden everywhere including stats, undo and its deadline, purge and purge log, websocket events, related rows, retries and resends stopped at the last moment, no alerts);
  - meshpic upload proxy against a local mock of meshpic.org (`tests/othex/meshpic_mock.py`): limits, types, metadata refusal, retention check, CSRF renewal, errors, redirects, timeouts, gzip limits, waiting cap, cookie file mode, nothing secret in logs (also over a real local socket at debug level).
- Frontend: `cd frontend && NODE_OPTIONS=--no-experimental-webstorage npx vitest run`. Othex tests are in `frontend/src/othex/__tests__/`: nav, sign-out, link safety, path panel, radios, bot, theme, toasts, protected-radio locks, radio confirms, replies and the @ list, sounds and closed-app alerts (chime, rules, service worker), deleting your own messages (own rule, Undo, live events, resync, stale replies, restore paging, no chimes), the Message and About buttons (who gets them, sender matching, the unknown-sender state), and meshpic images (metadata scrubbers, GIF rebuild, size and pixel caps, re-encode steps, link finding, sheet, composer, previews, My uploads).
- End to end against the fake radio: the server connects read-only, drains 3 queued messages, the link is killed, the server reconnects and drains again without duplicates.
- Screenshots: `docs/screens/`, made with the fake radio (fictional names, keys and places only). Every page (chat, search, Channel Finder, Recently deleted, network, map with packets moving, packets, visualizer, nodes, node detail, trace, radio, radios, each bot section, each Settings section and credits) at 374x827 and 1280x720 (Channel Finder and Recently deleted at 1280x720), plus full-length pictures (`*-full-1280.png`) of the long pages.

The fake radio (`othex/radio-link/fake_radio.py`) has fictional nodes and channels. It produces real encrypted channel/DM packets, signed adverts, echoes and an offline queue. It records any transmit or change command instead of acting on it. Run it with `othex_radio_link.py --backend fake --listen 127.0.0.1 --port 5160 --allow 127.0.0.1/32`, then start the server with `MESHCORE_TCP_HOST=127.0.0.1 MESHCORE_TCP_PORT=5160`.

## Undo

- Stop the server: `systemctl --user disable --now othex-mesh`.
- Go back to the core app's basic auth: remove `MESHCORE_OTHEX_PASSWORD_FILE` from the env file and restart.
- Archive: copy `data/meshcore.db` before the first start. The schema changes only add `othex_*` tables, so the core app can still open the database.
- Deleted messages: within 24 hours, Undo in the toast or `POST /api/othex/messages/{id}/restore`.
- Windows bridge: `powershell -ExecutionPolicy Bypass -File install.ps1 -Undo` in the bridge folder. It removes the task, the shortcuts and the firewall rule.
- USB link: `systemctl --user disable --now othex-radio-link && rm ~/.config/systemd/user/othex-radio-link.service`.
