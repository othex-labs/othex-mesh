# Othex Mesh setup notes

The [README](../README.md) has the quick start and [OTHEX.md](OTHEX.md) the full guide. These are the extra details: finding the radio, every standard environment variable, and Windows.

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

###########
# Windows
###########
# In PowerShell:
Get-CimInstance Win32_SerialPort | Select-Object DeviceID, Caption

######
# WSL2
######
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
| `MESHCORE_DISABLE_BOTS` | false | Disable bot system entirely (blocks execution and config; an intermediate security precaution, but not as good as basic auth) |
| `MESHCORE_BASIC_AUTH_USERNAME` | | Optional app-wide HTTP Basic auth username; must be set together with `MESHCORE_BASIC_AUTH_PASSWORD` |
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

Before you open it to other computers with `--host 0.0.0.0`, set a login (`MESHCORE_OTHEX_PASSWORD_FILE`, see the [README](../README.md#quick-start), or Basic Auth) and use HTTPS. Anyone who can reach an open server can change its settings, bots included. `MESHCORE_DISABLE_BOTS=true` turns the bot system off completely.

On Windows (PowerShell), set environment variables as a separate statement:

```powershell
$env:MESHCORE_SERIAL_PORT="COM8" # or your COM port
$env:MESHCORE_OTHEX_PROTECT_RADIO="true"
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

> [!WARNING]
> **Windows + MQTT fanout:** Python's default Windows event loop (ProactorEventLoop) is not compatible with the MQTT libraries used by Othex Mesh. If you configure any MQTT integration, add `--loop none` to your uvicorn command:
>
> ```powershell
> uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --loop none
> ```
>
> If you forget, the app will start normally but MQTT connections will fail and you'll see a toast in the UI with this same guidance.

If you enable Basic Auth, protect the app with HTTPS. HTTP Basic credentials are not safe on plain HTTP. Also note that the app's permissive CORS policy is a deliberate trusted-network tradeoff, so cross-origin browser JavaScript is not a reliable way to use that Basic Auth gate.

The Othex settings (`MESHCORE_RADIO_READ_ONLY`, `MESHCORE_OTHEX_PROTECT_RADIO`, `MESHCORE_OTHEX_PASSWORD_FILE`, the bot's key file and the rest) are in [OTHEX.md](OTHEX.md).

## Running it as a service

[OTHEX.md](OTHEX.md#deploy) has an env file and a systemd user unit. Run a single uvicorn worker, over HTTPS, on a private network.

## More

- Reverse proxies, sub-paths, contact loading on the radio and debug logging: [README_ADVANCED.md](../README_ADVANCED.md)
- Home Assistant over MQTT: [README_HA.md](../README_HA.md)
- Tests, linting and pull requests: [CONTRIBUTING.md](../CONTRIBUTING.md)
- Live API docs once the server runs: `/docs` on your server
