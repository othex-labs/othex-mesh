"""Tests for the packet decoder module.

These tests verify the cryptographic operations for MeshCore packet decryption,
which is critical for correctly interpreting mesh network messages.
"""

import hashlib
import hmac

from Crypto.Cipher import AES

from app.decoder import (
    DecryptedDirectMessage,
    PayloadType,
    RouteType,
    decrypt_direct_message,
    decrypt_group_text,
    decrypt_path_payload,
    derive_public_key,
    derive_shared_secret,
    extract_payload,
    parse_packet,
    try_decrypt_dm,
    try_decrypt_packet_with_channel_key,
    try_decrypt_path,
)


class TestPacketParsing:
    """Test raw packet header parsing."""

    def test_parse_flood_packet(self):
        """Parse a FLOOD route type GROUP_TEXT packet."""
        # Header: route_type=FLOOD(1), payload_type=GROUP_TEXT(5), version=0
        # Header byte = (0 << 6) | (5 << 2) | 1 = 0x15
        # Path length = 0
        header = bytes([0x15, 0x00]) + b"payload_data"

        result = parse_packet(header)

        assert result is not None
        assert result.route_type == RouteType.FLOOD
        assert result.payload_type == PayloadType.GROUP_TEXT
        assert result.path_length == 0
        assert result.payload == b"payload_data"

    def test_parse_direct_packet_with_path(self):
        """Parse a DIRECT route type packet with path data."""
        # Header: route_type=DIRECT(2), payload_type=TEXT_MESSAGE(2), version=0
        # Header byte = (0 << 6) | (2 << 2) | 2 = 0x0A
        # Path length = 3, path = [0x01, 0x02, 0x03]
        header = bytes([0x0A, 0x03, 0x01, 0x02, 0x03]) + b"msg"

        result = parse_packet(header)

        assert result is not None
        assert result.route_type == RouteType.DIRECT
        assert result.payload_type == PayloadType.TEXT_MESSAGE
        assert result.path_length == 3
        assert result.payload == b"msg"

    def test_parse_transport_flood_skips_transport_code(self):
        """TRANSPORT_FLOOD packets have 4-byte transport code to skip."""
        # Header: route_type=TRANSPORT_FLOOD(0), payload_type=GROUP_TEXT(5)
        # Header byte = (0 << 6) | (5 << 2) | 0 = 0x14
        # Transport code (4 bytes) + path_length + payload
        header = bytes([0x14, 0xAA, 0xBB, 0xCC, 0xDD, 0x00]) + b"data"

        result = parse_packet(header)

        assert result is not None
        assert result.route_type == RouteType.TRANSPORT_FLOOD
        assert result.payload_type == PayloadType.GROUP_TEXT
        assert result.payload == b"data"

    def test_parse_empty_packet_returns_none(self):
        """Empty packets return None."""
        assert parse_packet(b"") is None
        assert parse_packet(b"\x00") is None

    def test_parse_truncated_packet_returns_none(self):
        """Truncated packets return None."""
        # Packet claiming path_length=10 but no path data
        header = bytes([0x15, 0x0A])

        assert parse_packet(header) is None

    def test_parse_packet_with_no_payload_returns_none(self):
        """Firmware rejects packets that end exactly after the path."""
        packet = bytes([0x15, 0x02, 0xAA, 0xBB])
        assert parse_packet(packet) is None


