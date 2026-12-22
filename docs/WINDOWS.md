# Othex Mesh on Windows

A step-by-step guide for running Othex Mesh on a Windows 10 or 11 computer, with the radio plugged in by USB, reached over Wi-Fi (TCP) or paired over Bluetooth. No programming needed: copy each command into PowerShell and press Enter.

Other systems are in the [install guide](INSTALL.md). Every setting is explained in [SETUP.md](SETUP.md) and the [full guide](OTHEX.md).

## 1. Install the tools

Open PowerShell (Start menu, type "PowerShell", press Enter) and run these one at a time. Close and reopen PowerShell after the last one so it finds the new commands.

```powershell
# Python 3.12 or newer
winget install Python.Python.3.12

# uv, the Python package manager Othex Mesh uses
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"

# Node.js LTS, to build the web pages
winget install OpenJS.NodeJS.LTS

# Git, to download and update Othex Mesh (or use the ZIP below)
winget install Git.Git
```

Check them:

```powershell
python --version   # 3.12 or newer
uv --version
node --version     # 20.19 or newer, or 22.12 or newer
git --version
```

If `uv` is "not recognized", close PowerShell and open it again.

## 2. Download Othex Mesh

With Git:

```powershell
cd $env:USERPROFILE
git clone https://github.com/othex-labs/othex-mesh.git
cd othex-mesh
```

Without Git: on https://github.com/othex-labs/othex-mesh press Code > Download ZIP, unzip it to your user folder, rename the folder to `othex-mesh`, then `cd $env:USERPROFILE\othex-mesh` in PowerShell.

## 3. Install and build

```powershell
uv sync
cd frontend
npm ci
npm run build
cd ..
```

`uv sync` creates the `.venv` folder with everything Othex Mesh needs (it downloads a matching Python by itself if yours is too old). `npm run build` makes the web pages in `frontend\dist`. Run all four lines again after each update.

## 4. Connect your radio

Pick one way. Only one may be set at a time.

### USB (a COM port)

Plug the radio in, then list the ports:

```powershell
Get-CimInstance Win32_SerialPort | Select-Object DeviceID, Caption
```

If nothing shows, open Device Manager and look under "Ports (COM & LPT)". Unplug and replug the radio to see which COM port appears. Then:

```powershell
$env:MESHCORE_SERIAL_PORT = "COM5"   # your port
```

Close any other app using the radio (the MeshCore app, a serial monitor or a flasher), or the port stays busy.

### Wi-Fi or another computer (TCP)

For a radio with Wi-Fi companion firmware, or a radio shared by the radio link:

```powershell
$env:MESHCORE_TCP_HOST = "192.168.1.50"   # the radio's address
$env:MESHCORE_TCP_PORT = "5000"           # 5050 for the radio link
```

### Bluetooth (BLE)

```powershell
$env:MESHCORE_BLE_ADDRESS = "AA:BB:CC:DD:EE:FF"   # the radio's Bluetooth address
$env:MESHCORE_BLE_PIN = "123456"                  # the PIN shown on the radio
```

