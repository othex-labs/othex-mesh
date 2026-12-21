Othex Mesh Bridge (othex-radio-link)

Shares the MeshCore companion radio (Bluetooth or USB) with the Othex Mesh
server over Tailscale. Only the server's Tailscale address may connect, and the
bridge refuses any command that would transmit or change the radio while
"read_only" is true in config.json.

Before:    copy config.example.json to config.json, set "ble_address", and
           put the server's Tailscale IP in "allow" (for example
           100.64.0.10/32). The example allows only 127.0.0.1.
Install:   powershell -NoProfile -ExecutionPolicy Bypass -File install.ps1
Pair once: Start menu > Othex Mesh Bridge > Pair radio (type the PIN on the radio screen;
           it is not shown). The bridge starts again only if pairing succeeded.
Start/Stop: Start menu > Othex Mesh Bridge
Log:       logs\link.log     Status: logs\status.json
Listen:    "listen" in config.json takes "tailscale" (this computer's Tailscale
           IP), a loopback address, or that Tailscale IP itself. Anything else
           (0.0.0.0, a LAN address) is refused.
Config:    "read_only" is true or false, without quotes. "allow" takes the
           server's IP (that one computer) or a network written from its first
           address (100.64.0.0/10). A bad value stops the bridge with a line in
           logs\link.log.
Undo:      powershell -NoProfile -ExecutionPolicy Bypass -File install.ps1 -Undo
Find the radio:  python othex_radio_link.py --scan 8