class TestMultiBytePathParsing:
    """Test packet parsing with multi-byte hop path encoding."""

    def test_parse_two_byte_hops(self):
        """Parse packet with 2-byte hops: path_byte=0x42 → 2 hops × 2 bytes."""
        # Header: FLOOD GROUP_TEXT = 0x15
        # Path byte: 0x42 = mode 1 (2-byte), 2 hops → 4 bytes of path
        path_data = bytes([0xAA, 0xBB, 0xCC, 0xDD])
        packet = bytes([0x15, 0x42]) + path_data + b"payload"

        result = parse_packet(packet)

        assert result is not None
        assert result.path_length == 2  # hop count
        assert result.path_hash_size == 2
        assert result.path == path_data
        assert result.payload == b"payload"

    def test_parse_three_byte_hops(self):
        """Parse packet with 3-byte hops: path_byte=0x81 → 1 hop × 3 bytes."""
        path_data = bytes([0x11, 0x22, 0x33])
        packet = bytes([0x15, 0x81]) + path_data + b"pay"

        result = parse_packet(packet)

        assert result is not None
        assert result.path_length == 1
        assert result.path_hash_size == 3
        assert result.path == path_data
        assert result.payload == b"pay"

    def test_parse_reserved_mode3_returns_none(self):
        """Reserved mode 3 (upper bits = 0b11) should be rejected."""
        # path_byte = 0xC1 → mode 3, 1 hop
        packet = bytes([0x15, 0xC1]) + bytes(10)

        result = parse_packet(packet)
        assert result is None

    def test_parse_oversize_path_len_returns_none(self):
        """Oversized-but-well-formed path bytes are invalid per firmware."""
        packet = bytes([0x15, 0xBF]) + bytes(189) + b"payload"
        assert parse_packet(packet) is None

    def test_parse_two_byte_hops_truncated_returns_none(self):
        """Truncated path data for multi-byte hops returns None."""
        # path_byte = 0x42 → 2 hops × 2 bytes = 4 bytes needed, only 2 provided
        packet = bytes([0x15, 0x42, 0xAA, 0xBB])

        result = parse_packet(packet)
        assert result is None

    def test_backward_compat_one_byte_hops(self):
        """Old-style 1-byte hop packets still parse correctly with hash_size=1."""
        packet = bytes([0x0A, 0x03, 0x01, 0x02, 0x03]) + b"msg"

        result = parse_packet(packet)

        assert result is not None
        assert result.path_length == 3
        assert result.path_hash_size == 1
        assert result.path == bytes([0x01, 0x02, 0x03])

    def test_extract_payload_two_byte_hops(self):
        """extract_payload correctly skips multi-byte path data."""
        path_data = bytes([0xAA, 0xBB, 0xCC, 0xDD])
        packet = bytes([0x15, 0x42]) + path_data + b"the_payload"

        result = extract_payload(packet)
        assert result == b"the_payload"

    def test_extract_payload_reserved_mode_returns_none(self):
        """extract_payload rejects reserved mode 3."""
        packet = bytes([0x15, 0xC1]) + bytes(10)

        result = extract_payload(packet)
        assert result is None

    def test_extract_payload_no_payload_returns_none(self):
        """extract_payload matches firmware and rejects payload-less packets."""
        packet = bytes([0x15, 0x02, 0xAA, 0xBB])
        assert extract_payload(packet) is None

    def test_parse_direct_two_byte_hops_with_transport(self):
        """TRANSPORT_DIRECT with 2-byte hops parses correctly."""
        # Header: TRANSPORT_DIRECT = 0x03, GROUP_TEXT = 5 → (5<<2)|3 = 0x17
        transport_code = bytes([0x11, 0x22, 0x33, 0x44])
        # path_byte = 0x41 → mode 1, 1 hop → 2 bytes of path
        path_data = bytes([0xAB, 0xCD])
        packet = bytes([0x17]) + transport_code + bytes([0x41]) + path_data + b"data"

        result = parse_packet(packet)

        assert result is not None
        assert result.route_type == RouteType.TRANSPORT_DIRECT
        assert result.path_length == 1
        assert result.path_hash_size == 2
        assert result.path == path_data
        assert result.payload == b"data"

    def test_zero_hops_mode1(self):
        """Zero hops with mode 1 (2-byte) → direct path, no path bytes."""
        # path_byte = 0x40 → mode 1, 0 hops
        packet = bytes([0x15, 0x40]) + b"payload"

        result = parse_packet(packet)

        assert result is not None
        assert result.path_length == 0
        assert result.path_hash_size == 2
        assert result.path == b""
        assert result.payload == b"payload"


class TestGroupTextDecryption:
    """Test GROUP_TEXT (channel message) decryption."""

    def _create_encrypted_payload(
        self, channel_key: bytes, timestamp: int, flags: int, message: str
    ) -> bytes:
        """Helper to create a valid encrypted GROUP_TEXT payload."""
        # Build plaintext: timestamp(4) + flags(1) + message + null terminator
        plaintext = (
            timestamp.to_bytes(4, "little") + bytes([flags]) + message.encode("utf-8") + b"\x00"
        )

        # Pad to 16-byte boundary
        pad_len = (16 - len(plaintext) % 16) % 16
        if pad_len == 0:
            pad_len = 16
        plaintext += bytes(pad_len)

        # Encrypt with AES-128 ECB
        cipher = AES.new(channel_key, AES.MODE_ECB)
        ciphertext = cipher.encrypt(plaintext)

        # Calculate MAC: HMAC-SHA256(channel_secret, ciphertext)[:2]
        channel_secret = channel_key + bytes(16)
        mac = hmac.new(channel_secret, ciphertext, hashlib.sha256).digest()[:2]

        # Build payload: channel_hash(1) + mac(2) + ciphertext
        channel_hash = hashlib.sha256(channel_key).digest()[0:1]

        return channel_hash + mac + ciphertext

    def test_decrypt_valid_message(self):
        """Decrypt a valid GROUP_TEXT message."""
        channel_key = hashlib.sha256(b"#testchannel").digest()[:16]
        timestamp = 1700000000
        message = "TestUser: Hello world"

        payload = self._create_encrypted_payload(channel_key, timestamp, 0, message)

        result = decrypt_group_text(payload, channel_key)

        assert result is not None
        assert result.timestamp == timestamp
        assert result.sender == "TestUser"
        assert result.message == "Hello world"

    def test_decrypt_message_without_sender_prefix(self):
        """Messages without 'sender: ' format have no parsed sender."""
        channel_key = hashlib.sha256(b"#test").digest()[:16]
        message = "Just a plain message"

        payload = self._create_encrypted_payload(channel_key, 1234567890, 0, message)

        result = decrypt_group_text(payload, channel_key)

        assert result is not None
        assert result.sender is None
        assert result.message == "Just a plain message"

    def test_decrypt_with_wrong_key_fails(self):
        """Decryption with wrong key fails MAC verification."""
        correct_key = hashlib.sha256(b"#correct").digest()[:16]
        wrong_key = hashlib.sha256(b"#wrong").digest()[:16]

        payload = self._create_encrypted_payload(correct_key, 1234567890, 0, "test")

        result = decrypt_group_text(payload, wrong_key)

        assert result is None

    def test_decrypt_corrupted_mac_fails(self):
        """Corrupted MAC causes decryption to fail."""
        channel_key = hashlib.sha256(b"#test").digest()[:16]
        payload = self._create_encrypted_payload(channel_key, 1234567890, 0, "test")

        # Corrupt the MAC (bytes 1-2)
        corrupted = payload[:1] + bytes([payload[1] ^ 0xFF, payload[2] ^ 0xFF]) + payload[3:]

        result = decrypt_group_text(corrupted, channel_key)

        assert result is None


