from datetime import datetime
from io import BytesIO
from pathlib import Path
import threading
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
    monkeypatch.setitem(web.CONFIG, "student_name", "John Doe")
    monkeypatch.setitem(web.CONFIG, "recipient_email", "prof@example.edu")
    monkeypatch.setitem(web.CONFIG, "timezone", "America/New_York")
    monkeypatch.setitem(web.CONFIG, "class_start", "11:00")
    monkeypatch.setitem(web.CONFIG, "window_opens", "00:00")
    monkeypatch.setitem(web.CONFIG, "max_mb", 3.0)
    store.save_record({"id": DUE, "status": "pending",
                "topics": [{"topic": "Reversing the Order of Integration", "problems": "1, 3, 5"}]})
    set_time(monkeypatch, 2026, 11, 30, 12, 0)  # two days early, unless a test changes it

def set_time(monkeypatch, *when):
    monkeypatch.setattr(web, "now", lambda: datetime(*when, tzinfo=NY))

@pytest.fixture
def flow(monkeypatch):
    """Fake Outlook: records each email handed to it (and when) instead of sending."""
    fake = SimpleNamespace(sent=[], in_sent_items=set(), in_outbox=set())

    def send(rec, pdf, cfg):
        fake.sent.append(SimpleNamespace(rec=dict(rec), pdf=pdf, at=web.now()))
        return f"job-{len(fake.sent)}"

    monkeypatch.setattr(mail, "send", send)
    def where(subject):
        if subject in fake.in_sent_items:
            return "sent"
        return "outbox" if subject in fake.in_outbox else "missing"
    monkeypatch.setattr(mail, "where", where)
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
        "Schedule imported (no date for: Changing Variables).")
    assert [t["topic"] for t in record()["topics"]] == [
        "Double Integrals", "Reversing the Order of Integration"]
    assert web.window_end(record("2026-12-14")) == datetime(2026, 12, 14, 11, 0, tzinfo=NY)


def test_import_leaves_sent_assignment_alone(monkeypatch, flow):
    store.save_record({**record(), "status": "sent", "topics": []})
    monkeypatch.setattr(pdfs, "get_schedule_text", lambda path: "Problems Due Date\nNew: 1 Wed. 12/2")

    web.import_schedule(DUMMY)

    assert record()["topics"] == []
    assert web.submit(DUE, DUMMY) == "HW due 12/02/2026 already sent."
    assert flow.sent == []

#  Submit
def test_submit_before_window_is_held_by_the_app(flow):
    assert web.submit(DUE, DUMMY) == "HW due 12/02/2026 scheduled."
    assert flow.sent == []  # nothing goes to Outlook until the window opens

    rec = record()
    assert rec["status"] == "scheduled"
    assert rec["subject"] == "MATH250 HW Submission due 12/02/2026"
    assert "due Wednesday, December 02, 2026" in rec["body"]
    assert store.get_submission_pdf(DUE).exists()
    assert web.submit(DUE, DUMMY) == "HW due 12/02/2026 already scheduled."

def test_submit_inside_window_sends_now(monkeypatch, flow):
    set_time(monkeypatch, 2026, 12, 2, 10, 55)
    assert web.submit(DUE, DUMMY) == "HW due 12/02/2026 sending."
    assert flow.sent == []  # the request never waits on Outlook...
    web.check_sends()       # ...the background sender (woken right away) hands it over
    (sent,) = flow.sent
    assert sent.pdf == store.get_submission_pdf(DUE)
    assert (record()["status"], record()["job"]) == ("sending", "job-1")

def test_submit_after_class_starts_is_refused(monkeypatch, flow):
    set_time(monkeypatch, 2026, 12, 2, 11, 1)
    assert web.submit(DUE, DUMMY) == "HW due 12/02/2026 closed."
    assert flow.sent == []

