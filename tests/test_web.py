from datetime import datetime
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app import mail, pdfs, store, web

NY = ZoneInfo("America/New_York")
DUE = "2026-12-02"          # class at 11:00; window is 12:00 AM–11:00 AM that day
MIDNIGHT = datetime(2026, 12, 2, 0, 0, tzinfo=NY)
DUMMY = Path(__file__).parent.parent / "samples" / "test_homework.pdf"

@pytest.fixture(autouse=True)
def setup(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "DATA_DIR", tmp_path)  # never touch the real data/
    monkeypatch.setitem(web.CONFIG, "student_name", "Sam Lin")
    monkeypatch.setitem(web.CONFIG, "instructor_email", "prof@example.edu")
    monkeypatch.setitem(web.CONFIG, "timezone", "America/New_York")
    monkeypatch.setitem(web.CONFIG, "class_start", "11:00")
    monkeypatch.setitem(web.CONFIG, "window_opens", "00:00")
    monkeypatch.setitem(web.CONFIG, "max_mb", 3.0)
    store.save_record({"id": DUE, "due_at": f"{DUE}T11:00", "status": "pending",
                "topics": [{"topic": "Reversing the Order of Integration", "problems": "1, 3, 5"}]})
    set_time(monkeypatch, 2026, 11, 30, 12, 0)  # two days early, unless a test changes it

def set_time(monkeypatch, *when):
    monkeypatch.setattr(web, "now", lambda: datetime(*when, tzinfo=NY))

@pytest.fixture
def flow(monkeypatch):
    """Fake Outlook sending: records scheduled and canceled jobs instead of using Outlook."""
    fake = SimpleNamespace(sent=[], canceled=[])

    def schedule(rec, pdf, cfg, send_at):
        fake.sent.append(SimpleNamespace(rec=rec, pdf=pdf, send_at=send_at))
        return "job-1"

    monkeypatch.setattr(mail, "schedule", schedule)
    monkeypatch.setattr(mail, "cancel", lambda job: fake.canceled.append(job))
    return fake


def page() -> str:
    return web.app.test_client().get("/").get_data(as_text=True)


def record(hw_id: str = DUE) -> dict:
    """The stored assignment. It must exist; the assert also tells the type checker it's not None."""
    rec = store.load(hw_id)
    assert rec is not None, f"no record for {hw_id}"
    return rec


# Import the schedule 
def test_import_groups_rows_by_due_date(monkeypatch):
    monkeypatch.setattr(pdfs, "get_schedule_text", lambda path: (
        "Problems Due Date\n"
        "Double Integrals: 1,3,4 Wed. 12/2\n"
        "Reversing the Order of Integration: 1,3,5 Wed. 12/2\n"
        "Triple Integrals: 2,3 Mon. 12/14\n"
        "Changing Variables: 2,3"))

    assert web.import_schedule(DUMMY) == (
        "Imported 4 rows into 2 assignments. Couldn't read a due date for: Changing Variables.")
    assert [t["topic"] for t in record()["topics"]] == [
        "Double Integrals", "Reversing the Order of Integration"]
    assert record("2026-12-14")["due_at"] == "2026-12-14T11:00"


def test_import_leaves_sent_assignment_alone(monkeypatch, flow):
    store.save_record({**record(), "status": "sent", "topics": []})
    monkeypatch.setattr(pdfs, "get_schedule_text", lambda path: "Problems Due Date\nNew: 1 Wed. 12/2")

    web.import_schedule(DUMMY)

    assert record()["topics"] == []
    assert web.submit(DUE, DUMMY) == "HW due 12/02/2026 is already sent."
    assert flow.sent == []

#  Submit 
def test_submit_builds_email_and_schedules_for_midnight(flow, tmp_path):
    assert web.submit(DUE, DUMMY) == "HW due 12/02/2026 scheduled for 12/02/2026 12:00 AM."

    sent = flow.sent[0]
    assert sent.send_at == MIDNIGHT
    assert sent.rec["subject"] == "MATH250 HW Submission due 12/02/2026 — Sam Lin"
    assert "due Wednesday, December 02, 2026" in sent.rec["body"]
    assert sent.pdf == tmp_path / "submissions" / f"MATH250_HW_{DUE}.pdf" and sent.pdf.exists()

    rec = record()
    assert (rec["status"], rec["send_at"], rec["job"]) == ("scheduled", "2026-12-02T00:00", "job-1")
    assert web.submit(DUE, DUMMY) == "HW due 12/02/2026 is already scheduled."