class TestPathDecryption:
    """Test PATH payload decryption against the firmware wire format."""

    WORKED_PATH_PACKET = bytes.fromhex("22007E23ACDC4D0E0C9053A6F0344F6CC0A9A54EDBE5")
    WORKED_PATH_SENDER_PRIV = bytes.fromhex(
        "404B200A010FECC7718719DD2D91FA4E69C98BB5C809A3BA9E9E5615348E7059"
        "19CEA666DF448EF4541095624C293715C55D132F0D55D8014C21D3189341C9F0"
    )
    WORKED_PATH_DEST_PUB = bytes.fromhex(
        "7e2c04d8ae5b15b79f1995afb0cac61714703ba2af5af67f818a5ff7e57dae25"
    )

    @staticmethod
    def _create_encrypted_path_payload(
        *,
        shared_secret: bytes,
        dest_hash: int,
        src_hash: int,
        packed_path_len: int,
        path_bytes: bytes,
        extra_type: int,
        extra: bytes,
    ) -> bytes:
        plaintext = bytes([packed_path_len]) + path_bytes + bytes([extra_type]) + extra
        pad_len = (16 - len(plaintext) % 16) % 16
        if pad_len == 0:
            pad_len = 16
        plaintext += bytes(pad_len)

        cipher = AES.new(shared_secret[:16], AES.MODE_ECB)
        ciphertext = cipher.encrypt(plaintext)
        mac = hmac.new(shared_secret, ciphertext, hashlib.sha256).digest()[:2]
        return bytes([dest_hash, src_hash]) + mac + ciphertext

    def test_decrypt_path_payload_matches_firmware_layout(self):
        """PATH packets are dest/src hashes plus MAC+ciphertext; decrypted data is path+extra."""
        shared_secret = bytes(range(32))
        payload = self._create_encrypted_path_payload(
            shared_secret=shared_secret,
            dest_hash=0xAE,
            src_hash=0x11,
            packed_path_len=0x42,  # mode 1 (2-byte hops), 2 hops
            path_bytes=bytes.fromhex("aabbccdd"),
            extra_type=PayloadType.ACK,
            extra=bytes.fromhex("01020304"),
        )

        result = decrypt_path_payload(payload, shared_secret)

        assert result is not None
        assert result.dest_hash == "ae"
        assert result.src_hash == "11"
        assert result.returned_path == bytes.fromhex("aabbccdd")
        assert result.returned_path_len == 2
        assert result.returned_path_hash_mode == 1
        assert result.extra_type == PayloadType.ACK
        assert result.extra[:4] == bytes.fromhex("01020304")

    def test_decrypt_path_payload_rejects_corrupted_mac(self):
        """PATH payloads with a bad MAC must be rejected."""
        shared_secret = bytes(range(32))
        payload = self._create_encrypted_path_payload(
            shared_secret=shared_secret,
            dest_hash=0xAE,
            src_hash=0x11,
            packed_path_len=0x00,
            path_bytes=b"",
            extra_type=PayloadType.RESPONSE,
            extra=b"\x99\x88",
        )
        corrupted = payload[:2] + bytes([payload[2] ^ 0xFF, payload[3]]) + payload[4:]

        result = decrypt_path_payload(corrupted, shared_secret)

        assert result is None

    def test_decrypt_worked_path_packet_fixture(self):
        """Worked PATH sample from the design doc decrypts as a direct route."""
        packet = parse_packet(self.WORKED_PATH_PACKET)
        assert packet is not None
        assert packet.payload_type == PayloadType.PATH

        shared_secret = derive_shared_secret(
            self.WORKED_PATH_SENDER_PRIV, self.WORKED_PATH_DEST_PUB
        )
        result = decrypt_path_payload(packet.payload, shared_secret)

        assert result is not None
        assert result.dest_hash == "7e"
        assert result.src_hash == "23"
        assert result.returned_path == b""
        assert result.returned_path_len == 0
        assert result.returned_path_hash_mode == 0
        assert result.extra_type == 0x0F


