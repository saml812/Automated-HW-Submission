import os
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from flask import Flask, abort, flash, redirect, render_template, request, url_for

from app import mail, pdfs, store

# Configuration
load_dotenv()

CONFIG = {
    "student_name": os.getenv("STUDENT_NAME", ""),
    "instructor_email": os.getenv("INSTRUCTOR_EMAIL", ""),

    # settings
    "timezone": "America/New_York",
    "class_start": "11:00",   # due time
    "window_opens": "00:00",  # start time
    "max_mb": 3.0,            # max attachment size
}

# Statuses that can take an upload (a scheduled one can only be canceled)
CAN_UPLOAD = ("pending", "failed")

app = Flask(__name__)
app.secret_key = os.urandom(16)
app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024

# Time 
# Records store local times without a zone ("2026-12-02T11:00"); these add it.
def now() -> datetime:
    return datetime.now(ZoneInfo(CONFIG["timezone"]))

def local(iso: str) -> datetime:
    return datetime.fromisoformat(iso).replace(tzinfo=ZoneInfo(CONFIG["timezone"]))

# Window opens at midnight until class starts.
def window_start(rec: dict) -> datetime:
    opens = datetime.strptime(CONFIG["window_opens"], "%H:%M")
    return local(rec["due_at"]).replace(hour=opens.hour, minute=opens.minute)

def window_end(rec: dict) -> datetime:
    return local(rec["due_at"])

@app.template_filter("when")
def show_when(value: str | datetime) -> str:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.strftime("%m/%d/%Y %I:%M %p")

def label(hw_id: str) -> str:
    due = datetime.fromisoformat(hw_id)
    return "HW due " + due.strftime("%m/%d/%Y")

# Workflow 1: homework schedule 
def import_schedule(schedule_pdf: Path) -> str:
    """Create one assignment per due date, listing every topic due that day."""
    if not pdfs.is_valid_pdf(schedule_pdf):
        return "Rejected: the schedule isn't a readable PDF."
    text = pdfs.get_schedule_text(schedule_pdf)
    if not text.strip():
        return "No text found in the schedule PDF."

    rows = pdfs.get_schedule_rows(text, now().year)

    # Group the rows by due date: everything due the same day is one assignment.
    by_date: dict[str, list[dict]] = {}
    undated = []
    for row in rows:
        due_date = row["due_date"]
        if not due_date:
            undated.append(row["topic"])
            continue
        if due_date not in by_date:
            by_date[due_date] = []
        by_date[due_date].append({"topic": row["topic"], "problems": row["problems"]})

    for due_date, topics in by_date.items():
        # A record holds mixed values (strings, a list of topics, None), so say so up front.
        rec: dict[str, Any] | None = store.load(due_date)
        if rec is None:
            rec = {"id": due_date, "status": "pending"}
        if rec["status"] in ("scheduled", "sent"):
            continue  # don't change an assignment that's already been handed off or sent
        rec["topics"] = topics
        rec["due_at"] = f"{due_date}T{CONFIG['class_start']}"
        store.save_record(rec)

    message = f"Imported {len(rows)} rows into {len(by_date)} assignments."
    if undated:
        message += f" Couldn't read a due date for: {'; '.join(undated)}."
    return message

# Workflow 2: homework 
def create_email(rec: dict) -> tuple[str, str]:
    """Create the subject and body templates for this assignment."""
    context = dict(rec)
    context["student_name"] = CONFIG["student_name"]
    context["due"] = local(rec["due_at"])
    subject = app.jinja_env.get_template("email_subject.txt").render(context)
    body = app.jinja_env.get_template("email_body.txt").render(context)
    return subject.strip(), body.strip()