def test_send_failure_marks_failed_then_resubmit_works(monkeypatch, flow):
    set_time(monkeypatch, 2026, 12, 2, 9, 0)
    def fail(rec, pdf, cfg):
        raise mail.MailError("classic Outlook isn't available on this computer")
    monkeypatch.setattr(mail, "send", fail)

    web.submit(DUE, DUMMY)
    web.check_sends()
    assert record()["status"] == "failed"
    assert record()["last_error"] == "classic Outlook isn't available on this computer"

    monkeypatch.setattr(mail, "send", lambda rec, pdf, cfg: "job-2")
    web.submit(DUE, DUMMY)
    web.check_sends()
    assert record()["status"] == "sending" and record()["last_error"] is None

#  Background sender
def test_sender_waits_then_sends_when_window_opens(monkeypatch, flow):
    web.submit(DUE, DUMMY)
    web.check_sends()
    assert flow.sent == []  # still two days early

    set_time(monkeypatch, 2026, 12, 2, 0, 0)
    web.check_sends()
    assert [s.at for s in flow.sent] == [MIDNIGHT]
    assert record()["status"] == "sending"

    web.check_sends()
    assert len(flow.sent) == 1  # never sent twice

def test_sender_marks_sent_once_in_sent_items(monkeypatch, flow):
    set_time(monkeypatch, 2026, 12, 2, 9, 0)
    web.submit(DUE, DUMMY)
    web.check_sends()
    assert record()["status"] == "sending"

    flow.in_sent_items.add(record()["subject"])
    web.check_sends()
    assert record()["status"] == "sent"

def test_sender_sends_late_start_inside_window(monkeypatch, flow):
    web.submit(DUE, DUMMY)
    set_time(monkeypatch, 2026, 12, 2, 9, 30)  # app started mid-window
    web.check_sends()
    assert record()["status"] == "sending"

def test_sender_wont_send_after_window_closed(monkeypatch, flow):
    web.submit(DUE, DUMMY)
    set_time(monkeypatch, 2026, 12, 2, 11, 30)  # app wasn't running during the window
    web.check_sends()
    assert flow.sent == []
    assert record()["status"] == "failed"
    assert record()["last_error"] == "window closed before it was sent"

def test_closing_the_window_in_config_stops_a_send(monkeypatch, flow):
    """The bug: the window was edited to closed, and it still sent."""
    set_time(monkeypatch, 2026, 12, 2, 9, 0)
    assert "open" in page()
    monkeypatch.setitem(web.CONFIG, "class_start", "08:00")  # now it closed at 8:00

    assert web.submit(DUE, DUMMY) == "HW due 12/02/2026 closed."
    web.check_sends()
    assert flow.sent == []

def test_window_edited_closed_after_scheduling_doesnt_send(monkeypatch, flow):
    web.submit(DUE, DUMMY)
    set_time(monkeypatch, 2026, 12, 2, 9, 0)
    monkeypatch.setitem(web.CONFIG, "class_start", "08:00")
    web.check_sends()
    assert flow.sent == [] and record()["status"] == "failed"

def test_window_edited_later_moves_the_send(monkeypatch, flow):
    web.submit(DUE, DUMMY)
    monkeypatch.setitem(web.CONFIG, "window_opens", "09:00")
    set_time(monkeypatch, 2026, 12, 2, 8, 0)
    web.check_sends()
    assert flow.sent == []  # would have gone at midnight under the old window
    set_time(monkeypatch, 2026, 12, 2, 9, 0)
    web.check_sends()
    assert len(flow.sent) == 1

#  Cancel
def test_cancel_unschedules(flow):
    web.submit(DUE, DUMMY)

    assert web.cancel(DUE) == "HW due 12/02/2026 canceled."
    rec = record()
    assert rec["status"] == "pending"

    web.check_sends()
    assert flow.sent == []

def test_cancel_after_handed_to_outlook_is_refused(monkeypatch, flow):
    set_time(monkeypatch, 2026, 12, 2, 9, 0)
    web.submit(DUE, DUMMY)
    web.check_sends()
    assert web.cancel(DUE) == "HW due 12/02/2026 sending."

def test_delete_removes_assignment_and_its_files(flow):
    web.submit(DUE, DUMMY)
    assert store.get_submission_pdf(DUE).exists()

    web.app.test_client().post(f"/hw/{DUE}/delete")
    assert store.load(DUE) is None
    assert not store.get_submission_pdf(DUE).exists()
    assert f"/hw/{DUE}/" not in page()