class TestTryDecryptPath:
    """Test the full PATH decryption wrapper."""

    OUR_PRIV = bytes.fromhex(
        "B0B36F918BA89016C99689B0CFFFAAB50FD0CAD5C722D13BED0B544011F09C46"
        "A279FEF24CE02ABE179C203856AA50D7C2CE7AEB44A33ABA9D3D65BEF13C974B"
    )
    THEIR_PUB = bytes.fromhex("a1b2c398b5c6496b8f6bce0ba97985b6c2984da323cdadc9be1f1da4f38ab51a")

    @classmethod
    def _make_path_packet(
        cls,
        *,
        packed_path_len: int,
        path_bytes: bytes,
        extra_type: int,
        extra: bytes,
    ) -> bytes:
        shared_secret = derive_shared_secret(cls.OUR_PRIV, cls.THEIR_PUB)
        plaintext = bytes([packed_path_len]) + path_bytes + bytes([extra_type]) + extra
        pad_len = (16 - len(plaintext) % 16) % 16
        if pad_len == 0:
            pad_len = 16
        plaintext += bytes(pad_len)

        cipher = AES.new(shared_secret[:16], AES.MODE_ECB)
        ciphertext = cipher.encrypt(plaintext)
        mac = hmac.new(shared_secret, ciphertext, hashlib.sha256).digest()[:2]
        our_public = derive_public_key(cls.OUR_PRIV)
        return (
            bytes([(PayloadType.PATH << 2) | RouteType.DIRECT, 0x00])
            + bytes([our_public[0], cls.THEIR_PUB[0]])
            + mac
            + ciphertext
        )

    def test_try_decrypt_path_decrypts_full_packet(self):
        """try_decrypt_path validates hashes, derives ECDH, and returns the route."""
        raw_packet = self._make_path_packet(
            packed_path_len=0x42,
            path_bytes=bytes.fromhex("aabbccdd"),
            extra_type=PayloadType.ACK,
            extra=bytes.fromhex("01020304"),
        )

        result = try_decrypt_path(
            raw_packet=raw_packet,
            our_private_key=self.OUR_PRIV,
            their_public_key=self.THEIR_PUB,
            our_public_key=derive_public_key(self.OUR_PRIV),
        )

        assert result is not None
        assert result.returned_path == bytes.fromhex("aabbccdd")
        assert result.returned_path_len == 2
        assert result.returned_path_hash_mode == 1
        assert result.extra_type == PayloadType.ACK
        assert result.extra[:4] == bytes.fromhex("01020304")

    def test_try_decrypt_path_rejects_hash_mismatch(self):
        """Packets addressed to another destination are rejected before decryption."""
        raw_packet = self._make_path_packet(
            packed_path_len=0x00,
            path_bytes=b"",
            extra_type=PayloadType.RESPONSE,
            extra=b"\xaa",
        )
        wrong_our_public = bytes.fromhex("ff") + derive_public_key(self.OUR_PRIV)[1:]

        result = try_decrypt_path(
            raw_packet=raw_packet,
            our_private_key=self.OUR_PRIV,
            their_public_key=self.THEIR_PUB,
            our_public_key=wrong_our_public,
        )

        assert result is None


class TestTryDecryptPacket:
    """Test the full packet decryption pipeline."""

    def test_only_group_text_packets_decrypted(self):
        """Non-GROUP_TEXT packets return None."""
        # TEXT_MESSAGE packet (payload_type=2)
        # Header: route_type=FLOOD(1), payload_type=TEXT_MESSAGE(2)
        # Header byte = (0 << 6) | (2 << 2) | 1 = 0x09
        packet = bytes([0x09, 0x00]) + b"some_data"
        key = bytes(16)

        result = try_decrypt_packet_with_channel_key(packet, key)

        assert result is None

    def test_channel_hash_mismatch_returns_none(self):
        """Packets with non-matching channel hash return None early."""
        # GROUP_TEXT packet with channel_hash that doesn't match our key
        # Header: route_type=FLOOD(1), payload_type=GROUP_TEXT(5)
        # Header byte = 0x15
        wrong_hash = bytes([0xFF])  # Unlikely to match any real key
        packet = bytes([0x15, 0x00]) + wrong_hash + bytes(20)

        key = hashlib.sha256(b"#test").digest()[:16]

        result = try_decrypt_packet_with_channel_key(packet, key)

        assert result is None


class TestWholePackets:
    """Test with whole packets (synthetic, in the real wire format)."""

    def test_decrypt_lantern_channel_message(self):
        """Decrypt a packet from #lantern channel."""
        packet_hex = (
            "150065332C4B9FF6F93FFA38376DDAB59519E19D3D95FDB68195B70493D62D080F"
            "C9AA96F1557D6B8914D9E0BFB3482A2D70872111249E8EBF424073FB22355899EE"
            "67A72B9D7BBF84D711F762BDF097363945A227FD072D3435769CBC7432AE4064C8"
            "8CDAC56BF7D1FDC4D2F88D6784B7FD7FF92BD7D9CEC78CFE5ECB30099A4F564CCA"
            "CF430905606B87B864881F2265F16A6D7DC41D03F6AA519C4CDA6C9028D7EA1BA6"
        )
        packet = bytes.fromhex(packet_hex)

        # Verify key derivation: SHA256("#lantern")[:16]
        channel_key = hashlib.sha256(b"#lantern").digest()[:16]
        assert channel_key.hex() == "6503913e7467e195e3e044b7a8d2f7f5"

        # Decrypt the packet
        result = try_decrypt_packet_with_channel_key(packet, channel_key)

        assert result is not None
        assert result.sender == "Rowan Node🥝"
        assert "can read this hashtag room" in result.message
        assert result.channel_hash == "65"
        assert result.timestamp == 1766604000