The address is shown in the MeshCore app's device list. Turn Bluetooth on and keep the radio near the computer. MeshCore radios need a paired (bonded) Bluetooth link, and Windows cannot type the PIN in by itself: pair the radio once with the radio link's Pair radio helper ([Windows computer (BLE)](OTHEX.md#windows-computer-ble), step 4). If pairing gets in the way, the radio link is the easier route. To share a Bluetooth radio with a server somewhere else, use the radio link instead ([Windows computer (BLE)](OTHEX.md#windows-computer-ble)).

## 5. Choose how careful to be

Start in listen-only mode. Nothing is sent and the radio's settings are not changed. Messages waiting on the radio are still read, which takes them off it.

```powershell
$env:MESHCORE_RADIO_READ_ONLY = "true"       # receive only
$env:MESHCORE_OTHEX_PROTECT_RADIO = "true"   # once you send: keep the radio's own lists
$env:MESHCORE_DISABLE_BOTS = "true"          # the bot stays off until you want it
```

Set a login password (it asks twice):

```powershell
New-Item -ItemType Directory -Force "$env:USERPROFILE\othex" | Out-Null
$env:MESHCORE_OTHEX_PASSWORD_FILE = "$env:USERPROFILE\othex\password.hash"
.venv\Scripts\python -m app.othex.auth set-password
```

For the bot's `ask` command, put your AI key on one line in `%USERPROFILE%\othex\bot.key` (Notepad works; keep it out of the othex-mesh folder) and point to it:

```powershell
$env:MESHCORE_OTHEX_BOT_KEY_FILE = "$env:USERPROFILE\othex\bot.key"
```

No key ships with Othex Mesh. Every setting is listed in [SETUP.md](SETUP.md#environment-variables).

## 6. Run it

```powershell
.venv\Scripts\uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open http://localhost:8000 in your browser. Press Ctrl+C in PowerShell to stop it. Run a single uvicorn worker.

If you use MQTT or Home Assistant, add `--loop asyncio:SelectorEventLoop`, or the MQTT connections fail (Windows' default event loop cannot run them):

```powershell
.venv\Scripts\uvicorn app.main:app --host 127.0.0.1 --port 8000 --loop asyncio:SelectorEventLoop
```

To send later, set `MESHCORE_RADIO_READ_ONLY` to `"false"` (keep protected mode on) and restart. Take a radio backup first (Radio page > Backup).

## 7. Start it with Windows

`$env:` settings last only for that PowerShell window. To start Othex Mesh by itself, save the settings and the run line in one script, `%USERPROFILE%\othex\start-othex.ps1`. It finds its files next to itself:

```powershell
$env:MESHCORE_SERIAL_PORT = "COM5"
$env:MESHCORE_RADIO_READ_ONLY = "true"
$env:MESHCORE_OTHEX_PROTECT_RADIO = "true"
$env:MESHCORE_DISABLE_BOTS = "true"
$env:MESHCORE_OTHEX_PASSWORD_FILE = "$PSScriptRoot\password.hash"
# $env:MESHCORE_OTHEX_BOT_KEY_FILE = "$PSScriptRoot\bot.key"
Set-Location "$PSScriptRoot\..\othex-mesh"
.venv\Scripts\uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Task Scheduler (runs when you sign in):

1. Open Task Scheduler > Create Task.
2. General: name it "Othex Mesh", choose "Run only when user is logged on".
3. Triggers: New > "At log on".
4. Actions: New > Start a program. Program: `powershell.exe`. Arguments: `-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "%USERPROFILE%\othex\start-othex.ps1"`.
5. Settings: untick "Stop the task if it runs longer than".

To start it before anyone signs in, make the same task with "Run whether user is logged on or not" in step 2 (Windows asks for your password once) and the trigger "At startup" in step 3. It still runs as you, never as the system account, so the files it runs stay yours alone. Bluetooth radios need "Run only when user is logged on".

## 8. Update

```powershell
cd $env:USERPROFILE\othex-mesh
git pull
uv sync
cd frontend; npm ci; npm run build; cd ..
```

Then restart Othex Mesh. With the ZIP, download the new one, unzip it over the old folder (your `data` folder stays) and run step 3 again.

Your messages and settings are in `data\meshcore.db` inside the othex-mesh folder. Copy that file somewhere safe, with Othex Mesh stopped, to back it up.

## Other devices, the firewall and VPNs

With `--host 127.0.0.1` only this computer can open Othex Mesh, and Windows Firewall does not ask anything.

To open it from your other devices, keep it on a private network such as Tailscale, which can also give it an HTTPS address: `tailscale serve --bg 8000`, then open the `https://` address it prints. Browsers need HTTPS for sign-in from another device, push alerts and installing the app. If you instead start uvicorn with `--host 0.0.0.0`, Windows Firewall asks whether to allow Python: allow Private networks only, never Public.

Othex Mesh is not meant to face the open internet. Never forward its port on your router. Some VPN apps block your local network or route everything through the VPN, so other devices at home cannot reach it while the VPN is on; use split tunneling or "allow LAN access" in the VPN app, or reach it over Tailscale.

## Troubleshooting

- **"uv", "node" or "git" is not recognized:** close PowerShell and open it again. If it still fails, sign out of Windows and back in.
- **"running scripts is disabled on this system":** run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once, then try again.
- **"Access is denied" or "could not open port COM5":** another app has the port. Close the MeshCore app, any serial monitor or flasher, unplug and replug the radio, and check the COM number again.
- **The page says the radio is disconnected:** check that only one of `MESHCORE_SERIAL_PORT`, `MESHCORE_TCP_HOST` or `MESHCORE_BLE_ADDRESS` is set, in the same PowerShell window that runs uvicorn. Once you are signed in, http://localhost:8000/api/health shows what the server sees.
- **"Received empty packet: index out of range" with a failed contact sync at start:** restart Othex Mesh. If it keeps happening, please [open an issue](https://github.com/othex-labs/othex-mesh/issues).
- **MQTT does not connect:** add `--loop asyncio:SelectorEventLoop` to the uvicorn line (step 6).
- **Port 8000 is in use:** pick another, such as `--port 8010`, and open that one.
- **A blank page:** the web pages were not built. Run the `frontend` lines of step 3.
- **Bluetooth does not connect:** check the PIN, keep the radio close, and remove it from Windows Bluetooth settings if it was paired by hand before, then try again.

More help: [SETUP.md](SETUP.md), [README_ADVANCED.md](../README_ADVANCED.md) and [Issues](https://github.com/othex-labs/othex-mesh/issues).
