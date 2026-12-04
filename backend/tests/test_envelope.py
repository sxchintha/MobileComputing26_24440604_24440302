import json
import uuid

import pytest
from pydantic import ValidationError

from protocol.envelope import Envelope, MessageType, decode, derive_bike_key, encode, sign, verify

KEY = "example-key-not-secret"
UNLOCK = Envelope(
    msg_id=uuid.UUID("6f1c2a9e-3b7d-4e2a-9c41-0d5e8b7a1f23"),
    bike_id="B001",
    dir="down",
    type=MessageType.UNLOCK,
    issued_at=1764600000000,
    expires_at=1764600030000,
    body={"ride_id": 42},
)


def tampered(**changes: object) -> bytes:
    return json.dumps(json.loads(encode(sign(UNLOCK, KEY))) | changes).encode()


def test_signature_matches_the_contract_test_vector():
    assert sign(UNLOCK, KEY).sig == "612f55d627bd3da6d57769cd615603a7d1b24bdd91db9a89e6b2997a18e2955a"


def test_signed_message_survives_the_wire():
    received = decode(encode(sign(UNLOCK, KEY)))

    assert received == sign(UNLOCK, KEY)
    assert verify(received, KEY)


@pytest.mark.parametrize(
    "changes",
    [
        {"bike_id": "B002"},
        {"type": "LOCK"},
        {"expires_at": 1764699999000},
        {"body": {"ride_id": 43}},
        {"sig": "0" * 64},
        {"sig": "é"},
    ],
)
def test_changed_message_fails_verification(changes):
    assert not verify(decode(tampered(**changes)), KEY)


def test_wrong_key_fails_verification():
    assert not verify(sign(UNLOCK, KEY), "another-key")


def test_unsigned_message_omits_sig_and_fails_verification():
    assert b'"sig"' not in encode(UNLOCK)
    assert not verify(decode(encode(UNLOCK)), KEY)


def test_nulls_inside_body_are_signed_and_kept():
    message = Envelope(
        msg_id=uuid.uuid4(), bike_id="B001", dir="up", type=MessageType.ALERT, issued_at=1, seq=1, body={"lat": None}
    )
    received = decode(encode(sign(message, KEY)))

    assert received.body == {"lat": None}
    assert verify(received, KEY)


def test_nan_in_body_fails_verification_without_raising():
    payload = tampered(body={"ride_id": float("nan")})

    try:
        received = decode(payload)
    except ValidationError:
        return
    assert not verify(received, KEY)


@pytest.mark.parametrize(
    "changes",
    [
        {"issued_at": "1764600000000"},
        {"issued_at": 1764600000.5},
        {"dir": "up"},
        {"seq": 1},
        {"expires_at": None},
        {"type": "CONFIG_UPDATE"},
        {"type": "ACK"},
        {"v": 2},
        {"extra": True},
    ],
)
def test_malformed_message_is_rejected(changes):
    with pytest.raises(ValidationError):
        decode(tampered(**changes))


def test_up_message_needs_seq():
    with pytest.raises(ValidationError):
        Envelope(msg_id=uuid.uuid4(), bike_id="B001", dir="up", type=MessageType.ACK, issued_at=1, body={})


def test_each_bike_gets_its_own_key():
    assert derive_bike_key("master", "B001") == derive_bike_key("master", "B001")
    assert derive_bike_key("master", "B001") != derive_bike_key("master", "B002")
    assert derive_bike_key("master", "B001") != derive_bike_key("other", "B001")