class TestAdvertisementParsing:
    """Test parsing of advertisement packets."""

    def test_parse_repeater_advertisement_with_gps(self):
        """Parse a repeater advertisement with GPS coordinates."""
        from app.decoder import parse_advertisement, parse_packet

        # Repeater packet with lat/lon of 1.02056 / -2.82935
        # Flags 0x92: Role=Repeater (2), Location=Yes, Name=Yes
        packet_hex = (
            "110611223344556615CC82AF04C9974D4A7872638E788C62DFB7648358CE75C1BDD5"
            "F64898A72A4C20BA666927B6AFE38497F67C7C26D14E42AA284E8280427C481362C4"
            "277B9DF47869CF92481652D3E14F67F68C6DA2507150768D79AA9142B218059D5291"
            "B4F88A1B8A0A9290920F00DAD3D4FF42697263682048696C6C203220F09FA5AB"
        )
        packet = bytes.fromhex(packet_hex)

        info = parse_packet(packet)
        assert info is not None
        result = parse_advertisement(info.payload)

        assert result is not None
        assert (
            result.public_key == "15cc82af04c9974d4a7872638e788c62dfb7648358ce75c1bdd5f64898a72a4c"
        )
        assert result.name == "Birch Hill 2 🥫"
        assert result.device_role == 2  # Repeater
        assert result.timestamp > 0  # Has valid timestamp
        assert result.lat is not None
        assert result.lon is not None
        assert abs(result.lat - 1.02056) < 0.000001
        assert abs(result.lon - (-2.82935)) < 0.000001

    def test_parse_chat_node_advertisement_with_gps(self):
        """Parse a chat node advertisement with GPS coordinates."""
        from app.decoder import parse_advertisement, parse_packet

        # Chat node packet with lat/lon of 3.786038 / -4.344096
        # Flags 0x91: Role=Chat (1), Location=Yes, Name=Yes
        packet_hex = (
            "11008752D9DAD4E82999F83EE217A1705EAD29102A2F544184D0125C956D4CBF1E7E"
            "08BE6669C67CECA8D24E726372206BE06C01A61BA63D2315E72B32388E8E7BA04611"
            "8069BF900D47848E8106B113D969D5139815052DC3F2EADD1B0288C2FB6A49100605"
            "9136C53900E0B6BDFF526F77616E204E6F6465F09FA59D"
        )
        packet = bytes.fromhex(packet_hex)

        info = parse_packet(packet)
        assert info is not None
        result = parse_advertisement(info.payload)

        assert result is not None
        assert (
            result.public_key == "8752d9dad4e82999f83ee217a1705ead29102a2f544184d0125c956d4cbf1e7e"
        )
        assert result.name == "Rowan Node🥝"
        assert result.device_role == 1  # Chat node
        assert result.timestamp > 0  # Has valid timestamp
        assert result.lat is not None
        assert result.lon is not None
        assert abs(result.lat - 3.786038) < 0.000001
        assert abs(result.lon - (-4.344096)) < 0.000001

    def test_parse_advertisement_without_gps(self):
        """Parse an advertisement without GPS coordinates."""
        from app.decoder import parse_advertisement, parse_packet

        # Chat node packet without location
        # Flags 0x81: Role=Chat (1), Location=No, Name=Yes
        packet_hex = (
            "110401020304D9EE8867EBFF40E0E5091529A50B32411F08B0E530305E4CEF6971E5"
            "BF2D1B6214BC6669FD9669F161226E98FAB9A31AFCECAC2507B0EC902AFF278B9098"
            "67EDFC40A28CA02C50E52EE4EDAD4888777152CF823D613E98740E4276ED9BEB3AFB"
            "B3077807814A756E69706572"
        )
        packet = bytes.fromhex(packet_hex)

        info = parse_packet(packet)
        assert info is not None
        result = parse_advertisement(info.payload)

        assert result is not None
        assert (
            result.public_key == "d9ee8867ebff40e0e5091529a50b32411f08b0e530305e4cef6971e5bf2d1b62"
        )
        assert result.name == "Juniper"
        assert result.device_role == 1  # Chat node
        assert result.timestamp > 0  # Has valid timestamp
        assert result.lat is None
        assert result.lon is None

    def test_parse_advertisement_discards_out_of_range_gps(self):
        """Out-of-range advert coordinates are treated as missing."""
        from app.decoder import parse_advertisement

        payload = bytearray()
        payload.extend(
            bytes.fromhex("bdae07f3ff327e2dabfd5e6f72167bb15c84dd648913fc1d5f34a4c54d577cd0")
        )
        payload.extend((1718749967).to_bytes(4, byteorder="little"))
        payload.extend(bytes(64))
        payload.append(0x92)
        payload.extend((-593497573).to_bytes(4, byteorder="little", signed=True))
        payload.extend((-1659939204).to_bytes(4, byteorder="little", signed=True))
        payload.extend(b"Hazelwood")
        raw_packet = bytes.fromhex("11") + bytes(payload)

        result = parse_advertisement(bytes(payload), raw_packet=raw_packet)

        assert result is not None
        assert (
            result.public_key == "bdae07f3ff327e2dabfd5e6f72167bb15c84dd648913fc1d5f34a4c54d577cd0"
        )
        assert result.name == "Hazelwood"
        assert result.device_role == 2
        assert result.lat is None
        assert result.lon is None

    def test_parse_advertisement_extracts_public_key(self):
        """Advertisement parsing extracts the public key correctly."""
        from app.decoder import parse_advertisement, parse_packet

        packet_hex = (
            "11008752D9DAD4E82999F83EE217A1705EAD29102A2F544184D0125C956D4CBF1E7E"
            "08BE6669C67CECA8D24E726372206BE06C01A61BA63D2315E72B32388E8E7BA04611"
            "8069BF900D47848E8106B113D969D5139815052DC3F2EADD1B0288C2FB6A49100605"
            "9136C53900E0B6BDFF526F77616E204E6F6465F09FA59D"
        )
        packet = bytes.fromhex(packet_hex)

        info = parse_packet(packet)
        assert info is not None

        result = parse_advertisement(info.payload)
        assert result is not None
        assert (
            result.public_key == "8752d9dad4e82999f83ee217a1705ead29102a2f544184d0125c956d4cbf1e7e"
        )

    def test_non_advertisement_returns_none(self):
        """Non-advertisement payload returns None when parsed as advertisement."""
        from app.decoder import parse_advertisement, parse_packet

        # GROUP_TEXT packet, not an advertisement
        packet = bytes([0x15, 0x00]) + bytes(50)

        info = parse_packet(packet)
        assert info is not None

        result = parse_advertisement(info.payload)
        assert result is None


