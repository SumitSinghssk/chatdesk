"""Connecting a number through Meta's signup window (Embedded Signup), the way WATI does it.

The browser opens Meta's window and hands us a one-time code plus the IDs the customer picked. Everything that
matters happens here: the code becomes the customer's token, and that token (not the browser) proves the WhatsApp
account and number are theirs.
"""

import json
import logging
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.crypto import decrypt_secret, encrypt_secret
from app.modules.customer.account.models import Customer
from app.modules.customer.auth.service import field_error
from app.modules.customer.whatsapp import service
from app.modules.customer.whatsapp.models import WhatsAppAccount
from app.modules.customer.whatsapp.schemas import PinSchema, SignupSchema
from app.services.whatsapp import GRAPH_API_VERSION, WhatsAppError, platform
from app.shared.utils.datetime import iso, now

logger = logging.getLogger(__name__)

PIN_MISMATCH = 133005
SYNC_KINDS = {"contacts": "smb_app_state_sync", "history": "history"}  # Meta wants contacts first
SYNC_WINDOW = timedelta(hours=24)
TICKET_LIFE = timedelta(minutes=15)
MAX_ACCOUNTS = 10
TAKEN = ("This number is already connected to another ChatDesk account. Disconnect it there first, "
         "or connect a different number.")


def options() -> dict:
    """What the browser needs to open Meta's window. Nothing here is secret."""
    on = settings.meta_signup_enabled
    return {"status": True, "data": {
        "enabled": on,
        "app_id": settings.META_APP_ID if on else None,
        "config_id": settings.META_CONFIG_ID if on else None,
        "graph_api_version": GRAPH_API_VERSION,
        # names only, to help whoever is setting the platform up; customers on a live site never see them
        "missing": [] if settings.is_production else settings.meta_signup_missing,
    }}


def _client(account: WhatsAppAccount):
    return service.WhatsAppClient(account.phone_number_id, decrypt_secret(account.access_token) or "")


def _refuse(exc: WhatsAppError) -> HTTPException:
    return HTTPException(422, detail=f"Meta said: {exc.details or exc}")


def _open_ticket(ticket: str, customer: Customer) -> dict:
    data = json.loads(decrypt_secret(ticket) or "{}")
    if data.get("customer") != customer.id or data.get("until", 0) < now().timestamp():
        raise HTTPException(422, detail="That took too long. Please continue with Facebook again.")
    return data


def _choose(customer: Customer, token: str, scope: dict, found: list[tuple[str, dict]]) -> dict:
    """Several numbers: the browser shows them and comes back with a ticket (the token, sealed) and a choice."""
    ticket = encrypt_secret(json.dumps({"customer": customer.id, "token": token, "scope": scope,
                                        "until": (now() + TICKET_LIFE).timestamp()}))
    return {"status": True, "message": "Choose a number", "data": {"ticket": ticket, "choose": [
        {"waba_id": waba_id, "phone_number_id": str(n["id"]), "display_phone_number": n.get("display_phone_number"),
         "verified_name": n.get("verified_name"), "on_phone_app": bool(n.get("is_on_biz_app"))}
        for waba_id, n in found]}}


