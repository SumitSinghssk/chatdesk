from sqlalchemy.orm import Session

NAME = "whatsapp"
DESCRIPTION = ("Tells managers before a WhatsApp connection expires, and retries copying contacts and chats from the "
               "WhatsApp Business app.")
CADENCE = "hourly"
SCHEDULE = "20 * * * *"


def run(db: Session, force: bool = False) -> str:
    from app.modules.customer.whatsapp import signup

    synced, warned, expired = signup.housekeeping(db)
    if not (synced or warned or expired):
        return "all connections fine"
    return f"{synced} sync(s) retried, {warned} warning(s) sent, {expired} connection(s) expired"