class TestVerifyAdvertSignature:
    """Ed25519 advertisement signature verification (mirrors firmware Mesh.cpp).

    Uses a synthetic advert, signed the way MeshCore devices do it, as the
    compatibility vector: our verifier must accept it. Corrupting any signed
    region (pubkey, body, or signature) must be
    rejected — this is the phantom-contact bug in issue #315.
    """

    # Advert packet (name decodes to "Rowan Node" + emoji), same vector used
    # by test_parse_advertisement_extracts_public_key above.
    ADVERT_PACKET = bytes.fromhex(
        "11008752D9DAD4E82999F83EE217A1705EAD29102A2F544184D0125C956D4CBF1E7E"
        "08BE6669C67CECA8D24E726372206BE06C01A61BA63D2315E72B32388E8E7BA04611"
        "8069BF900D47848E8106B113D969D5139815052DC3F2EADD1B0288C2FB6A49100605"
        "9136C53900E0B6BDFF526F77616E204E6F6465F09FA59D"
    )

    def _payload(self) -> bytes:
        from app.decoder import parse_packet

        info = parse_packet(self.ADVERT_PACKET)
        assert info is not None
        return info.payload

    def test_accepts_real_advert(self):
        from app.decoder import verify_advert_signature

        assert verify_advert_signature(self._payload()) is True

    def test_rejects_corrupted_public_key(self):
        from app.decoder import verify_advert_signature

        payload = bytearray(self._payload())
        payload[5] ^= 0x01  # flip a bit in the public key (bytes 0-31)
        assert verify_advert_signature(bytes(payload)) is False

    def test_rejects_corrupted_signed_body(self):
        from app.decoder import verify_advert_signature

        payload = bytearray(self._payload())
        payload[110] ^= 0x01  # flip a bit in the app-data (after the signature)
        assert verify_advert_signature(bytes(payload)) is False

    def test_rejects_corrupted_signature(self):
        from app.decoder import verify_advert_signature

        payload = bytearray(self._payload())
        payload[40] ^= 0x01  # flip a bit inside the 64-byte signature (bytes 36-99)
        assert verify_advert_signature(bytes(payload)) is False

    def test_rejects_truncated_payload(self):
        from app.decoder import verify_advert_signature

        # Anything shorter than pubkey(32)+timestamp(4)+signature(64)=100 bytes
        # cannot be verified and must fail closed.
        assert verify_advert_signature(b"") is False
        assert verify_advert_signature(self._payload()[:99]) is False


class TestPublicKeyDerivation:
    """Test deriving Ed25519 public key from MeshCore private key."""

    # Synthetic keys in MeshCore's format (test_synthetic_data.py)
    # The private key's first 32 bytes are the scalar (post-SHA-512 clamped)
    # The public key is derived via scalar × basepoint, NOT from the last 32 bytes
    #
    # IMPORTANT: The last 32 bytes of a MeshCore private key are the signing prefix,
    # NOT the public key! Standard Ed25519 libraries will give wrong results because
    # they expect a seed, not a raw scalar.
    FACE12_PRIV = bytes.fromhex(
        "B0B36F918BA89016C99689B0CFFFAAB50FD0CAD5C722D13BED0B544011F09C46"
        "A279FEF24CE02ABE179C203856AA50D7C2CE7AEB44A33ABA9D3D65BEF13C974B"
    )
    # Expected public key derived from scalar × basepoint
    # Note: This starts with "face12" - the derived public key, NOT the signing prefix
    FACE12_PUB_EXPECTED = bytes.fromhex(
        "FACE12D20C016F133926DFAB973439982BDB601A18A59ED24152EE0ABB338830"
    )

    def test_derive_public_key_from_meshcore_private(self):
        """derive_public_key correctly derives public key from MeshCore private key."""
        result = derive_public_key(self.FACE12_PRIV)

        assert len(result) == 32
        assert result == self.FACE12_PUB_EXPECTED

    def test_derive_public_key_from_scalar_only(self):
        """derive_public_key works with just the 32-byte scalar."""
        scalar_only = self.FACE12_PRIV[:32]

        result = derive_public_key(scalar_only)

        assert len(result) == 32
        assert result == self.FACE12_PUB_EXPECTED


class TestSharedSecretDerivation:
    """Test ECDH shared secret derivation from Ed25519 keys."""

    # Synthetic keys in MeshCore's format (test_synthetic_data.py)
    # The private key's first 32 bytes are the scalar (post-SHA-512 clamped)
    # The last 32 bytes are the signing prefix (NOT the public key, though they may match)
    FACE12_PRIV = bytes.fromhex(
        "B0B36F918BA89016C99689B0CFFFAAB50FD0CAD5C722D13BED0B544011F09C46"
        "A279FEF24CE02ABE179C203856AA50D7C2CE7AEB44A33ABA9D3D65BEF13C974B"
    )
    # a1b2c3 public key (32 bytes)
    A1B2C3_PUB = bytes.fromhex("a1b2c398b5c6496b8f6bce0ba97985b6c2984da323cdadc9be1f1da4f38ab51a")

    def test_derive_shared_secret_returns_32_bytes(self):
        """Shared secret derivation returns 32-byte value."""
        result = derive_shared_secret(self.FACE12_PRIV, self.A1B2C3_PUB)

        assert len(result) == 32

    def test_derive_shared_secret_different_keys_different_result(self):
        """Different key pairs produce different shared secrets."""
        # Use the real FACE12 public key as a second peer key (valid curve point)
        face12_pub = derive_public_key(self.FACE12_PRIV)

        result1 = derive_shared_secret(self.FACE12_PRIV, self.A1B2C3_PUB)
        result2 = derive_shared_secret(self.FACE12_PRIV, face12_pub)

        assert result1 != result2


