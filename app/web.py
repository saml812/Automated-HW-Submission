import json
import os
import re
import threading
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from flask import Flask, Response, abort, flash, redirect, render_template, request, url_for

from app import mail, pdfs, store

# Configuration
load_dotenv(override=True)  # .env wins, so edits apply on restart

CONFIG = {
    "student_name": os.getenv("STUDENT_NAME", ""),
    "recipient_email": os.getenv("RECIPIENT_EMAIL", ""),
    "sender_email": os.getenv("SENDER_EMAIL", ""),

    # settings
    "timezone": "America/New_York",
    "class_start": "11:00",   # due time
    "window_opens": "00:00",  # start time
    "max_mb": 5.0,            # max attachment size
    "check_every": 5,         # seconds between send checks
}

# Status flow: pending -> scheduled -> sending -> sent (or failed); "past" = due before import
CAN_UPLOAD = ("pending", "failed")  # statuses that accept an upload

LOCK = threading.RLock()   # one record change at a time
WAKE = threading.Event()   # wakes the sender early

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", "local-only")
app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024

# Time
def now() -> datetime:
    return datetime.now(ZoneInfo(CONFIG["timezone"]))

def local(iso: str) -> datetime:
    """Date/time string -> local time."""
    return datetime.fromisoformat(iso).replace(tzinfo=ZoneInfo(CONFIG["timezone"]))

# Submission window: window_opens to class_start on the due date (read from CONFIG each time)
def _on_due_date(rec: dict, hhmm: str) -> datetime:
    """A time of day on the assignment's due date (its id)."""
    t = datetime.strptime(hhmm, "%H:%M")
    return local(rec["id"]).replace(hour=t.hour, minute=t.minute)

def window_start(rec: dict) -> datetime:
    """When the window opens."""
    return _on_due_date(rec, CONFIG["window_opens"])

def window_end(rec: dict) -> datetime:
    """When the window closes (the due time)."""
    return _on_due_date(rec, CONFIG["class_start"])

def window_open(rec: dict) -> bool:
    """Is the window open right now?"""
    return window_start(rec) <= now() <= window_end(rec)

# Display
@app.template_filter("when")
def show_when(value: datetime) -> str:
    return value.strftime("%m/%d/%Y %I:%M %p")

def show_clock(value: datetime) -> str:
    return value.strftime("%I:%M %p").lstrip("0")

app.add_template_filter(window_end, "due")

@app.template_filter("window")
def show_window(rec: dict) -> str:
    """e.g. "Mon 11/30, 5:00 PM – 10:00 PM"."""
    start, end = window_start(rec), window_end(rec)
    return f"{start.strftime('%a %m/%d')}, {show_clock(start)} – {show_clock(end)}"

def label(hw_id: str) -> str:
    """e.g. "HW due 12/02/2026"."""
    due = datetime.fromisoformat(hw_id)
    return "HW due " + due.strftime("%m/%d/%Y")

# Schedule
def import_schedule(schedule_pdf: Path) -> str:
    """Create one assignment per due date from the schedule PDF."""
    if not pdfs.is_valid_pdf(schedule_pdf):
        return "Schedule rejected."
    text = pdfs.get_schedule_text(schedule_pdf)
    if not text.strip():
        return "Schedule rejected."

    rows = pdfs.get_schedule_rows(text, now().year)

    # Group topics by due date
    by_date: dict[str, list[dict]] = {}
    undated = []
    for row in rows:
        due_date = row["due_date"]
        if not due_date:
            undated.append(row["topic"])
            continue
        by_date.setdefault(due_date, []).append({"topic": row["topic"], "problems": row["problems"]})

    for due_date, topics in by_date.items():
        rec: dict[str, Any] | None = store.load(due_date)
        if rec is None:
            rec = {"id": due_date, "status": "pending"}
        if rec["status"] not in (*CAN_UPLOAD, "past"):
            continue  # leave scheduled/sending/sent alone
        rec["topics"] = topics
        if now() > window_end(rec):
            rec["status"] = "past"  # due date passed: only Delete is offered
        elif rec["status"] == "past":
            rec["status"] = "pending"  # window moved later in CONFIG
        store.save_record(rec)

    if undated:
        return f"Schedule imported (no date for: {'; '.join(undated)})."
    return "Schedule imported."

