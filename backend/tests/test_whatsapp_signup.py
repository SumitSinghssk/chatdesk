# ruff: noqa: F811  (the `business` fixture is imported from test_inbox and used as a parameter)
"""Connecting through Meta's signup window, the shared webhook, and numbers that stay in the phone app."""
import hashlib
import hmac
import json
import time
import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.database import SessionLocal
from app.main import app
from app.modules.customer.account.models import CustomerNotification
from app.modules.customer.inbox.models import WaContact, WaConversation
from app.modules.customer.whatsapp import service as wa_service
from app.modules.customer.whatsapp import signup
from app.modules.customer.whatsapp.models import WhatsAppAccount
from app.services.whatsapp import WhatsAppError, platform
from app.shared.utils.datetime import now
from tests.test_inbox import BASE, WEB, FakeMeta, business  # noqa: F401

APP_SECRET, VERIFY = "platform-app-secret", "platform-verify-token"
HOOK = "/api/v1/website/whatsapp/webhook"
S = f"{BASE}/whatsapp/signup"
CODE = "one-time-code-from-meta"
RETURN = "https://chat.example.com/meta-signup.html"
SIGNED = {"code": CODE, "redirect_uri": RETURN}


class Meta(FakeMeta):
    """Meta's side of a signup: the numbers in the customer's account, and what we asked it to do."""

    numbers: list[dict] = []
    calls: list[tuple] = []
    register_error: WhatsAppError | None = None
    sync_error: WhatsAppError | None = None

    def waba_numbers(self, waba_id):
        Meta.calls.append(("numbers", waba_id))
        return Meta.numbers

    def subscribe_app(self, waba_id):
        Meta.calls.append(("subscribe", waba_id))

    def unsubscribe_app(self, waba_id):
        Meta.calls.append(("unsubscribe", waba_id))

    def register(self, pin):
        Meta.calls.append(("register", pin))
        if Meta.register_error:
            raise Meta.register_error

    def sync_app_data(self, kind):
        Meta.calls.append(("sync", kind))
        if Meta.sync_error:
            raise Meta.sync_error


def _id():
    return str(uuid.uuid4().int)[:15]


@pytest.fixture()
def meta(business, monkeypatch):
    for key, value in {"META_APP_ID": "123456", "META_APP_SECRET": APP_SECRET, "META_CONFIG_ID": "98765",
                       "META_WEBHOOK_VERIFY_TOKEN": VERIFY}.items():
        monkeypatch.setattr(settings, key, value)
    monkeypatch.setattr(wa_service, "WhatsAppClient", Meta)
    monkeypatch.setattr(platform, "exchange_code", lambda code, redirect_uri: "business-token")
    monkeypatch.setattr(platform, "inspect_token", lambda token: {"expires_at": 0, "waba_ids": []})
    Meta.calls, Meta.register_error, Meta.sync_error = [], None, None
    Meta.waba, Meta.phone = _id(), _id()
    Meta.numbers = [{"id": Meta.phone, "display_phone_number": "+91 99999 11111", "verified_name": "Asha Sweets",
                     "quality_rating": "GREEN", "platform_type": "NOT_APPLICABLE"}]
    return business


def _signup(web, **extra):
    return web.post(S, headers=WEB, json={**SIGNED, "waba_id": Meta.waba, "phone_number_id": Meta.phone, **extra})


def _hook(web, field, value, waba=None, secret=APP_SECRET, meta=True):
    if meta:
        value = {"messaging_product": "whatsapp", "metadata": {"phone_number_id": Meta.phone}, **value}
    body = json.dumps({"object": "whatsapp_business_account", "entry": [
        {"id": waba or Meta.waba, "changes": [{"field": field, "value": value}]}]}).encode()
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return web.post(HOOK, content=body, headers={"X-Hub-Signature-256": sig, "Content-Type": "application/json"})


def _text(text, wa_id="919000000001", **extra):
    return {"id": f"wamid.{uuid.uuid4().hex}", "timestamp": str(int(time.time())), "type": "text",
            "text": {"body": text}, "from": wa_id, **extra}


def _chats(web):
    return web.get(f"{BASE}/inbox/conversations", params={"status": "all"}).json()["data"]


def _connection(web):
    return web.get(f"{BASE}/whatsapp/connection").json()["data"]