def test_delete_of_scheduled_never_sends(monkeypatch, flow):
    web.submit(DUE, DUMMY)
    assert web.delete(DUE) == "HW due 12/02/2026 deleted."
    set_time(monkeypatch, 2026, 12, 2, 0, 0)
    web.check_sends()
    assert flow.sent == []

def test_delete_while_outlook_is_sending(monkeypatch, flow):
    set_time(monkeypatch, 2026, 12, 2, 9, 0)
    web.submit(DUE, DUMMY)

    def send_then_deleted(rec, pdf, cfg):
        store.delete(DUE)  # user clicks Delete while Outlook is busy
        return "job-1"
    monkeypatch.setattr(mail, "send", send_then_deleted)
    web.check_sends()  # doesn't crash or bring the record back
    assert store.load(DUE) is None

def test_page_has_delete_button_for_every_status(flow):
    assert f'action="/hw/{DUE}/delete"' in page()
    web.submit(DUE, DUMMY)
    assert f'action="/hw/{DUE}/delete"' in page()

def test_cancel_pending_does_nothing():
    assert web.cancel(DUE) == "HW due 12/02/2026 pending."

# The page
def test_page_lists_assignment_with_window_and_hidden_schedule_button():
    html = page()
    assert "12/02/2026 11:00 AM" in html and "Reversing the Order of Integration: 1, 3, 5" in html
    assert "Wed 12/02, 12:00 AM – 11:00 AM" in html
    assert '<span class="closed">closed</span>' in html
    assert '<button hidden data-label="Schedule">' in html
    assert f"/hw/{DUE}/cancel" not in html
    assert 'name="due_at"' not in html  # due dates can't be edited

def test_page_says_send_when_window_is_open(monkeypatch):
    set_time(monkeypatch, 2026, 12, 2, 9, 0)
    html = page()
    assert '<button hidden data-label="Send">' in html and '<span class="open">open</span>' in html

def test_page_cancel_button_works_without_confirmation(flow):
    web.submit(DUE, DUMMY)
    html = page()
    assert f"/hw/{DUE}/cancel" in html and "confirm(" not in html
    web.app.test_client().post(f"/hw/{DUE}/cancel")
    assert record()["status"] == "pending"

def first_event() -> str:
    """The first version the live-update stream pushes to a newly opened page."""
    response = web.app.test_client().get("/events", buffered=False)
    chunk = next(response.response)
    response.close()
    chunk = chunk.decode() if isinstance(chunk, bytes) else chunk
    assert chunk.startswith("data: ")
    return chunk[len("data: "):].strip()

def test_live_version_changes_when_status_or_window_changes(monkeypatch, flow):
    first = first_event()
    assert first_event() == first
    assert first == web._version(store.get_all_records(), set())  # what the page was rendered with

    web.submit(DUE, DUMMY)
    second = first_event()
    assert second != first

    set_time(monkeypatch, 2026, 12, 2, 0, 0)  # window opens
    assert first_event() != second

def test_saving_wakes_the_live_stream():
    woke = []
    def wait():
        with store.changed:  # saving needs this lock, so it can only happen once wait() releases it
            ready.set()
            woke.append(store.changed.wait(timeout=5))
    ready = threading.Event()
    waiter = threading.Thread(target=wait)
    waiter.start()
    ready.wait()
    store.save_record(record())
    waiter.join()
    assert woke == [True]

def test_upload_rejects_non_pdf_and_bad_id():
    client = web.app.test_client()
    response = client.post(f"/hw/{DUE}/submit", data={"pdf": (BytesIO(b"x"), "hw.zip")},
                           follow_redirects=True)
    assert "PDF only." in response.get_data(as_text=True)
    assert client.post("/hw/..%5C..%5Cx/submit").status_code == 404  # ids become file names
    fake = {"pdf": (BytesIO(b"x"), "hw.pdf")}
    assert client.post("/hw/2026-02-30/submit", data=fake).status_code == 404  # not a real date


