"""このPCの中だけでレシートを読む処理を確かめる（部品は見本。レシートは架空）。"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import local_receipt as lr

CATEGORIES = ["仕入・消耗品費", "旅費交通費", "その他経費"]
MIXED = {
    "ok": True, "date": "2026-12-28", "time": "10:05", "store": "見本商店", "branch": "本町店", "total": 1000,
    "records": [
        {"purpose": "個人", "kind": "食費", "amount": 300, "note": "牛乳"},
        {"purpose": "仕事", "kind": "仕入・消耗品費", "amount": 500, "note": "封筒"},
        {"purpose": "要確認", "kind": "その他", "amount": 200, "note": "ナゾノモノ"},
    ],
    "reasons": ["個人用か仕事用かを、決められません"],
}


def program(tmp_path, output, log=None):
    """決まった答えを返す、見本の部品。"""
    path = tmp_path / "space-kakeibo"
    path.write_text(
        f"#!{sys.executable}\nimport os, sys\n"
        f"open({str(tmp_path / 'log')!r}, 'w').write(sys.argv[1] + '\\n' + sys.argv[2] + '\\n' + str(os.path.getsize(sys.argv[2])) + '\\n' + os.environ['KAKEIBO_MODELS'])\n"
        f"sys.stdout.buffer.write({output!r}.encode('utf-8'))\n", encoding="utf-8")
    path.chmod(0o755)
    return {"program": str(path), "models": "/models", "timeout_seconds": 20}


def test_mixed_receipt_is_split_and_unknown_part_is_reported():
    got = lr.to_bot(MIXED, CATEGORIES)
    assert [(r["purpose"], r["amount"], r["category"]) for r in got["records"]] == [
        ("個人", 300, "その他経費"), ("仕事", 500, "仕入・消耗品費"), ("個人", 200, "その他経費")]
    assert sum(r["amount"] for r in got["records"]) == MIXED["total"]
    assert got["records"][0]["note"] == "食費：牛乳"
    assert got["name"] == "見本商店 本町店"
    assert len(got["warnings"]) == 1 and "¥200" in got["warnings"][0]


def test_total_that_cannot_be_read_goes_to_manual_input():
    assert lr.to_bot({**MIXED, "total": None, "records": []}, CATEGORIES) is None


def test_missing_date_is_asked_by_the_bot():
    assert lr.to_bot({**MIXED, "date": None}, CATEGORIES)["date"] == "unknown"


def test_empty_program_means_disabled():
    assert not lr.enabled({"program": "", "models": ""})
    assert lr.enabled({"program": "C:/kakeibo/space-kakeibo.exe"})


@pytest.mark.skipif(sys.platform == "win32", reason="見本の部品は、Windowsでは動かせない")
def test_program_gets_the_photo_and_the_photo_is_removed(tmp_path):
    got = lr.read(program(tmp_path, json.dumps(MIXED, ensure_ascii=False)), b"photo", "image/png", CATEGORIES)
    command, photo, size, models = (tmp_path / "log").read_text().split("\n")
    assert (command, size, models) == ("scan", "5", "/models") and photo.endswith(".png")
    assert not Path(photo).exists()
    assert got["date"] == "2026-12-28"


@pytest.mark.skipif(sys.platform == "win32", reason="見本の部品は、Windowsでは動かせない")
@pytest.mark.parametrize("output", ["", "こわれた返事", '{"ok": false, "error": "写真を開けません"}'])
def test_failures_raise_instead_of_guessing(tmp_path, output):
    with pytest.raises(lr.ReadError):
        lr.read(program(tmp_path, output), b"photo", "image/jpeg", CATEGORIES)


def test_missing_program_raises():
    with pytest.raises(lr.ReadError):
        lr.read({"program": "/nowhere/space-kakeibo"}, b"photo", "image/jpeg", CATEGORIES)