def _account(db):
    return db.query(WhatsAppAccount).filter(WhatsAppAccount.phone_number_id == Meta.phone,
                                            WhatsAppAccount.connection_type != "manual").one()


def test_hidden_until_the_platform_app_is_set_up(business, monkeypatch):
    monkeypatch.setattr(settings, "META_APP_ID", "")
    data = business.get(S).json()["data"]
    assert data["enabled"] is False and data["app_id"] is None and "META_APP_ID" in data["missing"]
    monkeypatch.setattr(settings, "APP_ENV", "production")
    assert business.get(S).json()["data"]["missing"] == []  # customers never see setup details
    monkeypatch.setattr(settings, "APP_ENV", "development")
    assert business.post(S, headers=WEB, json=SIGNED).status_code == 422
    assert business.get(HOOK, params={"hub.mode": "subscribe", "hub.verify_token": "", "hub.challenge": "1"}
                        ).status_code == 403


def test_options_never_include_the_secret(meta):
    res = meta.get(S)
    assert res.json()["data"]["enabled"] and res.json()["data"]["config_id"] == "98765"
    assert APP_SECRET not in res.text and VERIFY not in res.text


def test_connect_a_new_number_and_receive_messages(meta):
    res = _signup(meta)
    data = res.json()["data"]
    assert res.status_code == 200, res.text
    assert data["status"] == "connected" and data["connection_type"] == "signup"
    assert data["display_phone_number"] == "+91 99999 11111" and data["token_expires_at"] is None
    assert [c[0] for c in Meta.calls if c[0] != "unsubscribe"] == ["numbers", "subscribe", "register"]
    pin = next(c[1] for c in Meta.calls if c[0] == "register")
    assert len(pin) == 6 and pin not in res.text and "business-token" not in res.text
    with SessionLocal() as db:
        account = _account(db)
        assert "business-token" not in account.access_token and pin not in account.pin_secret

    assert _hook(meta, "messages", {"messages": [_text("Hello")]}, secret="wrong").status_code == 401
    assert _hook(meta, "messages", {"messages": [_text("Hello")]}).status_code == 200
    assert [c["last_message_preview"] for c in _chats(meta)] == ["Hello"]
    # someone else's number is ignored, not delivered here
    other = _hook(meta, "messages", {"metadata": {"phone_number_id": "1"}, "messages": [_text("Not yours")]})
    assert other.status_code == 200 and len(_chats(meta)) == 1


def test_webhook_handshake(meta):
    ok = meta.get(HOOK, params={"hub.mode": "subscribe", "hub.verify_token": VERIFY, "hub.challenge": "42"})
    assert ok.status_code == 200 and ok.text == "42"
    assert meta.get(HOOK, params={"hub.mode": "subscribe", "hub.verify_token": "no", "hub.challenge": "42"}
                    ).status_code == 403


def test_number_must_be_in_the_account_the_token_opens(meta):
    assert _signup(meta, phone_number_id="555555555").status_code == 422
    assert ("subscribe", Meta.waba) not in Meta.calls
    Meta.numbers = []
    res = meta.post(S, headers=WEB, json={**SIGNED, "waba_id": Meta.waba})
    assert res.status_code == 422 and "No phone number" in res.text


def test_expired_code(meta, monkeypatch):
    def refuse(code, redirect_uri):
        raise WhatsAppError("This authorization code has expired", 400, 100)

    monkeypatch.setattr(platform, "exchange_code", refuse)
    res = _signup(meta)
    assert res.status_code == 422 and "try again" in res.text


def test_account_found_from_the_token_when_the_browser_missed_it(meta, monkeypatch):
    monkeypatch.setattr(platform, "inspect_token", lambda token: {"expires_at": 0, "waba_ids": [Meta.waba]})
    res = meta.post(S, headers=WEB, json=SIGNED)
    assert res.status_code == 200 and res.json()["data"]["waba_id"] == Meta.waba


