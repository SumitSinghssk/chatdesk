"""Webhooks for a number used in ChatDesk and in the WhatsApp Business phone app at the same time.

- smb_message_echoes: a message someone sent from the phone app; shown in the chat like a colleague's reply
- smb_app_state_sync: the phone app's contacts
- history: up to 6 months of older chats, in chunks. Old news: no notifications, automations or integrations
- account_update: the business (or Meta) ended the connection
"""

from sqlalchemy.orm import Session

from app.modules.customer.inbox import processor
from app.modules.customer.inbox.models import WaContact, WaConversation, WaMessage
from app.modules.customer.team.assign import record_response
from app.modules.customer.whatsapp.models import WhatsAppAccount
from app.shared.utils.datetime import now

APP_SENDER = "WhatsApp Business app"
CHANGES = ("edit", "revoke")  # changes to an earlier message, not messages
HISTORY_OFF = 2593109  # the business chose not to share its chats
HISTORY_STATUS = {"read": "read", "played": "read", "delivered": "delivered", "sent": "sent", "pending": "sent",
                  "error": "failed"}
ENDED = {
    "PARTNER_REMOVED": "This number was disconnected from ChatDesk in Meta or in the WhatsApp Business app. "
                       "Reconnect it to keep using it here.",
    "ACCOUNT_OFFBOARDED": "This number was disconnected from ChatDesk. Reconnect it to keep using it here.",
    "ACCOUNT_DELETED": "This WhatsApp Business Account was deleted in Meta.",
}


def _digits(value) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def _contact(db: Session, account: WhatsAppAccount, wa_id: str) -> WaContact | None:
    return (db.query(WaContact).filter(WaContact.customer_id == account.customer_id, WaContact.wa_id == wa_id)
            .first())


def echoes(db: Session, account: WhatsAppAccount, value: dict) -> int:
    from app.modules.customer.chatbots.engine import stop_for

    added = 0
    for raw in value.get("message_echoes") or []:
        wamid, wa_id = raw.get("id"), _digits(raw.get("to"))
        if not wamid or not wa_id or raw.get("type") in CHANGES:
            continue
        if db.query(WaMessage.id).filter(WaMessage.wamid == wamid).first():
            continue
        contact = processor.get_or_create_contact(db, account.customer_id, wa_id)
        conversation = processor.get_or_create_conversation(db, contact)
        created = processor._ts(raw.get("timestamp"))
        message = WaMessage(customer_id=account.customer_id, conversation_id=conversation.id, wamid=wamid,
                            direction="out", status="sent", sent_by=APP_SENDER, sent_at=created, created_at=created,
                            context_wamid=(raw.get("context") or {}).get("id"), payload=raw,
                            **processor._content(raw))
        db.add(message)
        db.flush()
        processor.touch(conversation, message)
        if message.type != "reaction":  # a person answered on the phone
            conversation.unread_count = 0
            record_response(db, conversation, None)
            stop_for(db, conversation, "agent", "Chatbot stopped: someone replied from the WhatsApp Business app")
        added += 1
    return added


def contacts(db: Session, account: WhatsAppAccount, value: dict) -> int:
    """Adds people and fills in missing names. Removing someone on the phone doesn't delete them here."""
    changed = 0
    for item in value.get("state_sync") or []:
        person = item.get("contact") or {}
        wa_id = _digits(person.get("phone_number"))
        if item.get("type") != "contact" or item.get("action") == "remove" or not wa_id:
            continue
        name = (person.get("full_name") or person.get("first_name") or "").strip()[:150] or None
        contact = _contact(db, account, wa_id)
        if contact is None:
            db.add(WaContact(customer_id=account.customer_id, wa_id=wa_id, name=name, tags=[], source="import"))
            db.flush()
            changed += 1
        elif name and not contact.name:
            contact.name = name
            changed += 1
    return changed


def _set(account: WhatsAppAccount, **state) -> None:
    account.onboarding = {**(account.onboarding or {}), **state}


def _thread(db: Session, account: WhatsAppAccount, thread: dict) -> int:
    wa_id = _digits((thread.get("context") or {}).get("wa_id") or thread.get("id"))
    items = {m["id"]: m for m in thread.get("messages") or [] if m.get("id") and m.get("type") not in CHANGES}
    if not wa_id or not items:
        return 0
    known = {wamid for (wamid,) in db.query(WaMessage.wamid).filter(WaMessage.wamid.in_(list(items)))}
    fresh = sorted((m for wamid, m in items.items() if wamid not in known),
                   key=lambda m: processor._ts(m.get("timestamp")))
    if not fresh:
        return 0
    contact = _contact(db, account, wa_id)
    if contact is None:
        contact = WaContact(customer_id=account.customer_id, wa_id=wa_id, tags=[], source="import")
        db.add(contact)
        db.flush()
    conversation = db.query(WaConversation).filter(WaConversation.contact_id == contact.id).first()
    if conversation is None:  # old chats don't belong in the queue; a new message reopens them
        conversation = WaConversation(customer_id=account.customer_id, contact_id=contact.id, status="resolved",
                                      resolved_at=now(), unread_count=0)
        db.add(conversation)
        db.flush()
    for raw in fresh:
        created = processor._ts(raw.get("timestamp"))
        inbound = _digits(raw.get("from")) == wa_id
        fields = processor._content(raw)
        if raw.get("type") == "media_placeholder":
            fields = {"type": "unsupported", "text": "Photo, video or file from the phone app"}
        state = str((raw.get("history_context") or {}).get("status") or "").lower()
        message = WaMessage(customer_id=account.customer_id, conversation_id=conversation.id, wamid=raw["id"],
                            direction="in" if inbound else "out",
                            status="received" if inbound else HISTORY_STATUS.get(state, "sent"),
                            sent_by=None if inbound else APP_SENDER, sent_at=None if inbound else created,
                            context_wamid=(raw.get("context") or {}).get("id"), payload=raw, created_at=created,
                            **fields)
        db.add(message)
        processor.touch(conversation, message)
    db.flush()
    return len(fresh)


def history(db: Session, account: WhatsAppAccount, value: dict) -> int:
    added = 0
    for chunk in value.get("history") or []:
        if chunk.get("errors"):
            declined = any(e.get("code") == HISTORY_OFF for e in chunk["errors"])
            _set(account, history="declined" if declined else "failed")
            continue
        for thread in chunk.get("threads") or []:
            added += _thread(db, account, thread)
        progress = (chunk.get("metadata") or {}).get("progress")
        if isinstance(progress, int):  # chunks can arrive out of order
            progress = max(progress, (account.onboarding or {}).get("progress") or 0)
            _set(account, progress=progress, history="done" if progress >= 100 else "requested")
    for raw in value.get("messages") or []:  # the file behind a placeholder sent earlier
        message = (db.query(WaMessage).filter(WaMessage.wamid == raw.get("id"),
                                              WaMessage.customer_id == account.customer_id).first())
        if message is not None and (message.payload or {}).get("type") == "media_placeholder":
            for key, field in processor._content(raw).items():
                setattr(message, key, field)
            message.payload = raw
    return added


def account_update(db: Session, account: WhatsAppAccount, value: dict) -> int:
    problem = ENDED.get(value.get("event"))
    if problem is None or not account.on_platform:
        return 0
    from app.modules.customer.account import notify

    account.status, account.last_error = "error", problem
    account.onboarding = {}  # connecting again starts afresh, so contacts and chats can be copied again
    notify.whatsapp_problem(db, account.customer_id, problem)
    return 1


HANDLERS = {"smb_message_echoes": echoes, "smb_app_state_sync": contacts, "history": history,
            "account_update": account_update}
