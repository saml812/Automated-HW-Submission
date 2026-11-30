import json
import os
from pathlib import Path

# data/
#   assignments/   one HW_<due date>.json per assignment
#   uploads/       files as uploaded (schedule.pdf, HW_<due date>.pdf)
#   submissions/   the compressed PDF that gets emailed (MATH250_HW_<due date>.pdf)
DATA_DIR = Path("data")

def get_assignments_dir() -> Path:
    return DATA_DIR / "assignments"

def get_uploads_dir() -> Path:
    return DATA_DIR / "uploads"

def get_submissions_dir() -> Path:
    return DATA_DIR / "submissions"

def get_assignment_path(hw_id: str) -> Path:
    return get_assignments_dir() / f"HW_{hw_id}.json"

def get_submission_pdf(hw_id: str) -> Path:
    get_submissions_dir().mkdir(parents=True, exist_ok=True)
    return get_submissions_dir() / f"MATH250_HW_{hw_id}.pdf"

def load(hw_id: str) -> dict | None:
    path = get_assignment_path(hw_id)
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))

def save_record(rec: dict) -> None:
    get_assignments_dir().mkdir(parents=True, exist_ok=True)
    path = get_assignment_path(rec["id"])
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec, indent=2), encoding="utf-8")
    os.replace(tmp, path)

def get_all_records() -> list[dict]:
    if not get_assignments_dir().exists():
        return []
    
    records = []
    for path in get_assignments_dir().glob("HW_*.json"):
        records.append(json.loads(path.read_text(encoding="utf-8")))

    return sorted(records, key=lambda r: r["id"])