#  Re-import marks past-due assignments
def test_import_marks_past_due_as_past_with_only_delete(monkeypatch, flow):
    monkeypatch.setattr(pdfs, "get_schedule_text", lambda path: (
        "Problems Due Date\nOld: 1 Wed. 12/2\nNext: 2 Mon. 12/14"))
    set_time(monkeypatch, 2026, 12, 3, 9, 0)  # 12/2 is over
    web.import_schedule(DUMMY)

    assert record()["status"] == "past"
    assert record("2026-12-14")["status"] == "pending"
    html = page()
    assert f"/hw/{DUE}/submit" not in html and f"/hw/{DUE}/cancel" not in html
    assert f"/hw/{DUE}/delete" in html
    assert web.submit(DUE, DUMMY) == "HW due 12/02/2026 already past."

def test_import_leaves_sent_alone_even_if_past(monkeypatch, flow):
    store.save_record({**record(), "status": "sent"})
    monkeypatch.setattr(pdfs, "get_schedule_text", lambda path: "Problems Due Date\nOld: 1 Wed. 12/2")
    set_time(monkeypatch, 2026, 12, 3, 9, 0)
    web.import_schedule(DUMMY)
    assert record()["status"] == "sent"

def test_import_unmarks_past_if_window_moved_later(monkeypatch, flow):
    monkeypatch.setattr(pdfs, "get_schedule_text", lambda path: "Problems Due Date\nOld: 1 Wed. 12/2")
    set_time(monkeypatch, 2026, 12, 2, 12, 0)  # after 11:00 class
    web.import_schedule(DUMMY)
    assert record()["status"] == "past"
    monkeypatch.setitem(web.CONFIG, "class_start", "13:00")
    web.import_schedule(DUMMY)
    assert record()["status"] == "pending"


#  Stuck "sending" safety nets
def test_status_follows_outlook_outbox_then_sent(monkeypatch, flow):
    """e.g. Outlook's sign-in expired: the email waits in the Outbox until you sign in."""
    set_time(monkeypatch, 2026, 12, 2, 9, 0)
    web.submit(DUE, DUMMY)
    web.check_sends()
    flow.in_outbox.add(record()["subject"])

    set_time(monkeypatch, 2026, 12, 2, 13, 0)  # hours later, even past class start
    web.check_sends()
    assert record()["status"] == "sending"  # no app-side timer: Outlook still has it

    flow.in_sent_items.add(record()["subject"])  # signed in; Outlook sent it
    web.check_sends()
    assert record()["status"] == "sent"

def test_status_failed_when_gone_from_outlook(monkeypatch, flow):
    set_time(monkeypatch, 2026, 12, 2, 9, 0)
    web.submit(DUE, DUMMY)
    web.check_sends()
    web.check_sends()
    assert record()["status"] == "sending"  # just handed over: may be between folders

    set_time(monkeypatch, 2026, 12, 2, 9, 2)  # deleted from the Outbox meanwhile
    web.check_sends()
    assert record()["status"] == "failed"
    assert record()["last_error"] == "not in Outlook's Outbox or Sent Items"

def test_status_unchanged_when_outlook_cant_tell(monkeypatch, flow):
    set_time(monkeypatch, 2026, 12, 2, 9, 0)
    web.submit(DUE, DUMMY)
    web.check_sends()
    monkeypatch.setattr(mail, "where", lambda subject: None)
    set_time(monkeypatch, 2026, 12, 2, 9, 30)
    web.check_sends()
    assert record()["status"] == "sending"

def test_unexpected_send_error_marks_failed(monkeypatch, flow):
    set_time(monkeypatch, 2026, 12, 2, 9, 0)
    web.submit(DUE, DUMMY)
    def boom(rec, pdf, cfg):
        raise RuntimeError("COM went away")
    monkeypatch.setattr(mail, "send", boom)
    web.check_sends()
    assert record()["status"] == "failed" and record()["last_error"] == "COM went away"

def test_page_script_has_no_template_code():
    """Jinja inside <script> broke the editor ("Property assignment expected")."""
    html = page()
    script = html[html.index("<script>"):]
    assert "{{" not in script and "{%" not in script
    assert 'data-version="' in html
