import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.store import Store

import uuid
class KeyClient(TestClient):
    def post(self,*args,**kwargs):
        kwargs.setdefault('headers',{'Idempotency-Key':str(uuid.uuid4())})
        return super().post(*args,**kwargs)
client = KeyClient(app)


def new_session() -> str:
    resp = client.post("/api/sessions")
    assert resp.status_code == 201
    return resp.json()["session_id"]


def test_health():
    assert client.get("/health").json() == {"status": "ok"}


def test_full_path_to_order():
    sid = new_session()
    turn = client.post(f"/api/sessions/{sid}/messages", json={"text": "к морю в ноябре"}).json()
    assert any(b["type"] == "question_card" for b in turn["messages"][-1]["blocks"])

    turn = client.post(f"/api/sessions/{sid}/actions",
                       json={"type": "answer_question", "question_id": "q_origin", "option_ids": ["MOW"]}).json()
    assert turn["state"]["stage"] == "destinations"
    dest = turn["state"]["destinations"][0]["destination_id"]

    turn = client.post(f"/api/sessions/{sid}/actions", json={"type": "select_destination", "destination_id": dest}).json()
    bundles = turn["state"]["bundles"]
    assert {b["label"] for b in bundles} == {"cheapest", "balanced", "comfort"}

    turn = client.post(f"/api/sessions/{sid}/actions", json={"type": "select_bundle", "bundle_id": bundles[1]["bundle_id"]}).json()
    cart = client.get(f"/api/sessions/{sid}/cart").json()
    assert cart["bundle"] is not None and cart["ready"]

    order = client.post(f"/api/sessions/{sid}/checkout", json={"contact_name": "Иван", "payment_method": "mock_card"})
    assert order.status_code == 201
    order_id = order.json()["order_id"]
    again = client.post(f"/api/sessions/{sid}/checkout", json={"contact_name": "Иван", "payment_method": "mock_card"})
    assert again.json()["order_id"] == order_id, "повторная оплата не создаёт второй заказ"

    req = client.post(f"/api/orders/{order_id}/requests", json={"kind": "early_checkin", "comment": "прилёт в 7"})
    assert req.status_code == 201
    assert client.get(f"/api/orders/{order_id}").json()["requests"][0]["kind"] == "early_checkin"


def test_history_is_kept_with_trace():
    sid = new_session()
    client.post(f"/api/sessions/{sid}/messages", json={"text": "к морю"})
    view = client.get(f"/api/sessions/{sid}").json()
    roles = [m["role"] for m in view["messages"]]
    assert roles == ["agent", "user", "agent"]
    assert "trace" in view["messages"][-1]


@pytest.mark.parametrize("path, body", [
    ("/api/sessions/nope/messages", {"text": "привет"}),
    ("/api/sessions/nope/actions", {"type": "reset"}),
])
def test_unknown_session_404(path, body):
    assert client.post(path, json=body).status_code == 404


def test_profile_name_accepted_in_messages_and_actions():
    sid = new_session()
    turn = client.post(f"/api/sessions/{sid}/messages", json={"text": "к морю в ноябре", "user_name": "Андрей"})
    assert turn.status_code == 200
    assert all("Андрей" not in m["text"] for m in turn.json()["messages"])
    turn = client.post(f"/api/sessions/{sid}/actions", json={"type": "answer_question", "question_id": "q_origin",
                                                             "option_ids": ["MOW"], "user_name": "Андрей"})
    assert turn.status_code == 200 and turn.json()["state"]["stage"] == "destinations"


def test_bad_action_422():
    sid = new_session()
    assert client.post(f"/api/sessions/{sid}/actions", json={"type": "fly_to_moon"}).status_code == 422
    assert client.post(f"/api/sessions/{sid}/actions", json={"type": "reset", "junk": 1}).status_code == 422
    assert client.post(f"/api/sessions/{sid}/messages", json={"text": ""}).status_code == 422


def test_checkout_empty_cart_409():
    sid = new_session()
    resp = client.post(f"/api/sessions/{sid}/checkout", json={"contact_name": "Иван", "payment_method": "mock_card"})
    assert resp.status_code == 409


def test_unknown_bundle_409():
    sid = new_session()
    assert client.post(f"/api/sessions/{sid}/cart", json={"bundle_id": "b_nope"}).status_code == 409


def test_session_survives_restart(tmp_path):
    first = Store()
    session = first.new_session()
    first.add_message(session, "user", "к морю")
    session["state"]["stage"] = "destinations"
    first.save_session(session)

    second = Store()  # как после рестарта контейнера
    restored = second.get_session(session["id"])
    assert restored["state"]["stage"] == "destinations"
    assert restored["messages"][0]["text"] == "к морю"