class TestDirectMessageDecryption:
    """Test TEXT_MESSAGE (direct message) payload decryption."""

    # Real test vector from user
    # Payload: [dest_hash:1][src_hash:1][mac:2][ciphertext]
    PAYLOAD = bytes.fromhex(
        "FAA12E6144835FA73A54D964DF328B81F8172A01E8F9BA32AB9EBE38D00C45F08C8462CE"
    )

    # Keys for deriving shared secret
    FACE12_PRIV = bytes.fromhex(
        "B0B36F918BA89016C99689B0CFFFAAB50FD0CAD5C722D13BED0B544011F09C46"
        "A279FEF24CE02ABE179C203856AA50D7C2CE7AEB44A33ABA9D3D65BEF13C974B"
    )
    A1B2C3_PUB = bytes.fromhex("a1b2c398b5c6496b8f6bce0ba97985b6c2984da323cdadc9be1f1da4f38ab51a")

    EXPECTED_MESSAGE = "Hello there, Mr. Face!"

    def test_decrypt_real_dm_payload(self):
        """Decrypt a real DM payload with known shared secret."""
        shared_secret = derive_shared_secret(self.FACE12_PRIV, self.A1B2C3_PUB)

        result = decrypt_direct_message(self.PAYLOAD, shared_secret)

        assert result is not None
        assert result.message == self.EXPECTED_MESSAGE
        assert result.dest_hash == "fa"  # First byte of payload
        assert result.src_hash == "a1"  # Second byte, matches a1b2c3

    def test_decrypt_extracts_timestamp(self):
        """Decrypted message contains valid timestamp."""
        shared_secret = derive_shared_secret(self.FACE12_PRIV, self.A1B2C3_PUB)

        result = decrypt_direct_message(self.PAYLOAD, shared_secret)

        assert result is not None
        assert result.timestamp > 0  # Non-zero timestamp
        assert result.timestamp < 2**32  # Within uint32 range

    def test_decrypt_extracts_flags(self):
        """Decrypted message contains flags byte."""
        shared_secret = derive_shared_secret(self.FACE12_PRIV, self.A1B2C3_PUB)

        result = decrypt_direct_message(self.PAYLOAD, shared_secret)

        assert result is not None
        assert isinstance(result.flags, int)
        assert 0 <= result.flags <= 255

    def test_decrypt_with_wrong_secret_fails(self):
        """Decryption with incorrect shared secret fails MAC verification."""
        wrong_secret = bytes(32)  # All zeros

        result = decrypt_direct_message(self.PAYLOAD, wrong_secret)

        assert result is None

    def test_decrypt_with_corrupted_mac_fails(self):
        """Corrupted MAC causes decryption to fail."""
        shared_secret = derive_shared_secret(self.FACE12_PRIV, self.A1B2C3_PUB)

        # Corrupt the MAC (bytes 2-3)
        corrupted = self.PAYLOAD[:2] + bytes([0xFF, 0xFF]) + self.PAYLOAD[4:]

        result = decrypt_direct_message(corrupted, shared_secret)

        assert result is None

    def test_decrypt_too_short_payload_returns_none(self):
        """Payloads shorter than minimum (4 bytes) return None."""
        shared_secret = derive_shared_secret(self.FACE12_PRIV, self.A1B2C3_PUB)

        result = decrypt_direct_message(bytes(3), shared_secret)

        assert result is None

    def test_decrypt_invalid_ciphertext_length_returns_none(self):
        """Ciphertext not a multiple of 16 bytes returns None."""
        shared_secret = derive_shared_secret(self.FACE12_PRIV, self.A1B2C3_PUB)

        # 4-byte header + 15-byte ciphertext (not multiple of 16)
        invalid_payload = bytes(4 + 15)

        result = decrypt_direct_message(invalid_payload, shared_secret)

        assert result is None

    def test_decrypt_signed_room_post_extracts_author_prefix(self):
        """TXT_TYPE_SIGNED_PLAIN room posts expose the 4-byte author prefix separately."""
        shared_secret = bytes(range(32))
        timestamp = 1_700_000_000
        flags = (2 << 2) | 1
        author_prefix = bytes.fromhex("aabbccdd")
        plaintext = (
            timestamp.to_bytes(4, "little")
            + bytes([flags])
            + author_prefix
            + b"hello room"
            + b"\x00"
        )
        padded = plaintext + (b"\x00" * ((16 - (len(plaintext) % 16)) % 16))
        cipher = AES.new(shared_secret[:16], AES.MODE_ECB)
        ciphertext = cipher.encrypt(padded)
        mac = hmac.new(shared_secret, ciphertext, hashlib.sha256).digest()[:2]
        payload = bytes.fromhex("1020") + mac + ciphertext

        result = decrypt_direct_message(payload, shared_secret)

        assert result is not None
        assert result.txt_type == 2
        assert result.attempt == 1
        assert result.signed_sender_prefix == "aabbccdd"
        assert result.message == "hello room"


