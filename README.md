# Automation HW Submission
Hunter College CSCI39531 Project

A local web app that emails my MATH250 homework.

1. **Upload a assignment schedule PDF**: It extracts all assignments and creates them with it's due dates on the web app.
2. **Upload a homework PDF**: It automatically compresses the file and emails it through classic Outlook when the submission window opens on the due date.

## Setup (Windows)

1. Install **classic Outlook** and sign in.
2. Install and configure:

```powershell
py -m venv .venv
.venv\Scripts\pip install -r requirements.txt
create a .env file    # then fill in your name, sender email, and the instructor's email
```

## Run

Run `run.bat`, then open http://127.0.0.1:5000.

## Settings

- `.env`: `STUDENT_NAME`, `INSTRUCTOR_EMAIL`, `SENDER_EMAIL` and `DEBUG=1`
- `CONFIG` in `app/web.py`: class time, send window, size limit.

## Test

```powershell
.venv\Scripts\pip install pytest
.venv\Scripts\python -m pytest
```