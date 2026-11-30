import time
from datetime import datetime
from pathlib import Path

import pythoncom
import win32com.client

from app.error import MailError

OUTBOX = 4      # olFolderOutbox
MAIL_ITEM = 0   # olMailItem
TEXT = 1        # olText, for the HWJob tag
TAG = "HWJob"


def _outlook():
    """Connect to classic Outlook."""
    pythoncom.CoInitialize()
    try:
        return win32com.client.Dispatch("Outlook.Application")
    except Exception as exc:
        raise MailError("classic Outlook isn't available on this computer") from exc


def schedule(rec: dict, pdf: Path, cfg: dict, send_at: datetime) -> str:
    """Create the email in Outlook, held until send_at, and send it. Returns its job tag."""
    if not cfg.get("instructor_email"):
        raise MailError("INSTRUCTOR_EMAIL is not set in .env")

    outlook = _outlook()
    job = f"{rec['id']}_{int(time.time())}"

    email = outlook.CreateItem(MAIL_ITEM)
    email.To = cfg["instructor_email"]
    email.Subject = rec["subject"]
    email.Body = rec["body"]
    email.Attachments.Add(str(pdf.resolve()))
    # Outlook reads this as this computer's local time, without a time zone.
    email.DeferredDeliveryTime = send_at.astimezone().replace(tzinfo=None)
    email.UserProperties.Add(TAG, TEXT).Value = job
    try:
        email.Send()
    except Exception as exc:
        raise MailError(f"Outlook couldn't send it: {exc}") from exc
    return job


def cancel(job: str) -> None:
    """Delete the held email from the Outbox so it never sends."""
    email = _find_in_outbox(_outlook(), job)
    if email is None:
        raise MailError("it's no longer in the Outlook Outbox (already sent, or deleted there)")
    email.Delete()


def is_sent(job: str) -> bool:
    """True once the email has left the Outbox. Only ask after its send time."""
    try:
        outlook = _outlook()
    except MailError:
        return False  # can't tell without Outlook; leave the status as it is
    return _find_in_outbox(outlook, job) is None


def _find_in_outbox(outlook, job: str):
    """The Outbox email whose HWJob tag is `job`, or None."""
    outbox = outlook.GetNamespace("MAPI").GetDefaultFolder(OUTBOX)
    for item in outbox.Items:
        tag = item.UserProperties.Find(TAG)
        if tag is not None and tag.Value == job:
            return item
    return None
