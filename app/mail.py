"""Logic to handle sending emails in outlook"""

import time
from pathlib import Path

import pythoncom
import win32com.client

from app.error import MailError

SENT = 5        # olFolderSentMail
MAIL_ITEM = 0   # olMailItem


def _outlook():
    """Connect to classic Outlook."""
    pythoncom.CoInitialize()
    try:
        return win32com.client.Dispatch("Outlook.Application")
    except Exception as exc:
        raise MailError("classic Outlook isn't available") from exc


def send(rec: dict, pdf: Path, cfg: dict) -> str:
    """Send the email now. Returns its job tag."""
    if not cfg.get("instructor_email"):
        raise MailError("INSTRUCTOR_EMAIL is not set")

    outlook = _outlook()
    job = f"{rec['id']}_{int(time.time())}"

    email = outlook.CreateItem(MAIL_ITEM)
    if cfg.get("sender_email"):
        _set_sender(email, _account(outlook, cfg["sender_email"]))
    email.To = cfg["instructor_email"]
    email.Subject = rec["subject"]
    email.Body = rec["body"]
    email.Attachments.Add(str(pdf.resolve()))
    try:
        email.Send()
    except Exception as exc:
        raise MailError(f"Outlook couldn't send it: {exc}") from exc
    return job


def is_sent(subject: str) -> bool:
    try:
        outlook = _outlook()
    except MailError:
        return False  # can't tell without Outlook; leave the status as it is
    sent = outlook.GetNamespace("MAPI").GetDefaultFolder(SENT).Items
    return sent.Restrict("[Subject] = '" + subject.replace("'", "''") + "'").Count > 0


def _account(outlook, address: str):
    for account in outlook.Session.Accounts:
        if account.SmtpAddress.lower() == address.lower():
            return account
    raise MailError(f"no Outlook account for {address} (SENDER_EMAIL in .env)")


def _set_sender(email, account) -> None:
    try:
        email._oleobj_.Invoke(64209, 0, 8, 0, account._oleobj_)
    except AttributeError:
        email.SendUsingAccount = account  # test fakes have no _oleobj_
