# Advanced Setup And Troubleshooting

Once the backend is running, FastAPI serves interactive API docs at `/docs` on the same host and port as the web UI. For a default local launch, that is http://localhost:8000/docs.

## Remediation & Advanced Environment Variables

These are intended for diagnosing or working around radios that behave oddly, or enabling advanced functionality.

| Variable | Default | Description |
|----------|---------|-------------|
| `MESHCORE_ENABLE_MESSAGE_POLL_FALLBACK` | false | Run aggressive 10-second `get_msg()` fallback polling to check for messages ([docs](#message-poll-fallback)) |
| `MESHCORE_FORCE_CHANNEL_SLOT_RECONFIGURE` | false | Disable channel-slot reuse and force `set_channel(...)` before every channel send, on the main radio when it is neither read-only nor protected ([docs](#force-channel-slot-reconfigure)) |
| `MESHCORE_LOAD_WITH_AUTOEVICT` | false | Enable autoevict mode for contact loading ([docs](#autoevict-mode)) |
| `__CLOWNTOWN_DO_CLOCK_WRAPAROUND` | false | Highly experimental: if the radio clock is ahead of system time, try forcing the clock to `0xFFFFFFFF`, wait for uint32 wraparound, and then retry normal time sync before falling back to reboot ([docs](#clock-wraparound)) |
| `MESHCORE_ENABLE_LOCAL_PRIVATE_KEY_EXPORT` | false | Enable `GET /api/radio/private-key` to return the in-memory private key as hex for backup or migration. Only enable on a trusted network. Import via `PUT /api/radio/private-key` is always available. ([docs](#private-key-export)) |

By default the app relies on radio events plus MeshCore auto-fetch for incoming messages, and also runs a low-frequency hourly audit poll. That audit checks both:

- whether messages were left on the radio without reaching the app through event subscription
- whether the app's channel-slot expectations still match the radio's actual channel listing

If the audit finds a mismatch, you'll see an error in the application UI and your logs.

### Message Poll Fallback

If you see that warning, or if messages on the radio never show up in the app, try `MESHCORE_ENABLE_MESSAGE_POLL_FALLBACK=true` to switch that task into a more aggressive 10-second safety net.

### Force Channel Slot Reconfigure

If room sends appear to be using the wrong channel slot or another client is changing slots underneath this app, try `MESHCORE_FORCE_CHANNEL_SLOT_RECONFIGURE=true` to force the radio to validate the channel slot is valid before sending (will delay sending by ~500ms). It applies to the main radio only, and not in read-only or protected radio mode: there a channel slot is never written, and the app reads the slot before it sends. Extra radios always use the channel slots they already hold, or an empty one.

### Clock Wraparound

`__CLOWNTOWN_DO_CLOCK_WRAPAROUND=true` is a last-resort clock remediation for nodes whose RTC is stuck in the future and where rescue-mode time setting or GPS-based time is not available. It intentionally relies on the clock rolling past the 32-bit epoch boundary, which is board-specific behavior and may not be safe or effective on all MeshCore targets. Treat it as highly experimental.

### Private Key Export

`MESHCORE_ENABLE_LOCAL_PRIVATE_KEY_EXPORT=true` enables `GET /api/radio/private-key`, which returns the in-memory private key as hex for backup or migration. The key is held in memory only (exported from the radio on connect) and is never persisted to disk. While the radio starts, the request is refused (423), and the answer is marked `no-store`, so browsers and proxies do not keep it. Only enable this on a trusted network when you need to retrieve the key.

Import via `PUT /api/radio/private-key` is always available regardless of this setting — it is write-only and does not expose key material.

On the page, both are in **Radio controls** for the main radio. **Set a private key** writes a new key after you confirm it. **Show private key** (under Backup) reveals the key for 30 seconds after you confirm it, and only while the setting above is on; otherwise the server refuses. A backup downloaded there never holds the private key, whatever this setting says.

## Contact Loading Issues

Unless the radio is protected or read-only (`MESHCORE_OTHEX_PROTECT_RADIO`, `MESHCORE_RADIO_READ_ONLY`), Othex Mesh loads favorite and recently active contacts onto the main radio so that the radio can automatically acknowledge incoming DMs on your behalf. To do this, it first enumerates the radio's existing contact table, then reconciles it with the desired working set.

On BLE connections with many contacts (or radios with large contact tables from organic advertisements), the initial contact enumeration may time out. If this happens, the app will still attempt to load your favorites and recent contacts onto the radio on a best-effort basis, but without a full snapshot of what's already on the radio, some adds may be redundant or fail.

If the radio's contact table is already full (from contacts added by advertisements or another client), the app may not be able to load all desired contacts. In this case you'll see a warning that auto-DM acking may not work for all contacts. To resolve this:

- **Clear the radio's contact table** using another MeshCore client (e.g., the official companion app), then restart Othex Mesh
- **Lower the contact fill target** in Radio Settings to reduce how many contacts the app tries to load
- **Enable autoevict mode** (see below) to let the radio automatically make room
- If you don't need auto-DM acking, you can safely ignore these warnings — **sending and receiving messages is never affected**

### Autoevict Mode

Setting `MESHCORE_LOAD_WITH_AUTOEVICT=true` enables an alternative contact loading strategy that makes room on a full radio instead of giving up. It needs a main radio the app may write to: with `MESHCORE_OTHEX_PROTECT_RADIO=true` (what the service installer sets) or `MESHCORE_RADIO_READ_ONLY=true`, the app loads no contacts onto the radio on connect and leaves this preference alone. On connect, the app enables the radio's `AUTO_ADD_OVERWRITE_OLDEST` preference, which makes the radio automatically evict the oldest non-favorite contact when the contact table is full. This means:

- A full contact table rarely stops an add: the radio makes room by evicting its oldest contact that is not a favorite. An add can still fail when every contact is a favorite or the radio refuses it, and the app then says so
- The app can load contacts even when it can't enumerate the radio's existing contact table (e.g., on slow BLE connections)
- No contact removal step is needed during reconciliation

**Trade-off:** Contacts loaded by the app are not marked as radio-side favorites, so they are eviction candidates if the radio receives a new advertisement while full. In practice, freshly-loaded contacts have a recent `lastmod` timestamp and will be among the last to be evicted. If you disconnect the radio from Othex Mesh and use it standalone, your contacts will not be protected from eviction by newer advertisements.

## Sub-Path Reverse Proxy

Othex Mesh works behind a reverse proxy that serves it under a sub-path (e.g. `/meshcore/` or Home Assistant ingress). All frontend asset and API paths are relative, so they resolve correctly under any prefix.

**Requirements:**

- The proxy must ensure the sub-path URL has a **trailing slash**. If a user visits `/meshcore` (no slash), relative paths break. Most proxies handle this automatically; for Nginx, a `location /meshcore/ { ... }` block (note the trailing slash) does the right thing.
- For correct PWA install behavior, the proxy should forward `X-Forwarded-Prefix` (set to the sub-path, e.g. `/meshcore`) so the web manifest generates correct `start_url` and `scope` values. `X-Forwarded-Proto` and `X-Forwarded-Host` are also respected for origin resolution.

## HTTPS

WebGPU channel-finding requires a secure context when you are not on `localhost`.

Generate a local cert and start the backend with TLS:

```bash
openssl req -x509 -newkey rsa:4096 -keyout key.pem -out cert.pem -days 365 -nodes -subj '/CN=localhost'
export MESHCORE_OTHEX_PROTECT_RADIO=true   # keep the radio's own lists
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --ssl-keyfile=key.pem --ssl-certfile=cert.pem
```

That opens it on this computer only. For other devices in your network, set a login first, then start it on every address:

```bash
mkdir -p ~/.config/othex-mesh
export MESHCORE_OTHEX_PASSWORD_FILE=$HOME/.config/othex-mesh/password.hash
export MESHCORE_OTHEX_PROTECT_RADIO=true
uv run python -m app.othex.auth set-password
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000 --ssl-keyfile=key.pem --ssl-certfile=cert.pem
```

For Docker Compose, generate the cert, mount it into the container, and override the launch command:

```yaml
services:
  othex-mesh:
    volumes:
      - ./data:/app/data
      - ./cert.pem:/app/cert.pem:ro
      - ./key.pem:/app/key.pem:ro
    environment:
      MESHCORE_OTHEX_PASSWORD_FILE: /app/data/password.hash
      MESHCORE_OTHEX_PROTECT_RADIO: "true"
    command: uv run uvicorn app.main:app --host 0.0.0.0 --port 8000 --ssl-keyfile=/app/key.pem --ssl-certfile=/app/cert.pem
```

Every page asks for a password then. Set it once after the first start: `sudo docker compose exec othex-mesh /app/.venv/bin/python -m app.othex.auth set-password`.

Accept the browser warning, or use [mkcert](https://github.com/FiloSottile/mkcert) for locally-trusted certs.

## Systemd Service

On Linux systems, this is the recommended installation method if you want Othex Mesh set up as a persistent systemd service that starts automatically on boot and restarts automatically if it crashes. Run the installer script from the repo root. It runs as your current user, installs from wherever you cloned the repo, and prints a quick-reference cheatsheet when done — no separate service account or path juggling required.

```bash
bash scripts/setup/install_service.sh
```

The installer asks who may open the app. The default is only this computer (`127.0.0.1`). If you allow other computers on your network, set the login it offers, and use HTTPS: anyone who can reach an open server can read your messages and change its settings.

You can also rerun the script later to change transport, network access, bot, or auth settings. It asks every question again, so choose the network again if other computers use the app. If the service is already running, the installer stops it, rewrites the unit file, reloads systemd, and starts it again with the new configuration.

The login and a Bluetooth PIN are kept in a file of their own that only root can read (`/etc/<service>-secrets.env`, or `/etc/<service>-secrets-2.env` after another run: they take turns, so the running service keeps its login until the new one is complete), not in the unit file, which everybody on the computer can read. An older installation is changed over when you run the installer again. When the installer cannot read the service file of the earlier run, it stops before it installs, stops or writes anything.

## Debug Logging And Bug Reports

If you're experiencing issues or opening a bug report, please start the backend with debug logging enabled. Debug mode provides a much more detailed breakdown of radio communication, packet processing, and other internal operations, which makes it significantly easier to diagnose problems.

```bash
MESHCORE_LOG_LEVEL=DEBUG MESHCORE_RADIO_READ_ONLY=true uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Only the app's own messages get more detailed: the libraries it uses keep to INFO, because at DEBUG they log whole requests, sign-ins included. The log still holds radio traffic, names and keys of nodes, so look through it before you share it.

It listens only, as set here: it sends nothing and changes no setting. Messages waiting on the radio are still read, which takes them off it. Leave `MESHCORE_RADIO_READ_ONLY` out when the problem is about sending or about a radio setting.

You can also navigate to `/api/debug` (or go to Settings -> About -> "Open debug support snapshot" at the bottom). This debug block contains information about the operating environment, expectations around keys and channels, and radio status. It also includes the most recent logs. **The part before the logs has no keys, passwords, Bluetooth PIN, radio name, position or channel names. It does have the names of your bots, the path of the database and how the radio is connected (serial port, network address or Bluetooth address), and SHA-256 hashes of the contact and channel keys on which the radio and the app differ. The logs may contain channel names, node names or channel keys, but never your private key, and the app writes no message texts and no search words there (an error in the code of a bot of your own may quote some). Look it over before you post it in public.** If you do not wish to include this information, copy up to the `STOP COPYING HERE` marker in the debug body.

## Development Notes

For day-to-day development, see [CONTRIBUTING.md](CONTRIBUTING.md).

Windows note: an intermittent startup problem, `"Received empty packet: index out of range"` with a failed contact sync, has been seen on Windows. It usually clears on a restart. If you can reproduce it or know the cause, please open an issue at https://github.com/othex-labs/othex-mesh/issues.
