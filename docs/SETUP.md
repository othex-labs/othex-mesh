# Othex Mesh setup notes

The [install guide](INSTALL.md) has step-by-step setup for each system, the [README](../README.md#quick-start) the quick start and [OTHEX.md](OTHEX.md) the full guide. This page is the reference: finding the radio and every environment variable. Windows has [its own guide](WINDOWS.md).

## Finding your radio

You need Python 3.11+, Node.js 20.19+ or 22.12+, the [uv](https://astral.sh/uv) package manager (or a plain venv), and a MeshCore companion radio on USB serial, TCP or BLE.

<details>
<summary>Finding your serial port</summary>

```bash
#######
# Linux
#######
ls /dev/ttyUSB* /dev/ttyACM*

#######
# macOS
#######
ls /dev/cu.usbserial-* /dev/cu.usbmodem*

######
# WSL2
######
# Windows (COM ports): see docs/WINDOWS.md
# Run this in an elevated PowerShell (not WSL) window
winget install usbipd
# restart console
# then find device ID
usbipd list
# make device shareable
usbipd bind --busid 3-8 # (or whatever the right ID is)
# attach device to WSL (run this each time you plug in the device)
usbipd attach --wsl --busid 3-8
# device will appear in WSL as /dev/ttyUSB0 or /dev/ttyACM0
```
</details>

## Environment variables

Only one transport may be active at a time. If multiple are set, the server will refuse to start.

| Variable | Default | Description |
|----------|---------|-------------|
| `MESHCORE_SERIAL_PORT` | (auto-detect) | Serial port path |
| `MESHCORE_SERIAL_BAUDRATE` | 115200 | Serial baud rate |
| `MESHCORE_TCP_HOST` | | TCP host (mutually exclusive with serial/BLE) |
| `MESHCORE_TCP_PORT` | 5000 | TCP port |
| `MESHCORE_BLE_ADDRESS` | | BLE device address (mutually exclusive with serial/TCP) |
| `MESHCORE_BLE_PIN` | | BLE PIN (required when BLE address is set) |
| `MESHCORE_LOG_LEVEL` | INFO | `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `MESHCORE_DATABASE_PATH` | `data/meshcore.db` | SQLite database path |
| `MESHCORE_DISABLE_BOTS` | false | No bot runs or answers, and Python-code bots cannot be added or changed. The Othex bot's settings can still be edited and tried in its test console; Test model asks the AI service once. A login protects better than this |
| `MESHCORE_BASIC_AUTH_USERNAME` | | Optional app-wide HTTP Basic auth username, without a colon (`:`); must be set together with `MESHCORE_BASIC_AUTH_PASSWORD` |
| `MESHCORE_BASIC_AUTH_PASSWORD` | | Optional app-wide HTTP Basic auth password; must be set together with `MESHCORE_BASIC_AUTH_USERNAME` |
| `MESHCORE_VAPID_SUBJECT` | `mailto:noreply@meshcore.local` | Subject (`sub`) claim for Web Push VAPID tokens; must be a `mailto:` or `https:` contact. Apple's push service rejects the default `.local` domain, so iOS/Safari users must set this to a real address (e.g. `mailto:you@example.com`). |

Common launch patterns. They keep the radio's own lists safe and listen on this computer only:

```bash
export MESHCORE_OTHEX_PROTECT_RADIO=true

# Serial (explicit port)
MESHCORE_SERIAL_PORT=/dev/ttyUSB0 uv run uvicorn app.main:app --host 127.0.0.1 --port 8000

# TCP
MESHCORE_TCP_HOST=192.168.1.100 MESHCORE_TCP_PORT=5000 uv run uvicorn app.main:app --host 127.0.0.1 --port 8000

# BLE
MESHCORE_BLE_ADDRESS=AA:BB:CC:DD:EE:FF MESHCORE_BLE_PIN=123456 uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Before you open it to other computers with `--host 0.0.0.0`, set a login (`MESHCORE_OTHEX_PASSWORD_FILE`, see the [README](../README.md#quick-start), or Basic Auth) and use HTTPS. Anyone who can reach an open server can change its settings, bots included. `MESHCORE_DISABLE_BOTS=true` stops every bot from running and answering.

On Windows, the [Windows guide](WINDOWS.md) shows how to set these in PowerShell, and why MQTT needs `--loop asyncio:SelectorEventLoop` there.

If you enable Basic Auth, protect the app with HTTPS. HTTP Basic credentials are not safe on plain HTTP. Also note that the app's permissive CORS policy is a deliberate trusted-network tradeoff, so cross-origin browser JavaScript is not a reliable way to use that Basic Auth gate.

### Othex settings

| Variable | Default | Description |
|----------|---------|-------------|
| `MESHCORE_RADIO_READ_ONLY` | false | Listen only: never transmit and never change the radio's settings, contacts or channels. Messages waiting on the radio are still read, which takes them off it. Start with `true`. |
| `MESHCORE_OTHEX_PROTECT_RADIO` | false | Protected mode once sending is on: the app never changes the radio's own contacts, channel slots, clock and flood scope by itself. Changes you confirm in Radio controls are still written. The quick start and the examples turn it on. |
| `MESHCORE_OTHEX_PASSWORD_FILE` | | Path of the password hash file. Setting it turns on password login; set the password with `.venv/bin/python -m app.othex.auth set-password`. |
| `MESHCORE_OTHEX_CA_CERT_PATH` | | Your private CA certificate, offered for download at `/othex/ca.crt` ([TLS](OTHEX.md#tls-and-the-ca-download)). |
| `MESHCORE_OTHEX_BOT_KEY_FILE` | | File holding the AI key for the bot's `ask` (mode 600, outside the checkout). No key ships. |
| `MESHCORE_OTHEX_BOT_LLM_URL` | OpenCode Go | Base URL of any OpenAI-compatible chat completions endpoint for `ask`. The model is picked on the Bot page. |
| `MESHCORE_OTHEX_MESHPIC_STATE` | `~/.config/othex-mesh/meshpic-session.json` | Where the meshpic.org image session is kept (mode 600). The container image sets it to `/app/data/meshpic-session.json`. |
| `MESHCORE_SKIP_POST_CONNECT_SYNC` | false | Skip the reads of the radio's lists after connecting (contacts, channels, the message queue), so the queue stays on the radio. This is for the main radio; the other radios always read theirs when they connect. The device details are still read, and the clock and region are set unless the radio is protected or read-only. A channel you send on takes a slot of the radio that no other channel gets; with every slot in use, sending on another channel is refused. |

The rest of the advanced settings (message poll fallback, channel slot reconfigure, autoevict, private key export) are in [README_ADVANCED.md](../README_ADVANCED.md). How each Othex setting behaves is in [OTHEX.md](OTHEX.md).

## Running it as a service

The [install guide](INSTALL.md) has a systemd user service for Linux, a launchd agent for macOS and Docker; the [Windows guide](WINDOWS.md#7-start-it-with-windows) has Task Scheduler. [OTHEX.md](OTHEX.md#deploy) has an HTTPS example. Run a single uvicorn worker, over HTTPS, on a private network.

## More

- Reverse proxies, sub-paths, contact loading on the radio and debug logging: [README_ADVANCED.md](../README_ADVANCED.md)
- Home Assistant over MQTT: [README_HA.md](../README_HA.md)
- Tests, linting and pull requests: [CONTRIBUTING.md](../CONTRIBUTING.md)
- Live API docs once the server runs: `/docs` on your server