def connect(db: Session, customer: Customer, payload: SignupSchema) -> dict:
    if not settings.meta_signup_enabled:
        raise HTTPException(422, detail="Connecting with Facebook isn't set up yet. Use the manual option.")
    if payload.ticket:
        sealed = _open_ticket(payload.ticket, customer)
        token, scope = sealed["token"], sealed["scope"]
    else:
        try:
            token = platform.exchange_code(payload.code, payload.redirect_uri)
        except WhatsAppError as exc:
            logger.warning("Meta refused a WhatsApp signup code: %s", exc)
            raise HTTPException(422, detail="Meta's sign-in expired or couldn't be confirmed. Please try again."
                                ) from exc
        try:
            scope = platform.inspect_token(token)
        except WhatsAppError:  # costs us the expiry date, and the accounts if the browser missed them
            logger.warning("Couldn't inspect a WhatsApp signup token", exc_info=True)
            scope = {"expires_at": 0, "waba_ids": []}

    logger.warning("WhatsApp signup: the window named account %s, number %s; the token covers %s", payload.waba_id,
                payload.phone_number_id, scope["waba_ids"])
    # "Continue as ..." in Meta's window skips the steps that name the account and number
    waba_ids = [payload.waba_id] if payload.waba_id else scope["waba_ids"][:MAX_ACCOUNTS]
    if not waba_ids:
        raise HTTPException(422, detail="No WhatsApp account was shared. Please try again, choose Edit settings in "
                                        "Meta's window and select your WhatsApp account.")
    try:
        found = [(waba_id, n) for waba_id in waba_ids for n in service.WhatsAppClient("", token).waba_numbers(waba_id)]
    except WhatsAppError as exc:
        raise _refuse(exc) from exc
    if payload.phone_number_id:
        found = [(w, n) for w, n in found if str(n.get("id")) == payload.phone_number_id]
        if not found:
            raise HTTPException(422, detail="That number isn't in the WhatsApp account you chose. Please try again.")
    elif payload.keep_app:  # Meta names only the account, not the number
        found = [(w, n) for w, n in found if n.get("is_on_biz_app")] or found
    if not found:
        raise HTTPException(422, detail="No phone number was added in Meta's window. Please try again and finish "
                                        "the phone number step.")
    if len(found) > 1:
        return _choose(customer, token, scope, found)
    waba_id, number = found[0]
    phone_id = str(number["id"])
    coexistence = bool(number.get("is_on_biz_app")) or payload.keep_app

    account = service._account(db, customer)
    service.check_not_taken(db, customer, account, phone_id)
    owner = (db.query(WhatsAppAccount.id)
             .filter(WhatsAppAccount.phone_number_id == phone_id, WhatsAppAccount.connection_type != "manual",
                     WhatsAppAccount.customer_id != customer.id).first())
    if owner is not None:
        raise HTTPException(409, detail=TAKEN)

    client = service.WhatsAppClient(phone_id, token)
    try:
        client.subscribe_app(waba_id)
    except WhatsAppError as exc:
        raise _refuse(exc) from exc

    same = account is not None and account.phone_number_id == phone_id
    if account is None:
        account = WhatsAppAccount(customer_id=customer.id, webhook_key=secrets.token_urlsafe(24),
                                  verify_token=secrets.token_urlsafe(24))
        db.add(account)
    elif account.waba_id != waba_id:
        leave(db, account)
    # reconnecting keeps what was already copied from the phone app: Meta allows each sync only once
    keep = same and coexistence and account.connection_type == "coexistence"
    account.onboarding = (dict(account.onboarding or {}) if keep else {}) or {"since": iso(now())}
    if not same:
        account.pin_secret = None
    account.waba_id, account.phone_number_id = waba_id, phone_id
    account.business_id = payload.business_id
    account.access_token = encrypt_secret(token)
    account.app_secret = None  # events are signed with the platform's secret
    account.connection_type = "coexistence" if coexistence else "signup"
    account.token_expires_at = (datetime.fromtimestamp(scope["expires_at"], timezone.utc).replace(tzinfo=None)
                                if scope["expires_at"] else None)
    account.webhook_verified_at = now()
    account.display_phone_number = number.get("display_phone_number")
    account.verified_name = number.get("verified_name")
    account.quality_rating = number.get("quality_rating")
    account.messaging_limit_tier = number.get("messaging_limit_tier")
    account.status, account.last_error = "connected", None

    # a number from the phone app is registered already; so is one that works on the Cloud API
    if not coexistence and number.get("platform_type") != "CLOUD_API":
        _register(account, client, decrypt_secret(account.pin_secret) or f"{secrets.randbelow(10**6):06d}")
    try:
        db.commit()  # before the sync: its first events can arrive at once
    except IntegrityError as exc:  # two people connected the same number at the same moment
        db.rollback()
        raise HTTPException(409, detail=TAKEN) from exc
    if coexistence:
        request_sync(account, client)
        db.commit()
    message = "WhatsApp number connected" if account.status == "connected" else "Almost done. One step is left."
    return {"status": True, "message": message, "data": service._serialize(account)}


