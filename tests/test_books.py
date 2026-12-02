import books

CATS = ["旅費交通費", "その他経費"]


def test_check_receipt_items():
    items, warnings = books.check_receipt_items(
        [{"amount": "¥1,234円", "category": "旅費交通費"}, {"amount": 5, "category": "なぞ"}], CATS)
    assert [i["amount"] for i in items] == [1234, 5] and items[1]["category"] == "その他経費" and warnings
    for bad in ([{"amount": "不明"}], [{"amount": 0}], [{"amount": 9090907903}], []):
        assert books.check_receipt_items(bad, CATS)[0] is None


def record(stamp, amount=100, name="a.jpg"):
    return {"id": f"20260101_{stamp}_{name}", "date": "2026-01-01", "amount": amount, "purpose": "個人"}


def test_find_duplicate_groups():
    auto, manual = books.find_duplicate_groups([record("1059590000"), record("1100200000")])
    assert len(auto) == 1 and not manual
    auto, manual = books.find_duplicate_groups([record("1000000000"), record("1200000000")])
    assert not auto and len(manual) == 1
    auto, manual = books.find_duplicate_groups([record("1000000000"), record("1000010000", amount=200)])
    assert not auto and len(manual) == 1
    assert books.find_duplicate_groups([record("1", name="manual0"), record("2", name="manual0")]) == ([], [])


def test_year_summary_and_lock(tmp_path):
    text = books.year_summary(2026, {1: [{"type": "支出", "amount": 100}], 2: [{"type": "収入", "amount": 300}]})
    assert "差額：¥200" in text and "1月" in text
    assert "まだありません" in books.year_summary(2026, {})
    assert books.acquire_single_instance_lock(tmp_path / "x.lock")
    assert not books.acquire_single_instance_lock(tmp_path / "x.lock")