def test_submit_inside_window_sends_now(monkeypatch, flow):
    set_time(monkeypatch, 2026, 12, 2, 10, 55)
    web.submit(DUE, DUMMY)
    assert flow.sent[0].send_at == datetime(2026, 12, 2, 10, 55, tzinfo=NY)

def test_submit_after_class_starts_is_refused(monkeypatch, flow):
    set_time(monkeypatch, 2026, 12, 2, 11, 1)
    assert web.submit(DUE, DUMMY) == "HW due 12/02/2026: the submission window has closed."
    assert flow.sent == []

def test_send_failure_marks_failed_then_resubmit_works(monkeypatch, flow):
    def fail(rec, pdf, cfg, send_at):
        raise mail.MailError("classic Outlook isn't available on this computer")
    monkeypatch.setattr(mail, "schedule", fail)

    assert web.submit(DUE, DUMMY) == "HW due 12/02/2026 failed: classic Outlook isn't available on this computer"
    assert record()["status"] == "failed"

    monkeypatch.setattr(mail, "schedule", lambda rec, pdf, cfg, send_at: "msg-2")
    web.submit(DUE, DUMMY)
    assert record()["status"] == "scheduled" and record()["last_error"] is None

#  Cancel 
def test_cancel_deletes_queued_email_and_resets(flow):
    web.submit(DUE, DUMMY)

    assert web.cancel(DUE) == "HW due 12/02/2026 canceled."
    assert flow.canceled == ["job-1"]
    rec = record()
    assert (rec["status"], rec["send_at"], rec["job"]) == ("pending", None, None)

def test_cancel_refused_after_send_time(monkeypatch, flow):
    web.submit(DUE, DUMMY)
    set_time(monkeypatch, 2026, 12, 2, 0, 5)
    assert web.cancel(DUE) == "HW due 12/02/2026 can't be canceled: its send time has passed."
    assert flow.canceled == []

def test_cancel_failure_keeps_it_scheduled(monkeypatch, flow):
    web.submit(DUE, DUMMY)

    def fail(job):
        raise mail.MailError("it has already been sent")
    monkeypatch.setattr(mail, "cancel", fail)

    assert web.cancel(DUE) == "HW due 12/02/2026 was NOT canceled: it has already been sent"
    assert record()["status"] == "scheduled"

def test_cancel_pending_does_nothing():
    assert web.cancel(DUE) == "HW due 12/02/2026 is pending; there's nothing to cancel."

# The page 
def test_page_lists_assignment_with_hidden_schedule_button():
    html = page()
    assert "12/02/2026 11:00 AM" in html and "Reversing the Order of Integration: 1, 3, 5" in html
    assert '<button hidden data-label="Schedule">' in html
    assert f"/hw/{DUE}/cancel" not in html
    assert 'name="due_at"' not in html  # due dates can't be edited

def test_page_says_send_when_window_is_open(monkeypatch):
    set_time(monkeypatch, 2026, 12, 2, 9, 0)
    assert '<button hidden data-label="Send">' in page()

def test_page_cancel_button_works(flow):
    web.submit(DUE, DUMMY)
    assert f"/hw/{DUE}/cancel" in page()
    web.app.test_client().post(f"/hw/{DUE}/cancel")
    assert flow.canceled == ["job-1"]


def test_page_marks_sent_after_send_time_once_it_left_the_outbox(monkeypatch, flow):
    web.submit(DUE, DUMMY)
    monkeypatch.setattr(mail, "is_sent", lambda job: job == "job-1")

    page()
    assert record()["status"] == "scheduled"  # before the send time: not checked yet

    set_time(monkeypatch, 2026, 12, 2, 0, 5)
    page()
    assert record()["status"] == "sent"

def test_upload_rejects_non_pdf_and_bad_id():
    client = web.app.test_client()
    response = client.post(f"/hw/{DUE}/submit", data={"pdf": (BytesIO(b"x"), "hw.zip")},
                           follow_redirects=True)
    assert "Only PDF files are accepted." in response.get_data(as_text=True)
    assert client.post("/hw/..%5C..%5Cx/submit").status_code == 404  # ids become file names
    fake = {"pdf": (BytesIO(b"x"), "hw.pdf")}
    assert client.post("/hw/2026-02-30/submit", data=fake).status_code == 404  # not a real date