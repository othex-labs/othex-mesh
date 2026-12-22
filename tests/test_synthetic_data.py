"""Where the keys in the packet tests come from: nobody's radio.

Key ``n`` is the SHA-512 of "Othex Mesh test identity <n>", clamped the way MeshCore does it.
The numbers were picked for the first bytes some tests need. The packets in the tests are
sealed and signed with these keys and hold made-up names, places and texts.
"""

import hashlib

import pytest

from app.decoder import derive_public_key
from tests import test_decoder, test_packet_pipeline, test_real_crypto


def identity(n: int) -> tuple[bytes, bytes]:
    """Private and public key ``n``."""
    private = bytearray(hashlib.sha512(b"Othex Mesh test identity %d" % n).digest())
    private[0] &= 248
    private[31] = private[31] & 63 | 64
    return bytes(private), derive_public_key(bytes(private))


@pytest.mark.parametrize(
    "n, private, public",
    [
        (9879831, test_real_crypto.CLIENT1_PRIVATE, test_real_crypto.CLIENT1_PUBLIC),
        (7727043, test_real_crypto.CLIENT2_PRIVATE, test_real_crypto.CLIENT2_PUBLIC),
        (4, test_decoder.TestPathDecryption.WORKED_PATH_SENDER_PRIV, None),
        (15, None, test_decoder.TestPathDecryption.WORKED_PATH_DEST_PUB),
        (7727043, test_packet_pipeline.PATH_TEST_OUR_PRIV, test_packet_pipeline.PATH_TEST_OUR_PUB),
        (9879831, None, test_packet_pipeline.PATH_TEST_CONTACT_PUB),
        (2, None, test_decoder.TestVerifyAdvertSignature.ADVERT_PACKET[2:34]),
    ],
)
def test_the_keys_are_made_up(n, private, public):
    made = identity(n)
    assert private in (None, made[0]) and public in (None, made[1])