class TestTryDecryptDM:
    """Test full packet decryption for direct messages."""

    # Full packet: header + path_length + payload
    # Header byte = 0x09: route_type=FLOOD(1), payload_type=TEXT_MESSAGE(2)
    # Header byte = (0 << 6) | (2 << 2) | 1 = 0x09
    # Path length = 0
    FULL_PACKET = bytes.fromhex(
        "0900FAA12E6144835FA73A54D964DF328B81F8172A01E8F9BA32AB9EBE38D00C45F08C8462CE"
    )

    # Keys
    FACE12_PRIV = bytes.fromhex(
        "B0B36F918BA89016C99689B0CFFFAAB50FD0CAD5C722D13BED0B544011F09C46"
        "A279FEF24CE02ABE179C203856AA50D7C2CE7AEB44A33ABA9D3D65BEF13C974B"
    )
    # FACE12 public key - derived via scalar × basepoint, NOT the last 32 bytes!
    # The last 32 bytes (77AC...) are the signing prefix, not the public key.
    FACE12_PUB = bytes.fromhex("FACE12D20C016F133926DFAB973439982BDB601A18A59ED24152EE0ABB338830")

    A1B2C3_PUB = bytes.fromhex("a1b2c398b5c6496b8f6bce0ba97985b6c2984da323cdadc9be1f1da4f38ab51a")

    EXPECTED_MESSAGE = "Hello there, Mr. Face!"

    def test_try_decrypt_dm_full_packet(self):
        """Decrypt a full TEXT_MESSAGE packet."""
        result = try_decrypt_dm(
            self.FULL_PACKET,
            self.FACE12_PRIV,
            self.A1B2C3_PUB,
            our_public_key=self.FACE12_PUB,
        )

        assert result is not None
        assert result.message == self.EXPECTED_MESSAGE

    def test_try_decrypt_dm_inbound_message(self):
        """Decrypt an inbound message (from them to us)."""
        # src_hash = a1 matches A1B2C3's first byte
        result = try_decrypt_dm(
            self.FULL_PACKET,
            self.FACE12_PRIV,
            self.A1B2C3_PUB,
            our_public_key=None,  # Without our pubkey, only checks inbound
        )

        assert result is not None
        assert result.src_hash == "a1"

    def test_try_decrypt_dm_non_text_message_returns_none(self):
        """Non-TEXT_MESSAGE packets return None."""
        # GROUP_TEXT packet (payload_type=5)
        # Header byte = (0 << 6) | (5 << 2) | 1 = 0x15
        group_text_packet = bytes([0x15, 0x00]) + self.FULL_PACKET[2:]

        result = try_decrypt_dm(
            group_text_packet,
            self.FACE12_PRIV,
            self.A1B2C3_PUB,
        )

        assert result is None

    def test_try_decrypt_dm_wrong_src_hash_returns_none(self):
        """Packets from unknown senders return None."""
        # Create a packet with different src_hash
        # Original: FA A1 ... -> dest=FA, src=A1
        # Modified: FA BB ... -> dest=FA, src=BB (doesn't match A1B2C3)
        modified_payload = bytes([0xFA, 0xBB]) + self.FULL_PACKET[4:]
        modified_packet = self.FULL_PACKET[:2] + modified_payload

        result = try_decrypt_dm(
            modified_packet,
            self.FACE12_PRIV,
            self.A1B2C3_PUB,
            our_public_key=self.FACE12_PUB,
        )

        assert result is None

    def test_try_decrypt_dm_empty_packet_returns_none(self):
        """Empty packets return None."""
        result = try_decrypt_dm(
            b"",
            self.FACE12_PRIV,
            self.A1B2C3_PUB,
        )

        assert result is None

    def test_try_decrypt_dm_truncated_packet_returns_none(self):
        """Truncated packets return None."""
        result = try_decrypt_dm(
            self.FULL_PACKET[:5],  # Only header + partial payload
            self.FACE12_PRIV,
            self.A1B2C3_PUB,
        )

        assert result is None


class TestWholeDMPacket:
    """End-to-end test with a whole DM packet."""

    def test_full_dm_decryption_flow(self):
        """
        Complete decryption flow with real test vectors.

        Test data from user:
        - face12 private key (64 bytes Ed25519)
        - a1b2c3 public key (32 bytes)
        - Encrypted payload producing "Hello there, Mr. Face!"
        """
        # Keys
        face12_priv = bytes.fromhex(
            "B0B36F918BA89016C99689B0CFFFAAB50FD0CAD5C722D13BED0B544011F09C46"
            "A279FEF24CE02ABE179C203856AA50D7C2CE7AEB44A33ABA9D3D65BEF13C974B"
        )
        # Derived public key (scalar × basepoint) - NOT the signing prefix from bytes 32-64
        # First byte is 0xFA, matching dest_hash in test packet
        face12_pub = bytes.fromhex(
            "FACE12D20C016F133926DFAB973439982BDB601A18A59ED24152EE0ABB338830"
        )
        a1b2c3_pub = bytes.fromhex(
            "a1b2c398b5c6496b8f6bce0ba97985b6c2984da323cdadc9be1f1da4f38ab51a"
        )

        # Full packet with header
        full_packet = bytes.fromhex(
            "0900FAA12E6144835FA73A54D964DF328B81F8172A01E8F9BA32AB9EBE38D00C45F08C8462CE"
        )

        # Decrypt
        result = try_decrypt_dm(
            full_packet,
            face12_priv,
            a1b2c3_pub,
            our_public_key=face12_pub,
        )

        # Verify
        assert result is not None
        assert isinstance(result, DecryptedDirectMessage)
        assert result.message == "Hello there, Mr. Face!"
        assert result.dest_hash == "fa"  # First byte of derived face12 pubkey (0xFA)
        assert result.src_hash == "a1"  # First byte of a1b2c3 pubkey