def test_a_number_with_a_pin_asks_for_it(meta):
    Meta.register_error = WhatsAppError("Two step verification PIN Mismatch", 400, 133005)
    data = _signup(meta).json()["data"]
    assert data["status"] == "error" and data["onboarding"]["needs_pin"]
    # checking the status must not hide the missing step
    assert meta.post(f"{BASE}/whatsapp/connection/refresh", headers=WEB).json()["data"]["status"] == "error"
    wrong = meta.post(f"{S}/pin", headers=WEB, json={"pin": "111111"})
    assert wrong.status_code == 422 and "pin" in wrong.json()["errors"]
    Meta.register_error = None
    done = meta.post(f"{S}/pin", headers=WEB, json={"pin": "222222"}).json()["data"]
    assert done["status"] == "connected" and not done["onboarding"].get("needs_pin")


def test_a_number_belongs_to_one_business(meta, client, admin_headers):
    """A second business can't take it, and typing its ID into the manual form receives nothing."""
    assert _signup(meta).status_code == 200
    with TestClient(app, base_url="http://testserver") as other:
        res = other.post(f"{BASE}/auth/register", headers=WEB, json={
            "name": "Other", "email": f"other-{uuid.uuid4().hex[:8]}@example.com",
            "password": "Secret@123", "password_confirmation": "Secret@123"})
        assert res.status_code == 200, res.text
        assert _signup(other).status_code == 409
        manual = other.put(f"{BASE}/whatsapp/connection", headers=WEB, json={
            "waba_id": Meta.waba, "phone_number_id": Meta.phone, "access_token": "guess"})
        assert manual.status_code == 200
        _hook(meta, "messages", {"messages": [_text("Private")]})
        assert _chats(other) == []
    assert [c["last_message_preview"] for c in _chats(meta)] == ["Private"]


def test_switching_to_manual_and_disconnecting(meta):
    _signup(meta)
    keys = {"waba_id": Meta.waba, "phone_number_id": Meta.phone}
    missing = meta.put(f"{BASE}/whatsapp/connection", headers=WEB, json=keys)
    assert missing.status_code == 422  # the platform's token can't be reused for their own app
    data = meta.put(f"{BASE}/whatsapp/connection", headers=WEB, json={**keys, "access_token": "own"}).json()["data"]
    assert data["connection_type"] == "manual" and data["webhook_verified_at"] is None
    assert Meta.calls[-1] == ("unsubscribe", Meta.waba)

    _signup(meta)
    Meta.calls = []
    meta.delete(f"{BASE}/whatsapp/connection", headers=WEB)
    assert Meta.calls == [("unsubscribe", Meta.waba)] and _connection(meta) is None


def _coexist(web):
    Meta.numbers[0].update(is_on_biz_app=True, platform_type="CLOUD_API")
    res = web.post(S, headers=WEB, json={**SIGNED, "waba_id": Meta.waba, "keep_app": True})
    assert res.status_code == 200, res.text
    return res.json()["data"]


def test_keeping_the_phone_app(meta):
    data = _coexist(meta)
    assert data["connection_type"] == "coexistence" and data["onboarding"]["history"] == "requested"
    assert "register" not in [c[0] for c in Meta.calls]  # would log the phone app out
    assert [c[1] for c in Meta.calls if c[0] == "sync"] == ["smb_app_state_sync", "history"]
    Meta.calls = []
    _coexist(meta)  # reconnecting: Meta allows each sync only once
    assert "sync" not in [c[0] for c in Meta.calls]


def test_replies_from_the_phone_show_in_the_chat(meta):
    _coexist(meta)
    _hook(meta, "messages", {"messages": [_text("Are you open?")]})
    assert _chats(meta)[0]["unread_count"] == 1
    echo = _text("Yes, till 9", wa_id="919999911111", to="919000000001")
    for _ in range(2):  # Meta may deliver twice
        assert _hook(meta, "smb_message_echoes", {"message_echoes": [echo]}).status_code == 200
    chats = _chats(meta)
    assert len(chats) == 1 and chats[0]["last_message_preview"] == "Yes, till 9" and chats[0]["unread_count"] == 0
    thread = meta.get(f"{BASE}/inbox/conversations/{chats[0]['id']}/messages").json()["data"]
    thread = thread if isinstance(thread, list) else thread["messages"]
    assert [(m["direction"], m["sent_by"]) for m in thread] == [("in", None), ("out", "WhatsApp Business app")]
    with SessionLocal() as db:
        assert db.get(WaConversation, chats[0]["id"]).waiting_since is None