# Homework
def create_email(rec: dict) -> tuple[str, str]:
    """Subject and body from the email templates."""
    context = dict(rec)
    context["student_name"] = CONFIG["student_name"]
    context["due"] = window_end(rec)
    subject = app.jinja_env.get_template("email_subject.txt").render(context)
    body = app.jinja_env.get_template("email_body.txt").render(context)
    return subject.strip(), body.strip()

def submit(hw_id: str, homework_pdf: Path) -> str:
    """Compress the PDF, build the email and schedule it."""
    with LOCK:
        if not pdfs.is_valid_pdf(homework_pdf):
            return f"{label(hw_id)} rejected."
        rec = store.load(hw_id)
        if rec is None:
            return "Not found."
        if rec["status"] not in CAN_UPLOAD:
            return f"{label(hw_id)} already {rec['status']}."
        if now() > window_end(rec):
            return f"{label(hw_id)} closed."

        # Compress and build the email
        destination = store.get_submission_pdf(hw_id)
        destination.parent.mkdir(parents=True, exist_ok=True)
        pdfs.compress(homework_pdf, destination, CONFIG["max_mb"])
        subject, body = create_email(rec)
        rec["subject"] = subject
        rec["body"] = body
        rec["last_error"] = None

        # The sender emails it when the window opens (now, if already open)
        rec["status"] = "scheduled"
        store.save_record(rec)
        sending_now = window_open(rec)
    WAKE.set()
    if sending_now:
        return f"{label(hw_id)} sending."
    return f"{label(hw_id)} scheduled."

def cancel(hw_id: str) -> str:
    """Unschedule a submission."""
    with LOCK:
        rec = store.load(hw_id)
        if rec is None:
            return "Not found."
        if rec["status"] != "scheduled":
            return f"{label(hw_id)} {rec['status']}."
        rec["status"] = "pending"
        rec["last_error"] = None
        store.save_record(rec)
        return f"{label(hw_id)} canceled."

def delete(hw_id: str) -> str:
    """Remove an assignment and its files."""
    with LOCK:
        rec = store.load(hw_id)
        if rec is None:
            return "Not found."
        store.delete(hw_id)
    return f"{label(hw_id)} deleted."

# Background sender
def check_sends() -> None:
    """Send scheduled emails whose window is open; mark them sent once in Sent Items.
    Outlook calls happen outside the lock (Outlook can be slow)."""
    to_send, to_confirm = [], []
    with LOCK:
        for rec in store.get_all_records():
            if rec["status"] == "scheduled":
                if now() > window_end(rec):
                    # Never send late
                    rec["status"] = "failed"
                    rec["last_error"] = "window closed before it was sent"
                    store.save_record(rec)
                elif window_open(rec):
                    rec["status"] = "sending"  # claim it
                    rec["job"] = None
                    rec["sending_since"] = now().isoformat()
                    store.save_record(rec)
                    to_send.append(rec)
            elif rec["status"] == "sending":
                to_confirm.append(rec)

    for rec in to_send:
        changes = {}
        try:
            changes["job"] = mail.send(rec, store.get_submission_pdf(rec["id"]), CONFIG)
        except Exception as exc:  # MailError, or anything unexpected: never leave it "sending"
            changes = {"status": "failed", "last_error": str(exc)}
        with LOCK:
            current = store.load(rec["id"])
            if current and current["status"] == "sending":  # skip if deleted meanwhile
                store.save_record({**current, **changes})

    # Outbox = sending
    # Sent Items = sent, in neither = failed
    for rec in to_confirm:
        place = mail.where(rec["subject"])
        if place == "sent":
            changes = {"status": "sent"}
        elif place == "missing" and _handed_off_a_while_ago(rec):
            changes = {"status": "failed", "last_error": "not in Outlook's Outbox or Sent Items"}
        else:
            continue  # in the Outbox, just handed over, or Outlook can't tell right now
        with LOCK:
            current = store.load(rec["id"])
            if current and current["status"] == "sending":
                store.save_record({**current, **changes})