def _register(account: WhatsAppAccount, client, pin: str) -> None:
    state = {k: v for k, v in (account.onboarding or {}).items() if k not in ("needs_pin", "unregistered")}
    try:
        client.register(pin)
        account.pin_secret = encrypt_secret(pin)
        account.status, account.last_error = "connected", None
    except WhatsAppError as exc:
        account.status = "error"
        state["unregistered"] = True
        state["needs_pin"] = exc.code == PIN_MISMATCH
        account.last_error = ("This number already has a two-step verification PIN. Enter it to finish."
                              if state["needs_pin"] else f"The number couldn't be turned on: {exc.details or exc}")
    account.onboarding = state


def register(db: Session, customer: Customer, payload: PinSchema) -> dict:
    """Finishes a number whose registration failed, with the PIN its owner set earlier."""
    account = service._account(db, customer)
    if account is None or account.connection_type != "signup":
        raise HTTPException(404, detail="Connect a WhatsApp number first")
    _register(account, _client(account), payload.pin)
    db.commit()
    if account.status != "connected":
        raise field_error(422, "pin", "That PIN isn't right" if account.onboarding.get("needs_pin")
                          else account.last_error)
    return {"status": True, "message": "WhatsApp number connected", "data": service._serialize(account)}


def request_sync(account: WhatsAppAccount, client) -> int:
    """Asks Meta for the phone app's contacts and chats. Allowed once, within 24 hours of connecting."""
    state = dict(account.onboarding or {})
    asked = 0
    for name, kind in SYNC_KINDS.items():
        if state.get(name) not in (None, "failed"):
            continue
        try:
            client.sync_app_data(kind)
            state[name] = "requested"
            asked += 1
        except WhatsAppError as exc:
            state[name] = "failed"
            logger.warning("WhatsApp %s sync for account %s failed: %s", name, account.id, exc)
    account.onboarding = state
    return asked


def leave(db: Session, account: WhatsAppAccount) -> None:
    """Stops Meta sending us a WhatsApp account's events, unless another of our numbers is in it."""
    if not account.on_platform:
        return
    others = (db.query(WhatsAppAccount.id)
              .filter(WhatsAppAccount.waba_id == account.waba_id, WhatsAppAccount.connection_type != "manual",
                      WhatsAppAccount.id != account.id).first())
    if others is not None:
        return
    try:
        _client(account).unsubscribe_app(account.waba_id)
    except WhatsAppError:  # an expired token can't unsubscribe; events for unknown numbers are ignored anyway
        logger.info("Couldn't unsubscribe from WhatsApp account %s", account.waba_id)


def _since(account: WhatsAppAccount) -> datetime | None:
    value = (account.onboarding or {}).get("since")
    return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None) if value else None


def housekeeping(db: Session) -> tuple[int, int, int]:
    """Hourly: retries a failed phone-app sync and deals with tokens that expire. Returns (synced, warned, expired)."""
    from app.modules.customer.account import notify

    synced = warned = expired = 0
    current = now()
    for account in (db.query(WhatsAppAccount).filter(WhatsAppAccount.connection_type == "coexistence",
                                                     WhatsAppAccount.status == "connected").all()):
        state, since = account.onboarding or {}, _since(account)
        if since and current - since < SYNC_WINDOW and "failed" in (state.get("contacts"), state.get("history")):
            synced += request_sync(account, _client(account))
            db.commit()

    for account in (db.query(WhatsAppAccount)
                    .filter(WhatsAppAccount.connection_type != "manual", WhatsAppAccount.token_expires_at.is_not(None),
                            WhatsAppAccount.token_expires_at <= current + timedelta(days=7)).all()):
        left = account.token_expires_at - current
        if left <= timedelta(0):
            stage, title = "expired", "Your WhatsApp connection expired"
            if account.status != "error":
                account.status = "error"
                account.last_error = "The connection to Meta expired. Reconnect to keep sending and receiving messages."
                expired += 1
        else:
            stage = next(day for day in (1, 3, 7) if left <= timedelta(days=day))
            title = f"Your WhatsApp connection expires in {stage} day{'' if stage == 1 else 's'}"
        warned += notify.notify(
            db, notify.managers(db, account.customer_id), "whatsapp_problem", title,
            "Open WhatsApp setup and choose Reconnect. It takes a minute and nothing is lost.",
            notify.customer_urls.WHATSAPP,
            once_key=f"whatsapp-token:{account.id}:{account.token_expires_at:%Y%m%d}:{stage}",
            number_id=account.customer_id)
        db.commit()
    return synced, warned, expired