def test_contacts_and_old_chats_are_copied_quietly(meta):
    _coexist(meta)
    person = {"full_name": "Ravi Kumar", "first_name": "Ravi", "phone_number": "919000000002"}
    _hook(meta, "smb_app_state_sync", {"state_sync": [
        {"type": "contact", "action": "add", "contact": person},
        {"type": "contact", "action": "remove", "contact": {"phone_number": "919000000003"}},
        {"type": "contact", "action": "add", "contact": {"user_id": "no-phone"}}]})

    old = str(int(time.time()) - 40 * 86400)
    photo = f"wamid.{uuid.uuid4().hex}"
    messages = [
        {**_text("2 kg please", wa_id="919000000002"), "timestamp": old, "history_context": {"status": "READ"}},
        {**_text("Done", wa_id="919999911111"), "timestamp": str(int(old) + 60), "history_context": {"status": "read"}},
        {"id": photo, "from": "919000000002", "timestamp": str(int(old) + 120), "type": "media_placeholder"}]
    chunk = {"history": [{"metadata": {"phase": 1, "chunk_order": 1, "progress": 100},
                          "threads": [{"id": "919000000002", "messages": messages}]}]}
    _hook(meta, "history", chunk)
    _hook(meta, "history", chunk)
    _hook(meta, "history", {"history": [{"metadata": {"progress": 55}, "threads": []}]})  # late chunk
    _hook(meta, "history", {"messages": [{"id": photo, "from": "919000000002", "type": "image",
                                          "image": {"id": "M1", "mime_type": "image/jpeg"}}]})

    chats = _chats(meta)
    assert len(chats) == 1 and chats[0]["status"] == "resolved" and chats[0]["unread_count"] == 0
    thread = meta.get(f"{BASE}/inbox/conversations/{chats[0]['id']}/messages").json()["data"]
    thread = thread if isinstance(thread, list) else thread["messages"]
    assert [(m["direction"], m["type"]) for m in thread] == [("in", "text"), ("out", "text"), ("in", "image")]
    assert _connection(meta)["onboarding"] == {"contacts": "requested", "history": "done", "progress": 100}
    with SessionLocal() as db:
        account = _account(db)
        saved = db.query(WaContact).filter(WaContact.customer_id == account.customer_id).all()
        assert [(c.name, c.wa_id) for c in saved] == [("Ravi Kumar", "919000000002")]
        # old messages don't open the 24-hour window or alert anyone
        assert db.get(WaConversation, chats[0]["id"]).last_inbound_at is None
        assert db.query(CustomerNotification).filter(CustomerNotification.customer_id == account.customer_id,
                                                     CustomerNotification.event == "new_message").count() == 0


def test_declined_history(meta):
    _coexist(meta)
    _hook(meta, "history", {"history": [{"errors": [{"code": 2593109, "title": "History sync is turned off"}]}]})
    assert _connection(meta)["onboarding"]["history"] == "declined"


def test_disconnected_from_the_phone(meta):
    _coexist(meta)
    # this event names the WhatsApp account inside waba_info; entry.id can be the business portfolio
    _hook(meta, "account_update", {"event": "PARTNER_REMOVED", "waba_info": {"waba_id": Meta.waba}}, waba="777",
          meta=False)
    data = _connection(meta)
    assert data["status"] == "error" and "Reconnect" in data["last_error"]
    Meta.calls = []
    assert _coexist(meta)["status"] == "connected"
    assert len([c for c in Meta.calls if c[0] == "sync"]) == 2  # a fresh connection may copy again


def test_hourly_job_retries_sync_and_warns_before_expiry(meta):
    Meta.sync_error = WhatsAppError("Temporary", 500, 2)
    assert _coexist(meta)["onboarding"]["contacts"] == "failed"
    Meta.sync_error = None
    with SessionLocal() as db:
        account = _account(db)
        account.token_expires_at = now() + timedelta(days=2, hours=5)
        db.commit()
        signup.housekeeping(db)
        signup.housekeeping(db)  # no second warning for the same stage

        def alerts():
            return [n.title for n in db.query(CustomerNotification).filter(
                CustomerNotification.customer_id == account.customer_id,
                CustomerNotification.event == "whatsapp_problem").order_by(CustomerNotification.id)]

        db.refresh(account)
        assert account.onboarding["contacts"] == "requested" and account.status == "connected"
        assert len(alerts()) == 1 and "expires in 3 days" in alerts()[0]
        account.token_expires_at = now() - timedelta(minutes=1)
        db.commit()
        signup.housekeeping(db)
        db.refresh(account)
        assert account.status == "error" and "expired" in alerts()[-1]


