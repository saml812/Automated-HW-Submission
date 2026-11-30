from pathlib import Path

import pytest

from app import mail

DUMMY = Path(__file__).parent.parent / "samples" / "test_homework.pdf"
REC = {"id": "2026-12-02", "subject": "s", "body": "b"}
CFG = {"instructor_email": "prof@example.edu"}


# A tiny stand-in for Outlook: just the parts mail.py touches.
class Email:
    def __init__(self, outlook):
        self.outlook = outlook
        self.attachments = []
        self.Attachments = type("A", (), {"Add": lambda _, path: self.attachments.append(path)})()

    def Send(self):
        self.outlook.handed_off.append(self)


class Items(list):
    def Restrict(self, query):
        # Only the [Subject] = '...' form mail.py uses.
        subject = query.split("= '", 1)[1][:-1].replace("''", "'")
        return Items(e for e in self if e.Subject == subject)

    @property
    def Count(self):
        return len(self)


class FakeOutlook:
    def __init__(self):
        self.handed_off = []
        self.sent = Items()

    def CreateItem(self, kind):
        return Email(self)

    def GetNamespace(self, name):
        folder = type("F", (), {"Items": self.sent})()
        return type("NS", (), {"GetDefaultFolder": lambda _, number: folder})()


@pytest.fixture
def outlook(monkeypatch):
    fake = FakeOutlook()
    monkeypatch.setattr(mail, "_outlook", lambda: fake)
    monkeypatch.setattr(mail.time, "time", lambda: 1764000000)
    return fake


def test_send_hands_email_to_outlook(outlook):
    assert mail.send(REC, DUMMY, CFG) == "2026-12-02_1764000000"
    (email,) = outlook.handed_off
    assert (email.To, email.Subject, email.Body) == ("prof@example.edu", "s", "b")
    assert email.attachments == [str(DUMMY.resolve())]


def test_send_needs_instructor_email(outlook):
    with pytest.raises(mail.MailError, match="INSTRUCTOR_EMAIL"):
        mail.send(REC, DUMMY, {"instructor_email": ""})


def test_is_sent_once_in_sent_items(outlook):
    mail.send(REC, DUMMY, CFG)
    assert not mail.is_sent("s")
    outlook.sent.append(outlook.handed_off[0])  # Exchange sent it
    assert mail.is_sent("s")


def test_is_sent_handles_apostrophe_in_subject(outlook):
    mail.send({**REC, "subject": "Sam's HW"}, DUMMY, CFG)
    outlook.sent.append(outlook.handed_off[0])
    assert mail.is_sent("Sam's HW")
