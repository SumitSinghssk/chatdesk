"""The platform's own Meta app: swaps Meta's signup code for a customer's token and reads what it covers."""

import logging
from urllib.parse import urlencode

from app.core.config import settings
from app.services.whatsapp.client import WhatsAppClient, WhatsAppError

logger = logging.getLogger(__name__)

MANAGE = "whatsapp_business_management"
MESSAGING = "whatsapp_business_messaging"


def exchange_code(code: str, redirect_uri: str) -> str:
    """The one-time code from Meta's window (valid for 5 minutes) becomes the customer's business token.

    `redirect_uri` must be exactly the address the window was opened with (frontend/src/lib/metaSignup.ts).
    """
    query = urlencode({"client_id": settings.META_APP_ID, "client_secret": settings.META_APP_SECRET,
                       "redirect_uri": redirect_uri, "code": code})
    return WhatsAppClient("", "")._request("GET", f"oauth/access_token?{query}", auth=False)["access_token"]


def _shared_accounts(token: str) -> list[str]:
    """Asks Meta which WhatsApp accounts the token opens. Not every token may ask each of these, so any may fail."""
    client = WhatsAppClient("", token)

    def ids(path: str) -> list[str]:
        try:
            return [str(row["id"]) for row in client._request("GET", path).get("data") or [] if row.get("id")]
        except WhatsAppError as exc:
            logger.warning("WhatsApp signup: %s not available: %s", path.split("/", 1)[-1], exc)
            return []

    found = ids("me/assigned_whatsapp_business_accounts?fields=id")
    try:
        business = client._request("GET", "me?fields=client_business_id").get("client_business_id")
    except WhatsAppError as exc:
        logger.warning("WhatsApp signup: client_business_id not available: %s", exc)
        business = None
    if business:
        found += ids(f"{business}/owned_whatsapp_business_accounts?fields=id")
        found += ids(f"{business}/client_whatsapp_business_accounts?fields=id")
    return found


def inspect_token(token: str) -> dict:
    """{"expires_at": unix seconds or 0 for never, "waba_ids": [...]} for a customer's token."""
    app_token = f"{settings.META_APP_ID}|{settings.META_APP_SECRET}"
    query = urlencode({"input_token": token})
    data = WhatsAppClient("", app_token)._request("GET", f"debug_token?{query}").get("data") or {}
    granted = {g.get("scope"): [str(i) for i in g.get("target_ids") or []] for g in data.get("granular_scopes") or []}
    waba_ids = granted.get(MANAGE) or granted.get(MESSAGING) or []
    if not waba_ids:  # Meta leaves the targets out when a permission covers everything
        waba_ids = _shared_accounts(token)
    waba_ids = list(dict.fromkeys(waba_ids))
    logger.warning("WhatsApp signup token: type %s, permissions %s, targets %s, accounts %s", data.get("type"),
                   data.get("scopes"), {k: len(v) for k, v in granted.items()}, waba_ids)
    return {"expires_at": int(data.get("expires_at") or 0), "waba_ids": waba_ids}
