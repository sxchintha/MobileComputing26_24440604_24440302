"""Stage 9 of theft detection: the operator dashboard page and its data."""

from app.mqtt import Inbox
from tests.conftest import auth_headers
from tests.test_theft_edge import send_alert, theft_body
from tests.test_theft_operator import operator_headers
from tests.test_unlock import RICH


async def test_page_is_served_without_data(client):
    resp = await client.get("/ops")
    assert resp.status_code == 200 and "leaflet" in resp.text and "B001" not in resp.text


async def test_page_reads_the_role_from_an_endpoint_that_exists(client):
    # The page's sign-in once asked /auth/me (404), so every account was told it was not an operator.
    page = (await client.get("/ops")).text
    assert 'fetch("/me"' in page and "/auth/me" not in page
    me = await client.get("/me", headers=await operator_headers(client))
    assert me.json()["role"] == "operator"


async def test_state_needs_an_operator(client):
    assert (await client.get("/ops/state")).status_code == 401
    assert (await client.get("/ops/state", headers=await auth_headers(client, RICH))).status_code == 403


async def test_state_has_area_bikes_and_open_alerts(client):
    await send_alert(Inbox(), theft_body())
    state = (await client.get("/ops/state", headers=await operator_headers(client))).json()
    assert len(state["geofence"]["polygon"]) >= 3
    b001 = next(b for b in state["bikes"] if b["bike"] == "B001")
    assert b001["status"] == "frozen" and b001["lat"] is not None
    [alert] = state["alerts"]
    assert (alert["bike"], alert["type"]) == ("B001", "motion_theft")


async def test_alert_detail_has_trail_and_audit(client):
    await send_alert(Inbox(), theft_body())
    headers = await operator_headers(client)
    alert_id = (await client.get("/alerts", headers=headers)).json()[0]["id"]
    await client.post(f"/alerts/{alert_id}/silence", headers=headers)
    detail = (await client.get(f"/alerts/{alert_id}", headers=headers)).json()
    assert detail["alert"]["status"] == "silenced"
    assert len(detail["trail"]) == 1
    assert [a["action"] for a in detail["audit"]] == ["silence"]
    assert detail["audit"][0]["by"] == "operator@example.com"