def _handed_off_a_while_ago(rec: dict) -> bool:
    """Past the moment Outlook may briefly have it in neither folder (Outbox -> Sent Items)."""
    since = rec.get("sending_since")
    return not since or (now() - datetime.fromisoformat(since)).total_seconds() > 60

def _sender_loop() -> None:
    """Run check_sends every few seconds, or right away when woken."""
    while True:
        try:
            check_sends()
        except Exception:  # keep going; retry next pass
            app.logger.exception("send check failed")
        WAKE.wait(CONFIG["check_every"])
        WAKE.clear()

def start_sender() -> None:
    threading.Thread(target=_sender_loop, name="sender", daemon=True).start()


# Routes
@app.get("/")
def index():
    records = store.get_all_records()
    open_now = _open_now(records)
    return render_template("index.html", records=records, open_now=open_now, can_upload=CAN_UPLOAD,
                           version=_version(records, open_now))

@app.get("/events")
def events():
    """Live updates: push the page version on every change; the page reloads when it differs."""
    def stream():
        last = None
        while True:
            records = store.get_all_records()
            current = _version(records, _open_now(records))
            if current != last:
                yield f"data: {current}\n\n"
                last = current
            else:
                yield ": keep-alive\n\n"  # also ends the loop when the tab closes
            with store.changed:
                store.changed.wait(timeout=1)
    return Response(stream(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache"})

def _open_now(records: list[dict]) -> set:
    """Ids of assignments whose window is open."""
    return {r["id"] for r in records if window_open(r)}

STARTED = time.time()  # new on each restart, so the page reloads after code edits

def _version(records: list[dict], open_now: set) -> str:
    """One-line snapshot of what the page shows."""
    return json.dumps([STARTED, records, sorted(open_now)])

@app.post("/schedule")
def upload_schedule():
    path = _save_upload(store.get_uploads_dir() / "schedule.pdf")
    if path:
        _run(import_schedule, path)
    return redirect(url_for("index"))

@app.post("/hw/<hw_id>/submit")
def upload_homework(hw_id):
    _check_id(hw_id)
    path = _save_upload(store.get_upload_pdf(hw_id))
    if path:
        _run(submit, hw_id, path)
    return redirect(url_for("index"))

@app.post("/hw/<hw_id>/delete")
def delete_homework(hw_id):
    _check_id(hw_id)
    flash(delete(hw_id))
    return redirect(url_for("index"))

@app.post("/hw/<hw_id>/cancel")
def cancel_homework(hw_id):
    _check_id(hw_id)
    flash(cancel(hw_id))
    return redirect(url_for("index"))

def _check_id(hw_id: str) -> None:
    """Only real YYYY-MM-DD dates (ids become file names)."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", hw_id):
        abort(404)
    try:
        date.fromisoformat(hw_id)
    except ValueError:
        abort(404)

def _save_upload(path: Path) -> Path | None:
    """Save the uploaded PDF to path."""
    file = request.files.get("pdf")
    if not file or not file.filename:
        flash("Choose a file.")
        return None
    if not file.filename.lower().endswith(".pdf"):
        flash("PDF only.")
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    file.save(path)
    return path

def _run(action, *args) -> None:
    """Run an action and show its message."""
    try:
        flash(action(*args))
    except pdfs.PdfError:
        flash("Rejected.")

if __name__ == "__main__":
    debug = os.getenv("DEBUG") == "1"  # restart on code, template and .env edits
    # Debug mode runs two processes; only the server one sends
    if not debug or os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        start_sender()
    watch = [str(p) for p in (Path(__file__).parent / "templates").iterdir()] + [".env"]
    app.run(host="127.0.0.1", port=5000, debug=debug, extra_files=watch)
