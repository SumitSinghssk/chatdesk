import hmac
import json
import logging

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.crypto import decrypt_secret
from app.core.database import SessionLocal
from app.modules.customer.automation import engine as auto_replies
from app.modules.customer.inbox.processor import TEMPLATE_FIELDS, process_payload
from app.modules.customer.whatsapp.models import WhatsAppAccount, WhatsAppWebhookEvent
from app.services.whatsapp import verify_signature
from app.shared.utils.datetime import now

logger = logging.getLogger(__name__)


def _account(db: Session, webhook_key: str) -> WhatsAppAccount | None:
    return db.query(WhatsAppAccount).filter(WhatsAppAccount.webhook_key == webhook_key).first()


def verify(db: Session, webhook_key: str, mode: str | None, token: str | None, challenge: str | None) -> str | None:
    """Meta's GET handshake. Returns the challenge to echo back, or None to refuse."""
    account = _account(db, webhook_key)
    if account is None or mode != "subscribe" or not challenge or token != account.verify_token:
        return None
    account.webhook_verified_at = now()
    db.commit()
    return challenge


def _kinds(payload: dict) -> list[str]:
    kinds = []
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            field = change.get("field")
            if value.get("messages"):
                kinds.append("message")
            elif value.get("statuses"):
                kinds.append("status")
            elif field in ("message_template_status_update", "message_template_quality_update",
                           "template_category_update"):
                kinds.append("template")
            else:
                kinds.append(field or "other")
    return kinds or ["other"]


def _route(db: Session, account: WhatsAppAccount, payload: dict) -> list[tuple[WhatsAppAccount, dict]]:
    """Splits a payload between the workspace's numbers.

    One Meta app has one webhook URL, so a business with several numbers in it gets every number's
    events at whichever URL it set. Messages and statuses go to the number they were sent to
    (metadata.phone_number_id); template updates go to every number of that WhatsApp Business
    Account (entry.id), since each number keeps its own copy of the templates.
    """
    from app.modules.customer.account.models import Customer

    owner = db.get(Customer, account.customer_id)
    main_id = (owner.parent_id or owner.id) if owner else account.customer_id
    siblings = (db.query(WhatsAppAccount).join(Customer, Customer.id == WhatsAppAccount.customer_id)
                .filter((Customer.id == main_id) | (Customer.parent_id == main_id), Customer.not_deleted(),
                        WhatsAppAccount.status != "disconnected").all())
    if len(siblings) <= 1:
        return [(account, payload)]
    by_phone = {a.phone_number_id: a for a in siblings}
    parts: dict[int, tuple[WhatsAppAccount, list]] = {}
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            if change.get("field") in TEMPLATE_FIELDS:
                targets = [a for a in siblings if a.waba_id == str(entry.get("id"))] or [account]
            else:
                phone_id = (value.get("metadata") or {}).get("phone_number_id")
                targets = [by_phone.get(phone_id, account)]
            for target in targets:
                parts.setdefault(target.id, (target, []))[1].append({"id": entry.get("id"), "changes": [change]})
    return [(target, {**payload, "entry": entries}) for target, entries in parts.values()] or [(account, payload)]


def receive(db: Session, webhook_key: str, body: bytes, signature: str | None) -> tuple[int, str]:
    """Stores the raw event, then turns it into contacts, conversations and messages.

    The raw event is committed first, so a processing error never loses data: Meta still gets
    a 200 (it would otherwise retry for days) and the event stays unprocessed for replay.
    """
    account = _account(db, webhook_key)
    if account is None:
        return 404, "Unknown webhook"
    app_secret = decrypt_secret(account.app_secret)
    if app_secret and not verify_signature(app_secret, body, signature):
        return 401, "Invalid signature"
    try:
        payload = json.loads(body or b"{}")
    except ValueError:
        return 400, "Invalid JSON"

    received = now()
    events = [WhatsAppWebhookEvent(account_id=account.id, kind=kind, payload=payload, created_at=received)
              for kind in _kinds(payload)]
    db.add_all(events)
    account.last_event_at = received
    db.commit()

    try:
        done = [(target, process_payload(db, target, part)) for target, part in _route(db, account, payload)]
        for event in events:
            event.processed = True
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("WhatsApp webhook processing failed for account %s", account.id)
        return 200, "ok"
    for target, counts in done:
        try:
            auto_replies.handle(db, target, counts["new_message_ids"])  # welcome, keywords, away, opt-out…
        except Exception:
            db.rollback()
            logger.exception("Automatic replies failed for account %s", target.id)
    return 200, "ok"


