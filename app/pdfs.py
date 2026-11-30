import re
import shutil
import unicodedata
from datetime import date
from pathlib import Path

import pdfplumber
from pypdf import PdfReader, PdfWriter

from app.error import PdfError

# Validation
def is_valid_pdf(path: Path) -> bool:
    """True if the file is a readable, unlocked PDF with at least one page."""
    try:
        return len(PdfReader(path).pages) > 0
    except Exception:
        return False

# Schedule parsing
# The assignments are listed as rows under a "Problems  Due Date" header:
#   Triple Integrals: 2,3,4,6,7 Mon. 12/14
#   Partial Derivatives: 1ab,2a,4,5,6ac,7,9,12 Mon. 10/5
#   Curves in R 2 and R 3: 1,2acd,3,4 Tues. 10/13
HEADER = re.compile(r"^Problems\s+Due\s+Date$", re.IGNORECASE)
PROBLEM = r"\d+[a-z]*"
ROW = re.compile(
    rf"^(?P<topic>[^:]+):\s*(?P<problems>{PROBLEM}(?:\s*,\s*{PROBLEM})*)"
    r"(?:\s+(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*\.?\s+(?P<month>\d{1,2})/(?P<day>\d{1,2}))?$",
    re.IGNORECASE,
)

def get_schedule_text(path: Path) -> str:
    """Get the text in the PDF, one page after another."""
    page_texts = []
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            text = page.extract_text()
            if text:
                page_texts.append(text)
    return "\n".join(page_texts)

def get_schedule_rows(text: str, year: int) -> list[dict]:
    """Return one {topic, problems, due_date} per line."""
    lines = []
    for line in clean(text).splitlines():
        lines.append(line.strip())

    # Rows start after the header; above it are the course rules.
    # If there's no header, read every line.
    start = 0
    for i, line in enumerate(lines):
        if HEADER.match(line):
            start = i + 1
            break

    rows = []
    for line in lines[start:]:
        if not line:
            continue

        match = ROW.match(line)
        if not match:
            rows.append({"topic": line, "problems": "", "due_date": None})
            continue

        rows.append({
            "topic": match["topic"].strip(),
            "problems": format_problems(match["problems"]),
            "due_date": get_due_date(match, year),
        })
    return rows

def format_problems(raw: str) -> str:
    problems = []
    for problem in raw.split(","):
        problems.append(problem.strip())
    return ", ".join(problems)

def get_due_date(match: re.Match, year: int) -> str | None:
    if not match["month"]:
        return None
    try:
        return date(year, int(match["month"]), int(match["day"])).isoformat()
    except ValueError:
        return None

def clean(text: str) -> str:
    """normalize unicode, dashes, remove whitespace."""
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"[‐-―−]", "-", text)
    return re.sub(r"[ \t]+", " ", text)

# Compression from https://pypdf.readthedocs.io/en/latest/user/file-size.html
QUALITY = 60

def compress(src: Path, dst: Path, max_mb: float) -> Path:
    limit = int(max_mb * 1024 * 1024)
    if src.stat().st_size <= limit:
        shutil.copyfile(src, dst)  # already small enough; don't lose quality
        return dst

    writer = PdfWriter(clone_from=src)
    for page in writer.pages:
        for img in page.images:                        # scans: re-save images smaller
            img.replace(img.image, quality=QUALITY)
        page.compress_content_streams()                # text/drawings: lossless
    writer.compress_identical_objects()
    with open(dst, "wb") as f:
        writer.write(f)

    if dst.stat().st_size > limit:
        dst.unlink()  # don't leave a too-big file where the email attachment is read from
        raise PdfError(f"still over {max_mb} MB after compression; export a smaller scan")
    return dst
