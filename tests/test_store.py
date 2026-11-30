from app import store


def test_save_load_and_list_sorted_by_due_date(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "DATA_DIR", tmp_path)  # never touch the real data/
    for hw_id in ["2026-12-14", "2026-11-30", "2026-12-02"]:
        store.save_record({"id": hw_id, "status": "pending"})

    assert store.load("2026-12-02") == {"id": "2026-12-02", "status": "pending"}
    assert store.load("2026-01-01") is None
    assert [r["id"] for r in store.get_all_records()] == ["2026-11-30", "2026-12-02", "2026-12-14"]
    assert (tmp_path / "assignments" / "HW_2026-12-02.json").exists()
    assert not list(tmp_path.rglob("*.tmp"))