def test_choosing_between_several_numbers(meta, monkeypatch):
    """"Continue as ..." in Meta's window names no number, so the customer chooses here."""
    monkeypatch.setattr(platform, "inspect_token", lambda token: {"expires_at": 0, "waba_ids": [Meta.waba]})
    second = {**Meta.numbers[0], "id": _id(), "display_phone_number": "+91 99999 22222"}
    Meta.numbers = [Meta.numbers[0], second]
    res = meta.post(S, headers=WEB, json=SIGNED)
    data = res.json()["data"]
    assert [n["phone_number_id"] for n in data["choose"]] == [Meta.phone, second["id"]]
    assert "business-token" not in res.text and _connection(meta)["connection_type"] == "manual"  # nothing changed yet
    pick = {"waba_id": Meta.waba, "phone_number_id": second["id"]}
    assert meta.post(S, headers=WEB, json={**pick, "ticket": "made-up"}).status_code == 422
    done = meta.post(S, headers=WEB, json={**pick, "ticket": data["ticket"]}).json()["data"]
    assert done["status"] == "connected" and done["display_phone_number"] == "+91 99999 22222"

    with TestClient(app, base_url="http://testserver") as other:  # a ticket works only for the business that got it
        other.post(f"{BASE}/auth/register", headers=WEB, json={
            "name": "Other", "email": f"other-{uuid.uuid4().hex[:8]}@example.com",
            "password": "Secret@123", "password_confirmation": "Secret@123"})
        assert other.post(S, headers=WEB, json={**pick, "ticket": data["ticket"]}).status_code == 422
    monkeypatch.setattr(signup, "now", lambda: now() + timedelta(minutes=16))
    assert meta.post(S, headers=WEB, json={**pick, "ticket": data["ticket"]}).status_code == 422


def test_platform_calls(monkeypatch):
    """What is actually sent to Meta for the code and the token check."""
    from app.services.whatsapp.client import WhatsAppClient

    monkeypatch.setattr(settings, "META_APP_ID", "123")
    monkeypatch.setattr(settings, "META_APP_SECRET", "s3cret")
    seen = []

    def fake(self, method, path, body=None, auth=True):
        seen.append((method, path, auth, self.access_token))
        if path.startswith("oauth"):
            return {"access_token": "T", "token_type": "bearer"}
        return {"data": {"expires_at": 1800000000, "granular_scopes": [
            {"scope": "whatsapp_business_management", "target_ids": [111]},
            {"scope": "whatsapp_business_messaging", "target_ids": [222]}]}}

    monkeypatch.setattr(WhatsAppClient, "_request", fake)
    assert platform.exchange_code("a b", RETURN) == "T"
    assert seen[0] == ("GET", "oauth/access_token?client_id=123&client_secret=s3cret"
                       "&redirect_uri=https%3A%2F%2Fchat.example.com%2Fmeta-signup.html&code=a+b", False, "")
    assert platform.inspect_token("T") == {"expires_at": 1800000000, "waba_ids": ["111"]}
    assert seen[1][1] == "debug_token?input_token=T" and seen[1][3] == "123|s3cret"


def test_accounts_are_looked_up_when_the_token_names_none(monkeypatch):
    from app.services.whatsapp.client import WhatsAppClient

    def fake(self, method, path, body=None, auth=True):
        if path.startswith("debug_token"):
            return {"data": {"expires_at": 0, "type": "SYSTEM_USER", "granular_scopes": [
                {"scope": "whatsapp_business_management"}]}}
        if path.startswith("me?"):
            return {"client_business_id": "77"}
        if path.startswith("77/owned"):
            return {"data": [{"id": "111"}, {"id": "222"}]}
        if path.startswith("77/client"):
            return {"data": [{"id": "222"}]}
        raise WhatsAppError("(#100) Tried accessing nonexisting field", 400, 100)

    monkeypatch.setattr(WhatsAppClient, "_request", fake)
    assert platform.inspect_token("T")["waba_ids"] == ["111", "222"]
