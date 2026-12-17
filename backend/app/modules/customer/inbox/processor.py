"""Turns raw WhatsApp webhook payloads into contacts, conversations and messages.

Called by the webhook receiver right after the raw event is stored. Safe to run twice on the same
payload: messages are de-duplicated by Meta's message id (wamid) and statuses only move forward.
"""

import logging
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.modules.customer.integrations import hooks
from app.modules.customer.inbox.models import WaContact, WaConversation, WaMessage
from app.modules.customer.team.assign import auto_assign
from app.modules.customer.templates.service import apply_webhook as apply_template_update
from app.modules.customer.whatsapp.models import WhatsAppAccount
from app.shared.utils.datetime import now

TEMPLATE_FIELDS = ("message_template_status_update", "message_template_quality_update", "template_category_update")
STATUS_RANK = {"pending": 0, "sent": 1, "delivered": 2, "read": 3}
MEDIA_TYPES = ("image", "video", "audio", "document", "sticker")
# Plain words only; the inbox draws an icon from `last_message_type`
PREVIEW_LABELS = {
    "image": "Photo",
    "video": "Video",
    "audio": "Audio",
    "document": "Document",
    "sticker": "Sticker",
    "location": "Location",
    "contacts": "Contact",
    "template": "Template",
    "order": "Order",
}

logger = logging.getLogger(__name__)


def _ts(value) -> datetime:
    try:
        return datetime.fromtimestamp(int(value), timezone.utc).replace(tzinfo=None)
    except (TypeError, ValueError):
        return now()


def preview_of(message: WaMessage) -> str:
    if message.type == "reaction":
        return f"Reacted {message.text or ''}".strip()
    label = PREVIEW_LABELS.get(message.type)
    if message.text:
        return message.text[:255]  # a caption reads better than "Photo: caption"; the icon says it's a photo
    if message.type == "document" and message.media_filename:
        return message.media_filename[:255]
    return label or "Message"


def get_or_create_contact(db: Session, customer_id: int, wa_id: str, profile_name: str | None = None
                          ) -> WaContact:
    contact = db.query(WaContact).filter(WaContact.customer_id == customer_id, WaContact.wa_id == wa_id).first()
    if contact is None:
        contact = WaContact(customer_id=customer_id, wa_id=wa_id, profile_name=profile_name, tags=[])
        db.add(contact)
        db.flush()
        hooks.contact_created(db, contact)
    elif profile_name and contact.profile_name != profile_name:
        contact.profile_name = profile_name
    return contact


def get_or_create_conversation(db: Session, contact: WaContact) -> WaConversation:
    conversation = db.query(WaConversation).filter(WaConversation.contact_id == contact.id).first()
    if conversation is None:
        conversation = WaConversation(customer_id=contact.customer_id, contact_id=contact.id, status="open",
                                      unread_count=0)
        db.add(conversation)
        db.flush()
    return conversation


def touch(conversation: WaConversation, message: WaMessage) -> None:
    """Moves the conversation's "last message" to `message` if it is newer.

    Reactions are skipped: the list keeps showing the last real message, as WATI does.
    """
    if message.type == "reaction":
        return
    if conversation.last_message_at and message.created_at < conversation.last_message_at:
        return
    conversation.last_message_at = message.created_at
    conversation.last_message_preview = preview_of(message)
    conversation.last_message_direction = message.direction
    conversation.last_message_type = message.type
    conversation.contact.last_message_at = message.created_at


def _content(raw: dict) -> dict:
    """Message fields for each WhatsApp message type."""
    kind = raw.get("type") or "unknown"
    fields: dict = {"type": kind, "text": None}
    if kind == "text":
        fields["text"] = (raw.get("text") or {}).get("body")
    elif kind in MEDIA_TYPES:
        media = raw.get(kind) or {}
        fields.update(text=media.get("caption"), media_id=media.get("id"), media_mime=media.get("mime_type"),
                      media_filename=media.get("filename"))
    elif kind == "location":
        loc = raw.get("location") or {}
        fields["text"] = loc.get("name") or loc.get("address")
    elif kind == "contacts":
        people = raw.get("contacts") or []
        names = [((p.get("name") or {}).get("formatted_name") or "") for p in people]
        fields["text"] = ", ".join(n for n in names if n) or None
    elif kind == "interactive":
        inter = raw.get("interactive") or {}
        reply = inter.get("button_reply") or inter.get("list_reply") or inter.get("nfm_reply") or {}
        fields["text"] = reply.get("title") or reply.get("body")
        if inter.get("type") == "call_permission_reply":
            from app.modules.customer.wa_calls.service import permission_reply_text

            fields["text"] = permission_reply_text(raw)
    elif kind == "button":
        fields["text"] = (raw.get("button") or {}).get("text")
    elif kind == "order":  # a cart sent from the WhatsApp catalog
        order = raw.get("order") or {}
        count = sum(int(i.get("quantity") or 0) for i in order.get("product_items") or [])
        fields["text"] = order.get("text") or f"🛒 Cart: {count} item{'' if count == 1 else 's'}"
    elif kind == "reaction":
        fields["text"] = (raw.get("reaction") or {}).get("emoji")
    elif kind == "unsupported" or raw.get("errors"):
        fields.update(type="unsupported", text="This message type isn't supported by WhatsApp's API yet.")
    return fields