def submit(hw_id: str, homework_pdf: Path) -> str:
    if not pdfs.is_valid_pdf(homework_pdf):
        return f"{label(hw_id)}: rejected."
    rec = store.load(hw_id)
    if rec is None:
        return "Assignment not found."
    if rec["status"] not in CAN_UPLOAD:
        return f"{label(hw_id)} is already {rec['status']}."
    if now() > window_end(rec):
        return f"{label(hw_id)}: the submission window has closed."

    # Step 2: compress.  Step 3: build the email.
    destination = store.get_submission_pdf(hw_id)
    pdf = pdfs.compress(homework_pdf, destination, CONFIG["max_mb"])
    subject, body = create_email(rec)
    rec["subject"] = subject
    rec["body"] = body

    # Send at midnight on the due date, or right away if the window is already open.
    send_at = max(now(), window_start(rec))
    rec["send_at"] = send_at.strftime("%Y-%m-%dT%H:%M")
    rec["last_error"] = None

    # Step 4: hand it to Outlook, held until the send time.
    try:
        rec["job"] = mail.schedule(rec, pdf, CONFIG, send_at)
    except mail.MailError as exc:
        rec["status"] = "failed"
        rec["last_error"] = str(exc)
        store.save_record(rec)
        return f"{label(hw_id)} failed: {exc}"

    rec["status"] = "scheduled"
    store.save_record(rec)
    return f"{label(hw_id)} scheduled for {show_when(send_at)}."

def cancel(hw_id: str) -> str:
    """Delete the held email from the Outlook Outbox and set the assignment back to pending."""
    rec = store.load(hw_id)
    if rec is None:
        return "Assignment not found."
    if rec["status"] != "scheduled":
        return f"{label(hw_id)} is {rec['status']}; there's nothing to cancel."
    if now() >= local(rec["send_at"]):
        return f"{label(hw_id)} can't be canceled: its send time has passed."

    try:
        mail.cancel(rec["job"])
    except mail.MailError as exc:
        return f"{label(hw_id)} was NOT canceled: {exc}"

    rec["status"] = "pending"
    rec["send_at"] = None
    rec["job"] = None
    rec["last_error"] = None
    store.save_record(rec)
    return f"{label(hw_id)} canceled."


# Routes 
@app.get("/")
def index():
    records = store.get_all_records()

    # Once a scheduled email's send time has passed and it has left the Outlook Outbox, it's sent.
    for rec in records:
        if rec["status"] != "scheduled" or not rec.get("job"):
            continue
        if now() >= local(rec["send_at"]) and mail.is_sent(rec["job"]):
            rec["status"] = "sent"
            store.save_record(rec)

    # Assignments whose window is open right now: an upload sends immediately ("Send").
    open_now = set()
    for rec in records:
        if not rec.get("due_at"):
            continue
        if window_start(rec) <= now() <= window_end(rec):
            open_now.add(rec["id"])

    return render_template("index.html", records=records, open_now=open_now, can_upload=CAN_UPLOAD)

@app.post("/schedule")
def upload_schedule():
    path = _save_upload("schedule.pdf")
    if path:
        _run(import_schedule, path)
    return redirect(url_for("index"))

@app.post("/hw/<hw_id>/submit")
def upload_homework(hw_id):
    _check_id(hw_id)
    path = _save_upload(f"HW_{hw_id}.pdf")
    if path:
        _run(submit, hw_id, path)
    return redirect(url_for("index"))

@app.post("/hw/<hw_id>/cancel")
def cancel_homework(hw_id):
    _check_id(hw_id)
    flash(cancel(hw_id))
    return redirect(url_for("index"))

def _check_id(hw_id: str) -> None:
    """Ids become file names, so allow only a real YYYY-MM-DD date (not 2026-02-30)."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", hw_id):
        abort(404)
    try:
        date.fromisoformat(hw_id)
    except ValueError:
        abort(404)

def _save_upload(name: str) -> Path | None:
    file = request.files.get("pdf")
    if not file or not file.filename:
        flash("Choose a file first.")
        return None
    if not file.filename.lower().endswith(".pdf"):
        flash("Only PDF files are accepted.")
        return None
    store.get_uploads_dir().mkdir(parents=True, exist_ok=True)
    path = store.get_uploads_dir() / name
    file.save(path)
    return path

def _run(action, *args) -> None:
    try:
        flash(action(*args))
    except pdfs.PdfError as exc:
        flash(f"Rejected: {exc}.")

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000)
