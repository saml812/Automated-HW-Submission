from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter

from app import pdfs

DUMMY = Path(__file__).parent.parent / "samples" / "test_homework.pdf"  # 20 MB, 1 text page

# Schedule parsing 
def test_schedule_skips_rules_and_keeps_undated_rows():
    text = """Math 250 Homework Problems Thru Monday December 14th
1. The Final Exam will be on Wed. December 16th, 11:30am-1:30pm
Problems Due Date
Double Integrals over More General Regions: 1,3,4,5,6,7,9,11 Wed. 12/2
Changing Variables in Subsets of R^2: 2,3,4,5
"""
    assert pdfs.get_schedule_rows(text, 2026) == [
        {"topic": "Double Integrals over More General Regions",
         "problems": "1, 3, 4, 5, 6, 7, 9, 11", "due_date": "2026-12-02"},
        {"topic": "Changing Variables in Subsets of R^2", "problems": "2, 3, 4, 5", "due_date": None},
    ]

@pytest.mark.parametrize("line, expected", [
    # Real rows: letter parts, "Tues.", no dot, space before the colon, spaces after commas.
    ("Partial Derivatives: 1ab,2a,4,5,6ac,7,9,12 Mon. 10/5",
     ("Partial Derivatives", "1ab, 2a, 4, 5, 6ac, 7, 9, 12", "2026-10-05")),
    ("Curves in R 2 and R 3: 1,2acd,3,4 Tues. 10/13",
     ("Curves in R 2 and R 3", "1, 2acd, 3, 4", "2026-10-13")),
    ("Cylindrical and Spherical Coordinates: 1a,2b,3b,4b Mon 9/28",
     ("Cylindrical and Spherical Coordinates", "1a, 2b, 3b, 4b", "2026-09-28")),
    ("Graphing Functions of 2 Variables in R 3 : 1,2,3 Mon 9/28",
     ("Graphing Functions of 2 Variables in R 3", "1, 2, 3", "2026-09-28")),
    ("Newton’s 2nd Law and Circular Motion: 1, 2bc,3,4,6 Mon. 11/16",
     ("Newton’s 2nd Law and Circular Motion", "1, 2bc, 3, 4, 6", "2026-11-16")),
    # Problems: an impossible date and a line that doesn't parse are kept, with no date.
    ("Triple Integrals: 2,3 Mon. 2/30", ("Triple Integrals", "2, 3", None)),
    ("Line Integrals 1,2,3 Mon. 12/7", ("Line Integrals 1,2,3 Mon. 12/7", "", None)),
])
def test_row_formats(line, expected):
    (row,) = pdfs.get_schedule_rows(f"Problems Due Date\n{line}", 2026)
    assert (row["topic"], row["problems"], row["due_date"]) == expected

# Validation 
def test_is_valid_pdf(tmp_path):
    assert pdfs.is_valid_pdf(DUMMY)

    fake = tmp_path / "fake.pdf"
    fake.write_bytes(b"PK\x03\x04 a zip")
    assert not pdfs.is_valid_pdf(fake)

    locked = tmp_path / "locked.pdf"          # needs a password to open
    writer = PdfWriter(clone_from=DUMMY)
    writer.encrypt("secret")
    writer.write(locked)
    assert not pdfs.is_valid_pdf(locked)

    edit_locked = tmp_path / "edit_locked.pdf"  # locked only against editing: opens fine
    writer = PdfWriter(clone_from=DUMMY)
    writer.encrypt(user_password="", owner_password="owner")
    writer.write(edit_locked)
    assert pdfs.is_valid_pdf(edit_locked)

# Compression 
def test_compress_shrinks_and_keeps_the_page(tmp_path):
    out = pdfs.compress(DUMMY, tmp_path / "out.pdf", 3.0)
    assert out.stat().st_size < 0.01 * 2**20
    (page,) = PdfReader(out).pages
    assert "Dummy PDF" in page.extract_text()

def test_compress_refuses_when_still_too_big(tmp_path):
    out = tmp_path / "out.pdf"
    with pytest.raises(pdfs.PdfError, match="still over 0.0001 MB"):
        pdfs.compress(DUMMY, out, 0.0001)
    assert not out.exists()  # no too-big file left behind to be emailed

def test_compress_copies_file_already_under_limit(tmp_path):
    out = pdfs.compress(DUMMY, tmp_path / "out.pdf", 25.0)
    assert out.read_bytes() == DUMMY.read_bytes()
