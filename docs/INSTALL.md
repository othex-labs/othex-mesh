# Install Othex Mesh

Step-by-step guides for every system Othex Mesh runs on. Pick yours, follow it top to bottom, then read [Common to every system](#common-to-every-system) for passwords, updates and backups.

## Your system

| Your system | Guide |
| --- | --- |
| Ubuntu, Debian, Raspberry Pi OS (64-bit) | [Ubuntu, Debian and Raspberry Pi OS](#ubuntu-debian-and-raspberry-pi-os) |
| Arch Linux and its relatives | [Arch Linux](#arch-linux) |
| macOS | [macOS](#macos) |
| Windows 10 or 11 | [Windows guide](WINDOWS.md) |
| Any Linux host with Docker | [Docker](#docker) |

Every guide needs the same few things: Python 3.11 or newer, the [uv](https://docs.astral.sh/uv/) package manager, Node.js 20.19+ or 22.12+ to build the web pages (Docker and the release zips have them built), Git, and a MeshCore companion radio on USB, Wi-Fi (TCP) or Bluetooth. Every setting is explained in [SETUP.md](SETUP.md), and the [full guide](OTHEX.md) covers what each part does.

## Ubuntu, Debian and Raspberry Pi OS

For Ubuntu 22.04 or newer and Debian 12 or newer. On a Raspberry Pi use the 64-bit Raspberry Pi OS (a Pi 3, 4 or 5). Building the web pages there takes a few minutes.

### Packages

```bash
sudo apt update
sudo apt install -y git curl ca-certificates
```

### Python 3.11 or newer

```bash
python3 --version
```

Debian 12, Raspberry Pi OS 12 and Ubuntu 24.04 ship 3.11 or newer. On an older system (Ubuntu 22.04 has 3.10) nothing else is needed: `uv sync` below downloads a matching Python by itself.

### uv

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
source ~/.local/bin/env    # or open a new terminal
uv --version
```

### Node.js

The Node.js in apt is often too old. Use NodeSource:

```bash
curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
sudo apt install -y nodejs
node --version    # 22.12 or newer
```

Or nvm, which installs into your home folder without sudo:

```bash
curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.3/install.sh | bash
source ~/.nvm/nvm.sh    # or open a new terminal
nvm install 22
```

### Download and build

```bash
cd ~
git clone https://github.com/othex-labs/othex-mesh.git
cd othex-mesh
uv sync
cd frontend && npm ci && npm run build && cd ..
```

`uv sync` creates `.venv` with everything the server needs. `npm run build` makes the web pages in `frontend/dist`.

Without Node.js: every release on the [Releases page](https://github.com/othex-labs/othex-mesh/releases) has a zip, `othex-mesh-prebuilt-frontend-v<version>-<commit>.zip`, with the web pages already built. Unzip it, `cd othex-mesh`, run `uv sync` and skip the npm line; Othex Mesh serves the pages from `frontend/prebuilt`. To update, unzip the next release over it (your `data` folder stays).

### Serial port access

A USB radio shows up as `/dev/ttyACM0` or `/dev/ttyUSB0`. To open it without sudo, join the `dialout` group, then log out and back in (or reboot):

```bash
ls /dev/ttyACM* /dev/ttyUSB*
sudo usermod -aG dialout $USER
```

`ls -l /dev/serial/by-id/` shows a name that stays the same when you plug the radio into another port. Skip this step for a Wi-Fi (TCP) radio.

### First run

Start in listen-only mode: nothing is sent and the radio's settings are not changed. Messages waiting on the radio are still read, which takes them off it.

```bash
mkdir -p ~/.config/othex-mesh
export MESHCORE_SERIAL_PORT=/dev/ttyACM0     # or MESHCORE_TCP_HOST=... and MESHCORE_TCP_PORT=5000
export MESHCORE_RADIO_READ_ONLY=true
export MESHCORE_OTHEX_PROTECT_RADIO=true
export MESHCORE_DISABLE_BOTS=true
export MESHCORE_OTHEX_PASSWORD_FILE=$HOME/.config/othex-mesh/password.hash
.venv/bin/python -m app.othex.auth set-password
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open http://localhost:8000 and sign in. Press Ctrl+C to stop it. On a Raspberry Pi without a screen, open it from your computer through an SSH tunnel (`ssh -L 8000:localhost:8000 pi@raspberrypi.local`, then http://localhost:8000), or see [Other devices](#other-devices-and-the-private-network-warning).

### Start at boot (systemd)

Save the settings in an env file:

```bash
cat > ~/.config/othex-mesh/othex-mesh.env <<'EOF'
MESHCORE_SERIAL_PORT=/dev/ttyACM0
MESHCORE_RADIO_READ_ONLY=true
MESHCORE_OTHEX_PROTECT_RADIO=true
MESHCORE_DISABLE_BOTS=true
EOF
echo "MESHCORE_OTHEX_PASSWORD_FILE=$HOME/.config/othex-mesh/password.hash" >> ~/.config/othex-mesh/othex-mesh.env
chmod 600 ~/.config/othex-mesh/othex-mesh.env
```

Then a user service, `~/.config/systemd/user/othex-mesh.service`:

```bash
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/othex-mesh.service <<'EOF'
[Unit]
Description=Othex Mesh
After=network-online.target

[Service]
WorkingDirectory=%h/othex-mesh
EnvironmentFile=%h/.config/othex-mesh/othex-mesh.env
ExecStart=%h/othex-mesh/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
Restart=always

[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
systemctl --user enable --now othex-mesh
sudo loginctl enable-linger $USER    # keep it running after you log out
journalctl --user -u othex-mesh -f   # follow the log
```

For HTTPS with your own certificate on port 8444, see the [Deploy](OTHEX.md#deploy) section of the full guide.

## Arch Linux

The same steps as [Ubuntu, Debian and Raspberry Pi OS](#ubuntu-debian-and-raspberry-pi-os) with these changes.

Packages (Python, uv and Node.js are all current in the Arch repositories):

```bash
sudo pacman -Syu --needed git python uv nodejs npm
python --version
```

Serial port access uses the `uucp` group instead of `dialout`. Log out and back in afterwards:

```bash
sudo usermod -aG uucp $USER
```

Then follow [Download and build](#download-and-build), [First run](#first-run) and [Start at boot](#start-at-boot-systemd).

The AUR package `remoteterm-meshcore` is a different app, not Othex Mesh. Install Othex Mesh from this repository as shown above.

## macOS

<!-- not yet tested on a real Mac -->

Install the Apple command line tools and [Homebrew](https://brew.sh), then the tools:

```bash
xcode-select --install
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
brew install git uv node
python3 --version    # uv downloads a matching Python if this is older than 3.11
```

Download and build:

```bash
cd ~
git clone https://github.com/othex-labs/othex-mesh.git
cd othex-mesh
uv sync
cd frontend && npm ci && npm run build && cd ..
```

A USB radio shows up as `/dev/cu.usbmodem...` or `/dev/cu.usbserial-...`. No group is needed:

```bash
ls /dev/cu.usbmodem* /dev/cu.usbserial*
```

Run it the same way as [First run](#first-run), with your port:

```bash
mkdir -p ~/.config/othex-mesh
export MESHCORE_SERIAL_PORT=/dev/cu.usbmodem101
export MESHCORE_RADIO_READ_ONLY=true
export MESHCORE_OTHEX_PROTECT_RADIO=true
export MESHCORE_DISABLE_BOTS=true
export MESHCORE_OTHEX_PASSWORD_FILE=$HOME/.config/othex-mesh/password.hash
.venv/bin/python -m app.othex.auth set-password
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open http://localhost:8000.

To start it when you sign in (optional), save this as `~/Library/LaunchAgents/com.othex.mesh.plist`, replacing `YOU` with your user name and the port with yours:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.othex.mesh</string>
  <key>WorkingDirectory</key><string>/Users/YOU/othex-mesh</string>
  <key>ProgramArguments</key>
  <array>
    <string>/Users/YOU/othex-mesh/.venv/bin/uvicorn</string>
    <string>app.main:app</string>
    <string>--host</string><string>127.0.0.1</string>
    <string>--port</string><string>8000</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>MESHCORE_SERIAL_PORT</key><string>/dev/cu.usbmodem101</string>
    <key>MESHCORE_RADIO_READ_ONLY</key><string>true</string>
    <key>MESHCORE_OTHEX_PROTECT_RADIO</key><string>true</string>
    <key>MESHCORE_DISABLE_BOTS</key><string>true</string>
    <key>MESHCORE_OTHEX_PASSWORD_FILE</key><string>/Users/YOU/.config/othex-mesh/password.hash</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardErrorPath</key><string>/Users/YOU/Library/Logs/othex-mesh.log</string>
</dict>
</plist>
```

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.othex.mesh.plist
launchctl bootout gui/$(id -u)/com.othex.mesh    # to stop it again
```

## Windows

Follow the step-by-step [Windows guide](WINDOWS.md). It covers the tools, COM ports, Bluetooth, starting with Windows and the firewall.

## Docker

For a Linux host with Docker Engine and the Compose plugin ([install Docker](https://docs.docker.com/engine/install/)). The image has the web pages built in, so Node.js is not needed. It runs on x86-64 and 64-bit ARM, Raspberry Pi included.

### Set it up

```bash
git clone https://github.com/othex-labs/othex-mesh.git
cd othex-mesh
bash scripts/setup/install_docker.sh
sudo docker compose up -d --build
sudo docker compose logs -f
```

The setup script asks how to reach the radio, whether to turn on HTTPS and a few more questions, and writes `docker-compose.yml` (kept out of Git, readable only by you). It builds the image from your copy of the code.

The container answers on every address of the host, so the password login is on from the first start: every page asks for a password, and nothing works until one is set. Set it now (at least 8 characters) and restart:

```bash
sudo docker compose exec othex-mesh /app/.venv/bin/python -m app.othex.auth set-password
sudo docker compose restart
```

### The published image

To skip the build, use the image published for every release, `ghcr.io/othex-labs/othex-mesh` (x86-64 and 64-bit ARM). `docker-compose.example.yml` uses it; copy it and edit the radio lines:

```bash
cp docker-compose.example.yml docker-compose.yml
sudo docker compose pull
sudo docker compose up -d
```

Then set the login password the same way as above.

`:latest` is the newest release, `:edge` follows the `main` branch and a version such as `:1.2.3` stays put. To build from the folder instead, replace the `image:` line with `build: .`.

### Reach the radio

- USB (serial passthrough): the `devices:` line maps the radio into the container, for example `/dev/serial/by-id/usb-...-if00:/dev/meshcore-radio`, with `MESHCORE_SERIAL_PORT: /dev/meshcore-radio`. A by-id name that contains `:` cannot be written there; use the `/dev/ttyACM0` name it points to (the setup script does this for you).
- Wi-Fi or the radio link (TCP): remove the `devices:` lines and the `MESHCORE_SERIAL_PORT` line, and set `MESHCORE_TCP_HOST` and `MESHCORE_TCP_PORT` (5000 for a Wi-Fi radio, 5050 or 5051 for the [radio link](OTHEX.md#radio-link-othex-radio-link)). Inside the container `127.0.0.1` is the container itself, so use the address of the computer the radio is on.
- Bluetooth from inside a container needs host-specific changes. The radio link on the host, reached over TCP, is easier.

### Rootful or rootless Docker

Serial passthrough needs rootful Docker (the usual install, run with `sudo`). Rootless Docker usually cannot open the radio's device; reach the radio over TCP instead. The container runs as root by default, so files in `./data` belong to root; the setup script can run it as your user instead, which can make serial access harder.

### Your data

`./data` next to `docker-compose.yml` is mounted as `/app/data` in the container. The database is `./data/meshcore.db`, and the session for shared pictures is `./data/meshpic-session.json`. Remove the container as often as you like; your messages and settings stay in `./data`.

### HTTPS

When you let the setup script make a self-signed certificate, Othex Mesh serves HTTPS on port 8444: open `https://<host address>:8444` and accept the certificate warning once. Without it, it serves plain HTTP on port 8000. Signing in then works only at `http://localhost:8000` on that computer, or through an SSH tunnel to it (`ssh -L 8000:localhost:8000 you@host`), because browsers keep the login only over HTTPS or on localhost.

To use your own certificate, mount it and start uvicorn with it in `docker-compose.yml`:

```yaml
    ports:
      - "8444:8444"
    volumes:
      - ./data:/app/data
      - ./certs:/app/certs:ro
    command: ["uv", "run", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8444",
              "--ssl-certfile", "/app/certs/server.crt", "--ssl-keyfile", "/app/certs/server.key"]
```

### Settings in an env file

Keep other settings, such as listen-only mode or a bot key file, out of `docker-compose.yml` in an env file next to it, `othex-mesh.env` (also kept out of Git):

```bash
cat > othex-mesh.env <<'EOF'
MESHCORE_RADIO_READ_ONLY=true
EOF
chmod 600 othex-mesh.env
```

Add `env_file: othex-mesh.env` under `othex-mesh:` in `docker-compose.yml` (a value under `environment:` wins over the same one in the env file), then apply it:

```bash
sudo docker compose up -d
```

### Update with Docker

From 1.2.0 or older, and only if you shared pictures through meshpic.org: their session was kept inside the container, which an update replaces. Copy it to your data folder first, or the pictures you shared so far no longer show under your uploads:

```bash
sudo docker compose exec -T othex-mesh sh -c 'cp -p ~/.config/othex-mesh/meshpic-session.json /app/data/'
```

With an image you build (the setup script):

```bash
git pull
sudo docker compose up -d --build
```

With the published image:

```bash
sudo docker compose pull
sudo docker compose up -d
```

## Common to every system

### Where your data lives

- Messages, contacts, channels and settings: `data/meshcore.db` inside the othex-mesh folder (`./data` with Docker). `MESHCORE_DATABASE_PATH` moves it.
- The login password hash and its session files: the file `MESHCORE_OTHEX_PASSWORD_FILE` names, plus `.session-key` and `.revoked` next to it.
- The bot's AI key: the file `MESHCORE_OTHEX_BOT_KEY_FILE` names.
- The session for pictures shared through meshpic.org: `~/.config/othex-mesh/meshpic-session.json` (`./data/meshpic-session.json` with Docker). `MESHCORE_OTHEX_MESHPIC_STATE` moves it.

### First-run password

With `MESHCORE_OTHEX_PASSWORD_FILE` set, every page asks for a password. Until one is set, the sign-in page says "No password is set yet". Set or change it on the server, at least 8 characters, with the same setting in place:

```bash
.venv/bin/python -m app.othex.auth set-password
```

It asks twice, or reads one line from standard input. Changing it signs out every device.

### The bot key file

The bot's `ask` command uses an AI service with your own key. No key ships with Othex Mesh. Put the key on one line in a file outside the othex-mesh folder, readable only by you, and point to it:

```bash
nano ~/.config/othex-mesh/bot.key
chmod 600 ~/.config/othex-mesh/bot.key
export MESHCORE_OTHEX_BOT_KEY_FILE=$HOME/.config/othex-mesh/bot.key
```

The bot stays off until you turn it on; see [The bot](../README.md#the-bot).

### Update

```bash
cd ~/othex-mesh
git pull
uv sync
cd frontend && npm ci && npm run build && cd ..
```

Then restart Othex Mesh (`systemctl --user restart othex-mesh` with the service above). With Docker, see [Update with Docker](#update-with-docker).

### Backup

Stop Othex Mesh and copy `data/meshcore.db` somewhere safe. To copy it while it runs, make a consistent snapshot instead:

```bash
.venv/bin/python -c "import sqlite3; sqlite3.connect('data/meshcore.db').backup(sqlite3.connect('meshcore-backup.db'))"
```

Keep the password files and the bot key with it if you want to restore everything. The radio's own settings are backed up from the app (Radio page > Backup).

### Other devices and the private-network warning

The Linux, macOS and Windows guides start Othex Mesh on `127.0.0.1`, so only that computer can open it. Docker publishes its port on every address of the host, with the password login on from the first start. To open it from your other devices, keep it on a private network such as [Tailscale](https://tailscale.com): `tailscale serve --bg 8000` gives it an HTTPS address on your tailnet. Or serve it over HTTPS yourself on port 8444 ([Quick start](../README.md#quick-start) and [TLS](OTHEX.md#tls-and-the-ca-download)). Browsers need HTTPS on other devices for sign-in, push alerts and installing the app.

Othex Mesh is not meant to face the open internet. Never forward its port on your router, and set a login password before anyone else can reach it: an open server lets anyone change its settings and send on your radio.
