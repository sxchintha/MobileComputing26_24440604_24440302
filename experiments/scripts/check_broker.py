"""Check that the broker enforces its security. Run `make broker-check` with the broker up in auth or tls mode.

In tls mode with the backend running (`make sim security=tls`), it also checks the backend's HTTPS. It uses the credentials from .env, as `make sim` does, and exits non-zero if any check fails.
"""

import asyncio
import ssl
import sys
from pathlib import Path

import aiomqtt
import httpx

from app.config import settings
from app.mqtt import BROKER_USER
from protocol.envelope import derive_backend_mqtt_password, derive_bike_key, derive_bike_mqtt_password

HOST = "localhost"
CA = Path(__file__).resolve().parents[2] / "docker" / "mosquitto" / "certs" / "ca.pem"
BIKE, OTHER_BIKE = "B001", "B002"
WAIT_SECONDS = 5
API_PORT = 8000

failures: list[str] = []


def client(
    user: str | None = None, password: str | None = None, port: int = 1883, ca: Path | None = None
) -> aiomqtt.Client:
    tls = aiomqtt.TLSParameters(ca_certs=str(ca)) if ca else None
    return aiomqtt.Client(HOST, port, username=user, password=password, tls_params=tls, timeout=WAIT_SECONDS)


def bike_login(bike: str = BIKE) -> tuple[str, str]:
    return bike, derive_bike_mqtt_password(derive_bike_key(settings.command_master_key, bike))


def backend_login() -> tuple[str, str]:
    return BROKER_USER, derive_backend_mqtt_password(settings.command_master_key)


def report(name: str, passed: bool) -> None:
    print(f"{'ok  ' if passed else 'FAIL'} {name}")
    if not passed:
        failures.append(name)


async def is_refused(
    user: str | None = None, password: str | None = None, port: int = 1883, ca: Path | None = None
) -> bool:
    try:
        async with client(user, password, port, ca):
            return False
    except aiomqtt.MqttError:
        return True


async def heard(listener: aiomqtt.Client, sentinel: bytes) -> list[str]:
    """Topics heard up to the sentinel message, which is published last."""
    topics: list[str] = []
    async with asyncio.timeout(WAIT_SECONDS):
        async for message in listener.messages:
            if message.payload == sentinel:
                return topics
            topics.append(str(message.topic))
    return topics


async def check_topic_rules(port: int, ca: Path | None) -> None:
    bike, backend = bike_login(), backend_login()
    async with client(*bike, port, ca) as lock, client(*backend, port, ca) as server:
        # Subscribing to every bike's topics is allowed; only its own messages are delivered.
        await lock.subscribe("bikes/+/cmd", qos=1)
        await server.subscribe("bikes/+/ack", qos=1)
        await server.publish(f"bikes/{OTHER_BIKE}/cmd", b"for another bike", qos=1)
        await lock.publish(f"bikes/{BIKE}/cmd", b"a bike sending a command", qos=1)
        await server.publish(f"bikes/{BIKE}/cmd", b"for this bike", qos=1)
        await server.publish(f"bikes/{BIKE}/cmd", b"end", qos=1)
        received = await heard(lock, b"end")
        report("a bike hears only its own commands, and only from the backend", received == [f"bikes/{BIKE}/cmd"])

        await lock.publish(f"bikes/{OTHER_BIKE}/ack", b"forged reply", qos=1)
        await lock.publish(f"bikes/{BIKE}/ack", b"end", qos=1)
        received = await heard(server, b"end")
        report("a bike cannot write another bike's topics", received == [])


async def answers(url: str, ca: Path | None = None) -> bool:
    verify = ssl.create_default_context(cafile=str(ca)) if ca else True
    try:
        async with httpx.AsyncClient(verify=verify, timeout=WAIT_SECONDS) as api:
            return (await api.get(f"{url}/health")).is_success
    except httpx.TransportError:
        return False


async def check_https() -> None:
    secure = f"https://{HOST}:{API_PORT}"
    if not await answers(secure, CA):
        print("skipping the HTTPS checks: no backend answers over HTTPS (start `make sim security=tls`)")
        return
    report("HTTPS: a client that does not trust the CA refuses the backend", not await answers(secure))
    report("HTTPS: the backend does not answer plain HTTP", not await answers(f"http://{HOST}:{API_PORT}"))


async def main() -> None:
    open_broker = not await is_refused()
    report("the broker refuses a client with no login", not open_broker)
    if open_broker:
        sys.exit("the broker is in open mode; start it with `make up security=auth` or `security=tls`")
    report("the broker refuses a wrong password", await is_refused(user=BIKE, password="wrong"))
    report("a bike cannot log in as the backend", await is_refused(user=BROKER_USER, password=bike_login()[1]))
    report("a bike with a valid login connects", not await is_refused(user=bike_login()[0], password=bike_login()[1]))
    await check_topic_rules(1883, None)

    if not CA.exists():
        print("skipping the TLS checks: no certificates (run `make broker-setup`)")
    else:
        user, password = bike_login()
        report("TLS: a client that trusts the CA connects", not await is_refused(user, password, 8883, CA))
        report("TLS: plain MQTT on the TLS port fails", await is_refused(user, password, 8883))
        await check_topic_rules(8883, CA)
        await check_https()

    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    asyncio.run(main())
