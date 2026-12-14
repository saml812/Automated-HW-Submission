from pathlib import Path

import pytest

from app import mail

DUMMY = Path(__file__).parent.parent / "samples" / "test_homework.pdf"
REC = {"id": "2026-12-02", "subject": "s", "body": "b"}
CFG = {"recipient_email": "prof@example.edu"}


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
        self.outbox, self.sent = Items(), Items()

    def CreateItem(self, kind):
        return Email(self)

    def GetNamespace(self, name):
        folders = {mail.OUTBOX: self.outbox, mail.SENT: self.sent}
        return type("NS", (), {"GetDefaultFolder":
                               lambda _, number: type("F", (), {"Items": folders[number]})()})()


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


def test_send_needs_recipient_email(outlook):
    with pytest.raises(mail.MailError, match="RECIPIENT_EMAIL"):
        mail.send(REC, DUMMY, {"recipient_email": ""})


def test_where_follows_the_email_through_outlook(outlook):
    mail.send(REC, DUMMY, CFG)
    assert mail.where("s") == "missing"
    outlook.outbox.append(outlook.handed_off[0])
    assert mail.where("s") == "outbox"
    outlook.outbox.clear()
    outlook.sent.append(outlook.handed_off[0])
    assert mail.where("s") == "sent"


def test_where_handles_apostrophe_in_subject(outlook):
    mail.send({**REC, "subject": "Sam's HW"}, DUMMY, CFG)
    outlook.sent.append(outlook.handed_off[0])
    assert mail.where("Sam's HW") == "sent"


def test_send_wraps_errors_before_send(outlook, monkeypatch):
    class Broken(Email):
        @property
        def Attachments(self):
            raise RuntimeError("attachment failed")
        @Attachments.setter
        def Attachments(self, value):
            pass
    monkeypatch.setattr(outlook, "CreateItem", lambda kind: Broken(outlook))
    with pytest.raises(mail.MailError, match="attachment failed"):
        mail.send(REC, DUMMY, CFG)


def test_where_is_none_when_outlook_errors(monkeypatch):
    def broken():
        raise RuntimeError("Outlook busy")
    monkeypatch.setattr(mail, "_outlook", broken)
    assert mail.where("s") is None