def _inbound(db: Session, account: WhatsAppAccount, raw: dict, names: dict[str, str]) -> WaMessage | None:
    wamid = raw.get("id")
    if not wamid or db.query(WaMessage.id).filter(WaMessage.wamid == wamid).first():
        return None
    wa_id = raw.get("from") or ""
    contact = get_or_create_contact(db, account.customer_id, wa_id, names.get(wa_id))
    conversation = get_or_create_conversation(db, contact)
    created = _ts(raw.get("timestamp"))
    message = WaMessage(
        customer_id=account.customer_id, conversation_id=conversation.id, wamid=wamid, direction="in",
        status="received", context_wamid=(raw.get("context") or {}).get("id"), payload=raw,
        created_at=created, **_content(raw),
    )
    db.add(message)
    from app.modules.customer.wa_calls.service import is_permission_reply, on_permission_reply

    if is_permission_reply(raw):
        on_permission_reply(db, conversation, contact, raw)
    if not conversation.last_inbound_at or created > conversation.last_inbound_at:
        conversation.last_inbound_at = created
    if message.type != "reaction":
        conversation.unread_count = (conversation.unread_count or 0) + 1
        if conversation.waiting_since is None or created < conversation.waiting_since:
            conversation.waiting_since = created  # the response-time clock starts
    if message.type != "reaction":
        from app.modules.customer.inbox.snooze import on_customer_message

        on_customer_message(conversation)  # wakes a snoozed chat, unless "keep snoozed"
    if conversation.status == "resolved":
        conversation.status = "open"  # a new message reopens a solved chat
        conversation.resolved_at = None
    touch(conversation, message)
    if message.type != "reaction":
        db.flush()
        auto_assign(db, account.customer_id, conversation)  # round-robin, when the workspace turned it on
    db.flush()
    hooks.message_event(db, "message.received", message, contact)
    if message.type != "reaction":
        try:
            from app.modules.customer.account import notify

            notify.new_message(db, conversation, message)
        except Exception:  # a notification problem must never lose the message
            logger.warning("New-message notification failed for chat %s", conversation.id, exc_info=True)
    return message


def _status(db: Session, account: WhatsAppAccount, raw: dict) -> bool:
    if raw.get("type") == "payment":  # WhatsApp Pay: a Review and pay order was paid (or failed)
        from app.modules.customer.commerce import payments

        return payments.whatsapp_status(db, account.customer_id, raw)
    message = db.query(WaMessage).filter(WaMessage.wamid == raw.get("id"),
                                         WaMessage.customer_id == account.customer_id).first()
    if message is None:
        return False
    state = raw.get("status")
    at = _ts(raw.get("timestamp"))
    if raw.get("pricing"):
        from app.modules.customer.spend.service import record

        record(message, raw)
    if state == "failed":
        error = (raw.get("errors") or [{}])[0]
        if message.status != "failed":
            hooks.message_event(db, "message.failed", message)
        message.status = "failed"
        message.error_code = error.get("code")
        message.error_message = ((error.get("error_data") or {}).get("details") or error.get("message")
                                 or error.get("title") or "WhatsApp couldn't deliver this message")
        return True
    if state not in STATUS_RANK or message.status == "failed":
        return False
    if STATUS_RANK[state] > STATUS_RANK.get(message.status, -1):
        message.status = state
        hooks.message_event(db, f"message.{state}", message)
    if state == "sent":
        message.sent_at = message.sent_at or at
    elif state == "delivered":
        message.delivered_at = message.delivered_at or at
    elif state == "read":
        message.delivered_at = message.delivered_at or at
        message.read_at = message.read_at or at
    return True


def process_payload(db: Session, account: WhatsAppAccount, payload: dict) -> dict:
    """Applies one webhook payload. Returns counts of what changed (handy for logs and tests)."""
    counts = {"messages": 0, "statuses": 0, "templates": 0, "new_message_ids": []}
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            if change.get("field") in TEMPLATE_FIELDS:
                counts["templates"] += apply_template_update(db, account.customer_id, change["field"], value)
                continue
            if change.get("field") == "calls":  # WhatsApp voice calls (their statuses are call statuses too)
                from app.modules.customer.wa_calls.service import handle_webhook

                counts["calls"] = counts.get("calls", 0) + handle_webhook(db, account, value)
                continue
            if change.get("field") in ("smb_message_echoes", "smb_app_state_sync", "history", "account_update"):
                from app.modules.customer.whatsapp.coexistence import HANDLERS

                field = change["field"]
                counts[field] = counts.get(field, 0) + HANDLERS[field](db, account, value)
                continue
            names = {c.get("wa_id"): (c.get("profile") or {}).get("name") for c in value.get("contacts") or []}
            for raw in value.get("messages") or []:
                message = _inbound(db, account, raw, names)
                if message is not None:
                    counts["messages"] += 1
                    counts["new_message_ids"].append(message.id)
            for raw in value.get("statuses") or []:
                counts["statuses"] += _status(db, account, raw)
    return counts
