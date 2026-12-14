import base64
import hashlib

from app.broker_users import ITERATIONS, hash_password, password_lines
from app.config import settings
from app.mqtt import BROKER_USER
from protocol.envelope import derive_backend_mqtt_password, derive_bike_key, derive_bike_mqtt_password


def test_password_hash_uses_mosquittos_format():
    scheme, iterations, salt, digest = hash_password("secret", salt=b"0123456789ab").removeprefix("$").split("$")
    assert (scheme, int(iterations)) == ("7", ITERATIONS)
    assert base64.b64decode(salt) == b"0123456789ab"
    assert base64.b64decode(digest) == hashlib.pbkdf2_hmac("sha512", b"secret", b"0123456789ab", ITERATIONS)


def test_each_hash_has_its_own_salt():
    assert hash_password("secret") != hash_password("secret")


def test_each_login_has_a_different_password():
    master = settings.command_master_key
    bike_key = derive_bike_key(master, "B001")
    passwords = {
        derive_bike_mqtt_password(bike_key),
        derive_bike_mqtt_password(derive_bike_key(master, "B002")),
        derive_backend_mqtt_password(master),
        bike_key,
    }
    assert len(passwords) == 4


def test_password_file_has_the_backend_and_every_bike():
    users = [line.split(":")[0] for line in password_lines(["B001", "B002"])]
    assert users == [BROKER_USER, "B001", "B002"]
