from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app import mail

DUMMY = Path(__file__).parent.parent / "samples" / "test_homework.pdf"
MIDNIGHT = datetime(2026, 12, 2, 0, 0, tzinfo=ZoneInfo("America/New_York"))
REC = {"id": "2026-12-02", "subject": "s", "body": "b"}
CFG = {"instructor_email": "prof@example.edu"}


# A tiny stand-in for Outlook: just the parts mail.py touches.
class Prop:
    def __init__(self, name):
        self.name, self.Value = name, None


class Props:
    def __init__(self):
        self.items = {}

    def Add(self, name, kind):
        self.items[name] = Prop(name)
        return self.items[name]

    def Find(self, name):
        return self.items.get(name)


class Email:
    def __init__(self, outlook):
        self.outlook = outlook
        self.attachments = []
        self.Attachments = type("A", (), {"Add": lambda _, path: self.attachments.append(path)})()
        self.UserProperties = Props()

    def Send(self):
        self.outlook.outbox.append(self)

    def Delete(self):
        self.outlook.outbox.remove(self)


class FakeOutlook:
    def __init__(self):
        self.outbox = []

    def CreateItem(self, kind):
        return Email(self)

    def GetNamespace(self, name):
        folder = type("F", (), {"Items": self.outbox})()
        return type("NS", (), {"GetDefaultFolder": lambda _, number: folder})()


@pytest.fixture
def outlook(monkeypatch):
    fake = FakeOutlook()
    monkeypatch.setattr(mail, "_outlook", lambda: fake)
    monkeypatch.setattr(mail.time, "time", lambda: 1764000000)
    return fake


def test_schedule_creates_held_email_with_attachment(outlook):
    job = mail.schedule(REC, DUMMY, CFG, MIDNIGHT)

    assert job == "2026-12-02_1764000000"
    (email,) = outlook.outbox
    assert (email.To, email.Subject, email.Body) == ("prof@example.edu", "s", "b")
    assert email.attachments == [str(DUMMY.resolve())]
    assert email.DeferredDeliveryTime == MIDNIGHT.astimezone().replace(tzinfo=None)  # local, no zone
    assert email.UserProperties.Find("HWJob").Value == job


def test_schedule_needs_instructor_email(outlook):
    with pytest.raises(mail.MailError, match="INSTRUCTOR_EMAIL"):
        mail.schedule(REC, DUMMY, {"instructor_email": ""}, MIDNIGHT)


def test_cancel_deletes_it_from_the_outbox(outlook):
    job = mail.schedule(REC, DUMMY, CFG, MIDNIGHT)
    mail.cancel(job)
    assert outlook.outbox == []


def test_cancel_refuses_when_it_left_the_outbox(outlook):
    with pytest.raises(mail.MailError, match="no longer in the Outlook Outbox"):
        mail.cancel("2026-12-02_0")


def test_is_sent_once_it_leaves_the_outbox(outlook):
    job = mail.schedule(REC, DUMMY, CFG, MIDNIGHT)
    assert not mail.is_sent(job)
    outlook.outbox.clear()  # Exchange sent it
    assert mail.is_sent(job)