# The platform's own Meta app: one webhook for every number connected through Meta's signup window -----


def verify_platform(mode: str | None, token: str | None, challenge: str | None) -> str | None:
    expected = settings.META_WEBHOOK_VERIFY_TOKEN
    if not expected or mode != "subscribe" or not challenge:
        return None
    return challenge if hmac.compare_digest((token or "").encode(), expected.encode()) else None


def _route_platform(db: Session, payload: dict) -> list[tuple[WhatsAppAccount, dict]]:
    """Splits a payload between customers: by phone number, or by WhatsApp account for account-wide news.

    Only numbers connected through the signup window count. Anyone can type any phone number ID into the
    manual form, so a manual connection must never receive events from here.
    """
    parts: dict[int, tuple[WhatsAppAccount, list]] = {}
    query = db.query(WhatsAppAccount).filter(WhatsAppAccount.connection_type != "manual")
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            phone_id = (value.get("metadata") or {}).get("phone_number_id")
            if phone_id:
                targets = query.filter(WhatsAppAccount.phone_number_id == str(phone_id)).all()
            else:  # account_update names the account in waba_info, template news in entry.id
                waba_id = (value.get("waba_info") or {}).get("waba_id") or entry.get("id")
                targets = query.filter(WhatsAppAccount.waba_id == str(waba_id)).all()
            for target in targets:
                parts.setdefault(target.id, (target, []))[1].append({**entry, "changes": [change]})
    return [(target, {**payload, "entry": entries}) for target, entries in parts.values()]


def receive_platform(db: Session, body: bytes, signature: str | None) -> tuple[int, str, list[int]]:
    """Stores each customer's part. Returns the event ids to process once Meta has its answer."""
    if not settings.META_APP_SECRET:
        return 404, "Unknown webhook", []
    if not verify_signature(settings.META_APP_SECRET, body, signature):
        return 401, "Invalid signature", []
    try:
        payload = json.loads(body or b"{}")
    except ValueError:
        return 400, "Invalid JSON", []
    received = now()
    events = []
    for account, part in _route_platform(db, payload):
        account.last_event_at = received
        events.append(WhatsAppWebhookEvent(account_id=account.id, kind=_kinds(part)[0][:40], payload=part,
                                           created_at=received))
    db.add_all(events)
    db.commit()
    return 200, "ok", [event.id for event in events]


def process_events(event_ids: list[int]) -> None:
    """Runs after the response: one history chunk can hold thousands of messages."""
    with SessionLocal() as db:
        for event_id in event_ids:
            try:
                event = db.get(WhatsAppWebhookEvent, event_id)
                account = db.get(WhatsAppAccount, event.account_id) if event else None
                if account is None:
                    continue
                counts = process_payload(db, account, event.payload)
                event.processed = True
                db.commit()
            except Exception:  # stays unprocessed, for replay
                db.rollback()
                logger.exception("Processing WhatsApp webhook event %s failed", event_id)
                continue
            try:
                auto_replies.handle(db, account, counts["new_message_ids"])
            except Exception:
                db.rollback()
                logger.exception("Automatic replies failed for webhook event %s", event_id)


def replay_unprocessed(db: Session) -> int:
    """Re-runs processing for stored events that were never turned into messages. Returns how many."""
    events = (db.query(WhatsAppWebhookEvent).filter(WhatsAppWebhookEvent.processed.is_(False))
              .order_by(WhatsAppWebhookEvent.id).all())
    done = 0
    for event in events:
        account = db.get(WhatsAppAccount, event.account_id)
        if account is None:
            continue
        # events from the shared webhook were split per number when they arrived
        parts = [(account, event.payload or {})] if account.on_platform else _route(db, account, event.payload or {})
        for target, part in parts:
            process_payload(db, target, part)
        event.processed = True
        db.commit()
        done += 1
    return done
