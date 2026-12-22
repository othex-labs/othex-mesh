"""Fake MeshCore companion radio for tests and demos.

Speaks the companion protocol (frames without the '<'/'>' header; the link adds
those) closely enough for meshcore_py / Othex Mesh: self info, device query,
contacts, channel slots, offline message queue (SYNC_NEXT_MESSAGE), private key
export, stats, battery, plus pushed RX log packets that are real MeshCore
packets: signed adverts, AES group texts and DMs, carried over multi-hop paths
through fake repeaters (1- and 2-byte path hashes), with echoes.

Every command that would transmit or change settings is recorded in
`self.transmitted` / `self.changed` so tests can prove a read-only setup never
sent anything.

All node names here are fictional. Needs pynacl + pycryptodome.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import random
import struct
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import nacl.bindings
import nacl.signing
from Crypto.Cipher import AES

PUBLIC_KEY = bytes.fromhex("8b3387e9c5cdea6ac9e5edbaa115cd72")


def hashtag_key(name: str) -> bytes:
    return hashlib.sha256(name.encode()).digest()[:16]


# command codes
CMD = {
    "APP_START": 1,
    "SEND_TXT_MSG": 2,
    "SEND_CHANNEL_TXT_MSG": 3,
    "GET_CONTACTS": 4,
    "GET_DEVICE_TIME": 5,
    "SET_DEVICE_TIME": 6,
    "SEND_SELF_ADVERT": 7,
    "SET_ADVERT_NAME": 8,
    "ADD_UPDATE_CONTACT": 9,
    "SYNC_NEXT_MESSAGE": 10,
    "SET_RADIO_PARAMS": 11,
    "SET_RADIO_TX_POWER": 12,
    "RESET_PATH": 13,
    "SET_ADVERT_LATLON": 14,
    "REMOVE_CONTACT": 15,
    "SHARE_CONTACT": 16,
    "EXPORT_CONTACT": 17,
    "IMPORT_CONTACT": 18,
    "REBOOT": 19,
    "GET_BATT_AND_STORAGE": 20,
    "SET_TUNING_PARAMS": 21,
    "DEVICE_QUERY": 22,
    "EXPORT_PRIVATE_KEY": 23,
    "IMPORT_PRIVATE_KEY": 24,
    "SEND_RAW_DATA": 25,
    "SEND_LOGIN": 26,
    "SEND_STATUS_REQ": 27,
    "HAS_CONNECTION": 28,
    "LOGOUT": 29,
    "GET_CONTACT_BY_KEY": 30,
    "GET_CHANNEL": 31,
    "SET_CHANNEL": 32,
    "SEND_TRACE_PATH": 36,
    "SET_DEVICE_PIN": 37,
    "SET_OTHER_PARAMS": 38,
    "SEND_TELEMETRY_REQ": 39,
    "GET_CUSTOM_VARS": 40,
    "SET_CUSTOM_VAR": 41,
    "GET_ADVERT_PATH": 42,
    "GET_TUNING_PARAMS": 43,
    "SEND_BINARY_REQ": 50,
    "FACTORY_RESET": 51,
    "SEND_PATH_DISCOVERY_REQ": 52,
    "SET_FLOOD_SCOPE_KEY": 54,
    "SEND_CONTROL_DATA": 55,
    "GET_STATS": 56,
    "SEND_ANON_REQ": 57,
    "SET_AUTOADD_CONFIG": 58,
    "GET_AUTOADD_CONFIG": 59,
    "GET_ALLOWED_REPEAT_FREQ": 60,
    "SET_PATH_HASH_MODE": 61,
    "SEND_CHANNEL_DATA": 62,
    "SET_DEFAULT_FLOOD_SCOPE": 63,
    "GET_DEFAULT_FLOOD_SCOPE": 64,
    "SEND_RAW_PACKET": 65,
    "RUN_CLI_COMMAND": 66,
}
TRANSMIT_CMDS = {2, 3, 7, 25, 26, 27, 29, 36, 39, 50, 52, 55, 57, 62, 65}
CHANGE_CMDS = {6, 8, 9, 11, 12, 13, 14, 15, 18, 19, 21, 24, 32, 37, 38, 41, 51, 54, 58, 61, 63, 66}

RESP_OK, RESP_ERR = 0, 1

ROUTE_FLOOD, ROUTE_DIRECT = 1, 2
PT_TXT_MSG, PT_ACK, PT_ADVERT, PT_GRP_TXT = 2, 3, 4, 5


def meshcore_private_key(seed: bytes) -> bytes:
    """64-byte MeshCore private key (clamped scalar || prefix) from an Ed25519 seed."""
    h = bytearray(hashlib.sha512(seed).digest())
    h[0] &= 248
    h[31] &= 63
    h[31] |= 64
    return bytes(h)


@dataclass
class Node:
    name: str
    kind: int  # 1 chat, 2 repeater, 3 room, 4 sensor
    seed: bytes
    lat: float
    lon: float
    pub: bytes = b""

    def __post_init__(self) -> None:
        self.pub = bytes(nacl.signing.SigningKey(self.seed).verify_key)

    def hash(self, size: int = 1) -> bytes:
        return self.pub[:size]

    def x25519_sk(self) -> bytes:
        return meshcore_private_key(self.seed)[:32]


def _seed_with_prefix(rng: random.Random, prefix: bytes) -> bytes:
    """Seed whose public key starts with `prefix` (cheap for 1 byte)."""
    while True:
        seed = bytes(rng.getrandbits(8) for _ in range(32))
        pub = bytes(nacl.signing.SigningKey(seed).verify_key)
        if pub.startswith(prefix):
            return seed


def build_packet(
    route: int, ptype: int, path: list[bytes], payload: bytes, hash_size: int = 1
) -> bytes:
    header = (route & 0x03) | ((ptype & 0x0F) << 2)
    hops = len(path)
    path_byte = ((hash_size - 1) << 6) | hops
    return bytes([header, path_byte]) + b"".join(h[:hash_size] for h in path) + payload


def _pad16(b: bytes) -> bytes:
    return b + bytes((-len(b)) % 16)


def group_text_payload(key: bytes, sender: str, text: str, ts: int, attempt: int = 0) -> bytes:
    plain = struct.pack("<IB", ts, attempt & 3) + f"{sender}: {text}".encode()
    ct = AES.new(key, AES.MODE_ECB).encrypt(_pad16(plain))
    mac = hmac.new(key + bytes(16), ct, hashlib.sha256).digest()[:2]
    return bytes([hashlib.sha256(key).digest()[0]]) + mac + ct


def shared_secret(our_scalar: bytes, their_pub: bytes) -> bytes:
    return nacl.bindings.crypto_scalarmult(
        our_scalar, nacl.bindings.crypto_sign_ed25519_pk_to_curve25519(their_pub)
    )


def dm_payload(sender: Node, dest_pub: bytes, text: str, ts: int) -> bytes:
    secret = shared_secret(sender.x25519_sk(), dest_pub)
    plain = struct.pack("<IB", ts, 0) + text.encode()
    ct = AES.new(secret[:16], AES.MODE_ECB).encrypt(_pad16(plain))
    mac = hmac.new(secret, ct, hashlib.sha256).digest()[:2]
    return dest_pub[:1] + sender.pub[:1] + mac + ct


def advert_payload(node: Node, ts: int) -> bytes:
    flags = (node.kind & 0x0F) | 0x10 | 0x80
    app = (
        bytes([flags])
        + struct.pack("<ii", int(node.lat * 1e6), int(node.lon * 1e6))
        + node.name.encode()[:20]
    )
    msg = node.pub + struct.pack("<I", ts) + app[:32]
    sig = nacl.signing.SigningKey(node.seed).sign(msg).signature
    return node.pub + struct.pack("<I", ts) + sig + app


@dataclass
class Channel:
    name: str
    key: bytes


@dataclass
class FakeRadio:
    state_path: str | None = None
    seed: int | None = None
    name: str = "Othex Test Radio"
    sink: Callable[[bytes], None] = field(default=lambda f: None)

    def __post_init__(self) -> None:
        self.rng = random.Random(self.seed if self.seed is not None else 1234)
        self.self_seed = bytes(self.rng.getrandbits(8) for _ in range(32))
        self.self_node = Node(self.name, 1, self.self_seed, 38.7712, -97.6706)
        self.prv = meshcore_private_key(self.self_seed)
        self.pub = self.self_node.pub
        self.radio = {"freq": 910525, "bw": 62500, "sf": 7, "cr": 5, "tx": 22}
        self.path_hash_mode = 1
        # the companion prefs set by command 38 (manual add, telemetry, advert
        # location, extra ACKs) and command 58 (auto-add types and max hops)
        self.other = {"manual_add": 0, "telemetry": 0, "adv_loc": 0, "multi_acks": 0}
        self.autoadd = {"config": 0, "max_hops": 0}
        self.clock_offset = 0
        self.transmitted: list[dict] = []
        self.changed: list[dict] = []
        self.queue: list[bytes] = []
        self.stats = {"recv": 0, "sent": 0, "flood_rx": 0, "direct_rx": 0}
        self.started = time.time()
        r = self.rng
        # repeaters with distinct 1-byte prefixes; chat nodes; one room
        self.repeaters = [
            Node("Harbor Hill RPT", 2, _seed_with_prefix(r, b"\x07"), 38.7790, -97.6590),
            Node("Canal Bend RPT", 2, _seed_with_prefix(r, b"\xdd"), 38.7401, -97.6501),
            Node("Sunflower Ridge RPT", 2, _seed_with_prefix(r, b"\x42"), 38.6902, -97.5803),
            Node("Bay Tower RPT", 2, _seed_with_prefix(r, b"\xc3"), 38.6203, -97.5404),
            Node("Cottonwood Edge RPT", 2, _seed_with_prefix(r, b"\x38"), 38.8504, -97.7105),
        ]
        self.chatters = [
            Node("Gull", 1, _seed_with_prefix(r, b"\x5a"), 38.7203, -97.5906),
            Node("Marlin Mike", 1, _seed_with_prefix(r, b"\x6b"), 38.6504, -97.6207),
            Node("Pelican Pat", 1, _seed_with_prefix(r, b"\x7c"), 38.8005, -97.6808),
            Node("Heron 2", 1, _seed_with_prefix(r, b"\x8d"), 38.5806, -97.5509),
        ]
        self.rooms = [Node("Reef Room", 3, _seed_with_prefix(r, b"\x9e"), 38.7001, -97.6002)]
        # radio contact table: every known node, with a learned path for one
        self.contacts: dict[bytes, dict] = {}
        for n in self.repeaters + self.chatters[:3] + self.rooms:
            self.contacts[n.pub] = {
                "node": n,
                "flags": 0,
                "out_path": b"",
                "out_path_len": 0xFF,
                "last_advert": int(time.time()) - r.randint(60, 7200),
                "lastmod": int(time.time()),
            }
        gull = self.chatters[0]
        self.contacts[gull.pub]["out_path"] = self.repeaters[0].hash(2) + self.repeaters[2].hash(2)
        self.contacts[gull.pub]["out_path_len"] = (1 << 6) | 2
        self.channels: list[Channel | None] = [None] * 8
        self.channels[0] = Channel("Public", PUBLIC_KEY)
        self.channels[1] = Channel("#test", hashtag_key("#test"))
        self.channels[2] = Channel("#bot", hashtag_key("#bot"))
        self.channels[3] = Channel("#hilltop", hashtag_key("#hilltop"))
        # three messages waiting in the offline queue from "before we connected"
        now = int(time.time())
        self._queue_channel(
            1, -18, "Pelican Pat", "anyone on tonight?", now - 600, [self.repeaters[1]]
        )
        self._queue_channel(
            0,
            -22,
            "Marlin Mike",
            "radio check from the north side",
            now - 420,
            [self.repeaters[2], self.repeaters[0]],
        )
        self._queue_dm(gull, "hey, are you around? (queued while you were away)", now - 300, 2)
        if self.state_path:
            self._save()

    # ------------------------------------------------------------------ plumbing
    def set_sink(self, sink: Callable[[bytes], None]) -> None:
        self.sink = sink

    def push(self, frame: bytes) -> None:
        self.sink(frame)

    def now(self) -> int:
        return int(time.time()) + self.clock_offset

    def _save(self) -> None:
        if not self.state_path:
            return
        with open(self.state_path, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "transmitted": self.transmitted,
                    "changed": self.changed,
                    "queue": len(self.queue),
                },
                fh,
            )

    def _record(self, code: int, frame: bytes) -> None:
        name = next((k for k, v in CMD.items() if v == code), str(code))
        entry = {"cmd": name, "len": len(frame), "at": time.time()}
        if code in TRANSMIT_CMDS:
            self.transmitted.append(entry)
        else:
            self.changed.append(entry)
        self._save()

    # ------------------------------------------------------------------ queue builders
    def _queue_channel(
        self, idx: int, snr4: int, sender: str, text: str, ts: int, path: list[Node]
    ) -> None:
        plen = ((self.path_hash_mode) << 6) | len(path)
        body = f"{sender}: {text}".encode()
        frame = bytes([17, snr4 & 0xFF, 0, 0, idx, plen, 0]) + struct.pack("<I", ts) + body
        self.queue.append(frame)

    def _queue_dm(self, sender: Node, text: str, ts: int, hops: int) -> None:
        plen = ((self.path_hash_mode) << 6) | hops
        frame = (
            bytes([16, (-10 * 4) & 0xFF, 0, 0])
            + sender.pub[:6]
            + bytes([plen, 0])
            + struct.pack("<I", ts)
            + text.encode()
        )
        self.queue.append(frame)

    # ------------------------------------------------------------------ command handling
    async def handle_command(self, frame: bytes) -> None:
        code = frame[0]
        reply = self._dispatch(code, frame)
        for f in reply:
            self.push(f)

    def _ok(self) -> list[bytes]:
        return [bytes([RESP_OK])]

    def _err(self, code: int = 1) -> list[bytes]:
        return [bytes([RESP_ERR, code])]

    def _self_info(self) -> bytes:
        r = self.radio
        return (
            bytes([5, 1, r["tx"], 22])
            + self.pub
            + struct.pack("<ii", int(self.self_node.lat * 1e6), int(self.self_node.lon * 1e6))
            + bytes(
                [
                    self.other["multi_acks"],
                    self.other["adv_loc"],
                    self.other["telemetry"],
                    self.other["manual_add"],
                ]
            )
            + struct.pack("<II", r["freq"], r["bw"])
            + bytes([r["sf"], r["cr"]])
            + self.name.encode()
        )

    def _contact_frame(self, code: int, c: dict) -> bytes:
        n: Node = c["node"]
        return (
            bytes([code])
            + n.pub
            + bytes([n.kind, c["flags"], c["out_path_len"]])
            + c["out_path"].ljust(64, b"\0")[:64]
            + n.name.encode().ljust(32, b"\0")[:32]
            + struct.pack("<Iii", c["last_advert"], int(n.lat * 1e6), int(n.lon * 1e6))
            + struct.pack("<I", c["lastmod"])
        )

    def _dispatch(self, code: int, f: bytes) -> list[bytes]:
        if code in TRANSMIT_CMDS or code in CHANGE_CMDS:
            self._record(code, f)
        if code == 1:
            return [self._self_info()]
        if code == 22:
            info = bytes([10, 175, 40]) + struct.pack("<I", 123456)
            info += b"14 Dec 2026".ljust(12, b"\0") + b"Fake Heltec V4".ljust(40, b"\0")
            info += b"v1.19.0-fake".ljust(20, b"\0") + bytes([0, self.path_hash_mode])
            return [bytes([13]) + info]
        if code == 23:
            return [bytes([14]) + self.prv]
        if code == 5:
            return [bytes([9]) + struct.pack("<I", self.now())]
        if code == 6:
            self.clock_offset = struct.unpack("<I", f[1:5])[0] - int(time.time())
            return self._ok()
        if code == 4:
            out = [bytes([2]) + struct.pack("<I", len(self.contacts))]
            out += [self._contact_frame(3, c) for c in self.contacts.values()]
            out.append(bytes([4]) + struct.pack("<I", int(time.time())))
            return out
        if code == 30:
            c = self.contacts.get(f[1:33])
            return [self._contact_frame(3, c)] if c else self._err(2)
        if code == 31:
            idx = f[1] if len(f) > 1 else 0
            if idx >= len(self.channels):
                return self._err(2)
            ch = self.channels[idx]
            name, key = (ch.name, ch.key) if ch else ("", bytes(16))
            return [bytes([18, idx]) + name.encode().ljust(32, b"\0")[:32] + key]
        if code == 32:
            idx = f[1]
            name = f[2:34].split(b"\0")[0].decode()
            key = f[34:50]
            if idx < len(self.channels):
                self.channels[idx] = Channel(name, key) if name or any(key) else None
            return self._ok()
        if code == 10:
            if self.queue:
                return [self.queue.pop(0)]
            return [bytes([10])]
        if code == 20:
            return [bytes([12]) + struct.pack("<HII", 4012, 120, 1408)]
        if code == 56:
            kind = f[1] if len(f) > 1 else 0
            up = int(time.time() - self.started)
            if kind == 0:
                return [bytes([24, 0]) + struct.pack("<HIHB", 4012, up, 0, len(self.queue))]
            if kind == 1:
                return [bytes([24, 1]) + struct.pack("<hbbII", -112, -71, 28, 3, up // 9)]
            s = self.stats
            return [
                bytes([24, 2])
                + struct.pack(
                    "<IIIIIII", s["recv"], s["sent"], 0, 0, s["flood_rx"], s["direct_rx"], 0
                )
            ]
        if code == 40:
            return [bytes([21])]
        if code == 43:
            return [bytes([23]) + struct.pack("<II", 0, 0)]
        if code == 59:
            return [bytes([25, self.autoadd["config"], self.autoadd["max_hops"]])]
        if code == 58 and len(f) >= 2:
            self.autoadd["config"] = f[1]
            if len(f) >= 3:
                self.autoadd["max_hops"] = min(f[2], 64)
            return self._ok()
        if code == 8:
            self.name = self.self_node.name = f[1:32].decode(errors="ignore").rstrip("\0")
            return self._ok()
        if code == 11 and len(f) >= 11:
            freq, bw = struct.unpack("<II", f[1:9])
            self.radio.update(freq=freq, bw=bw, sf=f[9], cr=f[10])
            return self._ok()
        if code == 12 and len(f) >= 2:
            self.radio["tx"] = f[1]
            return self._ok()
        if code == 14 and len(f) >= 9:
            lat, lon = struct.unpack("<ii", f[1:9])
            self.self_node.lat, self.self_node.lon = lat / 1e6, lon / 1e6
            return self._ok()
        if code == 38 and len(f) >= 2:
            self.other["manual_add"] = f[1]
            if len(f) >= 3:
                self.other["telemetry"] = f[2] & 0x3F
            if len(f) >= 4:
                self.other["adv_loc"] = f[3]
            if len(f) >= 5:
                self.other["multi_acks"] = f[4]
            return self._ok()
        if code == 61 and len(f) >= 3:
            self.path_hash_mode = f[2]
            return self._ok()
        if code == 64:
            return [bytes([28]) + bytes(31) + bytes(16)]
        if code == 24 and len(f) >= 65:  # a new identity, in use at once
            self.prv = f[1:65]
            self.pub = nacl.bindings.crypto_scalarmult_ed25519_base_noclamp(f[1:33])
            return self._ok()
        if code == 28:
            return self._err(2)
        if code == 42:
            return self._err(2)
        if code == 60:
            return [bytes([26])]
        if code == 2:  # DM send -> MSG_SENT
            self.stats["sent"] += 1
            return [bytes([6, 0]) + self.rng.randbytes(4) + struct.pack("<I", 4000)]
        if code == 9:
            pub = f[1:33]
            node = next(
                (n for n in self.repeaters + self.chatters + self.rooms if n.pub == pub), None
            )
            if node is not None:
                self.contacts[pub] = {
                    "node": node,
                    "flags": f[34] if len(f) > 34 else 0,
                    "out_path": b"",
                    "out_path_len": 0xFF,
                    "last_advert": int(time.time()),
                    "lastmod": int(time.time()),
                }
            return self._ok()
        if code == 15:
            self.contacts.pop(f[1:33], None)
            return self._ok()
        if code in TRANSMIT_CMDS or code in CHANGE_CMDS:
            if code in TRANSMIT_CMDS:
                self.stats["sent"] += 1
            return self._ok()
        return self._err(1)

    # ------------------------------------------------------------------ simulated RF
    def _rx_log(self, raw: bytes, snr: float, rssi: int) -> None:
        self.stats["recv"] += 1
        self.push(bytes([0x88, int(snr * 4) & 0xFF, rssi & 0xFF]) + raw)

    def random_path(self, max_hops: int = 4) -> list[Node]:
        hops = self.rng.randint(0, max_hops)
        path = self.rng.sample(self.repeaters, k=min(hops, len(self.repeaters)))
        return path

    def emit_channel_message(
        self,
        idx: int,
        sender: Node,
        text: str,
        path: list[Node] | None = None,
        echoes: int = 1,
        hash_size: int | None = None,
    ) -> bytes:
        ch = self.channels[idx]
        assert ch is not None
        ts = self.now()
        hs = hash_size or (self.path_hash_mode + 1)
        path = self.random_path() if path is None else path
        payload = group_text_payload(ch.key, sender.name, text, ts)
        raw = build_packet(ROUTE_FLOOD, PT_GRP_TXT, [n.hash(hs) for n in path], payload, hs)
        self.stats["flood_rx"] += 1
        self._rx_log(raw, round(self.rng.uniform(-9, 11), 2), self.rng.randint(-118, -70))
        # firmware queues decryptable channel messages and announces them
        plen = ((hs - 1) << 6) | len(path)
        self.queue.append(
            bytes([17, int(self.rng.uniform(-8, 10) * 4) & 0xFF, 0, 0, idx, plen, 0])
            + struct.pack("<I", ts)
            + f"{sender.name}: {text}".encode()
        )
        self.push(bytes([0x83]))
        for _ in range(max(0, echoes - 1)):
            alt = path + [
                self.rng.choice([r for r in self.repeaters if r not in path] or self.repeaters)
            ]
            raw2 = build_packet(ROUTE_FLOOD, PT_GRP_TXT, [n.hash(hs) for n in alt], payload, hs)
            self._rx_log(raw2, round(self.rng.uniform(-12, 6), 2), self.rng.randint(-120, -80))
        return raw

    def emit_advert(self, node: Node, path: list[Node] | None = None) -> bytes:
        path = self.random_path(3) if path is None else path
        hs = self.path_hash_mode + 1
        raw = build_packet(
            ROUTE_FLOOD, PT_ADVERT, [n.hash(hs) for n in path], advert_payload(node, self.now()), hs
        )
        self._rx_log(raw, round(self.rng.uniform(-6, 12), 2), self.rng.randint(-115, -60))
        if node.pub in self.contacts:
            self.contacts[node.pub]["last_advert"] = self.now()
            self.push(bytes([0x80]) + node.pub)
        return raw

    def emit_dm(self, sender: Node, text: str, path: list[Node] | None = None) -> bytes:
        path = self.random_path(3) if path is None else path
        hs = self.path_hash_mode + 1
        ts = self.now()
        raw = build_packet(
            ROUTE_FLOOD,
            PT_TXT_MSG,
            [n.hash(hs) for n in path],
            dm_payload(sender, self.pub, text, ts),
            hs,
        )
        self._rx_log(raw, round(self.rng.uniform(-6, 10), 2), self.rng.randint(-115, -70))
        if sender.pub in self.contacts:
            plen = ((hs - 1) << 6) | len(path)
            self.queue.append(
                bytes([16, 20, 0, 0])
                + sender.pub[:6]
                + bytes([plen, 0])
                + struct.pack("<I", ts)
                + text.encode()
            )
            self.push(bytes([0x83]))
        return raw

    LINES = [
        "good evening all",
        "copy that, loud and clear",
        "testing from the truck",
        "anyone hear the 7pm net?",
        "new repeater up on the west side",
        "73",
        "path check please",
        "weather is clearing up here",
        "reading you via 2 hops",
        "is the bay tower node back?",
        "ping",
        "nice signal tonight",
        "see https://example.com/mesh-map for coverage",
    ]

    async def run_traffic(
        self, min_gap: float = 4.0, max_gap: float = 12.0, stop: asyncio.Event | None = None
    ) -> None:
        """Generate background traffic until `stop` is set."""
        await asyncio.sleep(2.0)
        for n in self.repeaters:
            self.emit_advert(n, path=[])
            await asyncio.sleep(0.2)
        while stop is None or not stop.is_set():
            roll = self.rng.random()
            try:
                if roll < 0.62:
                    idx = self.rng.choice([0, 1, 1, 2, 3])
                    sender = self.rng.choice(self.chatters)
                    self.emit_channel_message(
                        idx, sender, self.rng.choice(self.LINES), echoes=self.rng.randint(1, 3)
                    )
                elif roll < 0.80:
                    self.emit_advert(self.rng.choice(self.repeaters + self.chatters + self.rooms))
                elif roll < 0.88:
                    self.emit_dm(
                        self.chatters[0],
                        self.rng.choice(
                            ["you there?", "got your note, thanks", "heard you via Harbor Hill"]
                        ),
                    )
                else:
                    # a group text on a channel we have no key for
                    key = hashlib.sha256(b"private-%d" % self.rng.randint(0, 3)).digest()[:16]
                    payload = group_text_payload(key, "Someone", "private chatter", self.now())
                    raw = build_packet(
                        ROUTE_FLOOD, PT_GRP_TXT, [n.hash(2) for n in self.random_path()], payload, 2
                    )
                    self._rx_log(raw, -3.0, -100)
            except Exception:  # never let the demo traffic loop die
                pass
            await asyncio.sleep(self.rng.uniform(min_gap, max_gap))
