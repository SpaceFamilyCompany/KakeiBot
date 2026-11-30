from datetime import date

import pytest

from seisou import config, ledger, render

YAML = """
issuer: {name: テスト清掃, address: 東京都テスト区1-1, tel: 090-0000-0000,
         registration_number: T1234567890123, bank: テスト銀行 本店 普通 1234567}
client: {name: 株式会社親会社, suffix: 御中, payment_due: next_month_end, invoice_prefix: INV}
tax: {mode: exclusive, rate: 10}
calendar: {ids: [cal1], skip_keywords: [キャンセル], cleaner_label: 担当}
properties:
  - {name: 物件A, aliases: [A邸], price: 8000, wage: 5000, cleaner: 田中}
  - {name: 物件AB, price: 12000, wage: 7000, cleaner: 佐藤}
  - {name: 物件C, price: 10000, wage: 6000}
groups: {まとめ1: [物件A, 物件C]}
cleaners:
  田中: {full_name: 田中 太郎, withholding: true}
payslip: {title: 賃金明細書, pay_day: 翌月25日}
"""

TODAY = date(2026, 12, 1)


@pytest.fixture
def cfg():
    return config.parse(YAML)


@pytest.fixture
def mj(cfg):
    ev = lambda d, t, desc="": {"day": date(2026, 11, d), "title": t, "description": desc}
    events = [
        ev(1, "物件A 清掃"),
        ev(2, "ａ邸"),                                  # 全角・小文字でも当たる
        ev(3, "物件AB"),                                # 長く一致した物件AB を採る
        ev(4, "物件C", "担当：佐藤、鈴木"),             # 2人で入った回
        ev(5, "物件C"),                                 # 既定の担当者なし
        ev(6, "物件A キャンセル"),                      # 除外
        ev(7, "打ち合わせ"),                            # 物件名なし
        {"day": date(2026, 10, 31), "title": "物件A", "description": ""},  # 他の月
    ]
    return ledger.build_jobs(events, 2026, 11, cfg)


def test_jobs(mj):
    assert [(j.day.day, j.prop.name) for j in mj.jobs] == [
        (1, "物件A"), (2, "物件A"), (3, "物件AB"), (4, "物件C"), (5, "物件C")]
    assert mj.jobs[3].cleaners == ["佐藤", "鈴木"]
    assert mj.jobs[0].cleaners == ["田中"]
    assert mj.jobs[4].cleaners == []
    assert {s.reason for s in mj.skipped} == {"除外キーワード", "物件名が見つからない"}


def test_description_html(cfg):
    assert ledger._cleaners_from_description("メモ<br>担当: 田中 / 佐藤<br>鍵あり", "担当") == ["田中", "佐藤"]


def test_statement_group(mj, cfg):
    doc = ledger.build_statement(mj, cfg, ["まとめ1"], TODAY)
    assert doc.rows == [
        ["物件A 清掃\n11/1(日)・11/2(月)", "2回", "¥8,000", "¥16,000"],
        ["物件C 清掃\n11/4(水)・11/5(木)", "2回", "¥10,000", "¥20,000"],
    ]
    assert doc.total == (8000 * 2 + 10000 * 2) * 110 // 100
    assert any("打ち合わせ" in w for w in doc.warnings)
    assert not any("キャンセル" in w for w in doc.warnings)


def test_statement_adhoc_and_unknown(mj, cfg):
    doc = ledger.build_statement(mj, cfg, ["物件AB", "物件C"], TODAY)
    assert doc.lead.startswith("対象：物件AB・物件C")
    with pytest.raises(ValueError):
        ledger.build_statement(mj, cfg, ["物件Z"], TODAY)


def test_invoice(mj, cfg):
    doc = ledger.build_invoice(mj, cfg, TODAY)
    assert doc.number == "INV-202611"
    assert doc.rows[0] == ["物件A 清掃\n11/1(日)・11/2(月)", "2回", "¥8,000", "¥16,000"]
    assert [c.name for c in doc.columns] == ["品目", "数量", "単価", "金額"]
    assert doc.total == 48000 * 110 // 100
    assert ("お支払期限", "2027年1月31日") in doc.info


@pytest.mark.parametrize("mode,amount,expect", [
    ("exclusive", 10001, (10001, 1000, 11001)),
    ("inclusive", 11001, (10001, 1000, 11001)),
    ("none", 5000, (5000, 0, 5000)),
])
def test_tax(mode, amount, expect):
    assert ledger.calc_tax(amount, mode, 10) == expect


def test_payslips(mj, cfg):
    assert ledger.cleaners_in(mj) == ["田中", "佐藤", "鈴木"]
    tanaka = ledger.build_payslip(mj, cfg, "田中", TODAY)
    assert tanaka.recipient == "田中 太郎"
    assert tanaka.total == 10000 - 10000 * 1021 // 10000
    sato = ledger.build_payslip(mj, cfg, "佐藤", TODAY)
    assert sato.total == 7000 + 6000
    assert any("担当者が決まっていない" in w for w in sato.warnings)


@pytest.mark.parametrize("words,expect", [
    ([], (2026, 11, [])),
    (["今月", "物件A"], (2026, 12, ["物件A"])),
    (["11月"], (2026, 11, [])),
    (["１２月"], (2026, 12, [])),
    (["1月分"], (2026, 1, [])),
    (["2025/3"], (2025, 3, [])),
    (["2025年3月", "田中"], (2025, 3, ["田中"])),
    (["先々月"], (2026, 10, [])),
])
def test_parse_month(words, expect):
    assert ledger.parse_month(words, TODAY) == expect


def test_parse_month_january():
    assert ledger.parse_month(["先月"], date(2027, 1, 5))[:2] == (2026, 12)
    assert ledger.parse_month(["12月"], date(2027, 1, 5))[:2] == (2026, 12)


def test_config_errors():
    with pytest.raises(config.ConfigError):
        config.parse("properties: []\ncalendar: {ids: [x]}")
    with pytest.raises(config.ConfigError):
        config.parse(YAML.replace("[物件A, 物件C]", "[物件A, 物件Q]"))
    with pytest.raises(config.ConfigError):
        config.parse(YAML.replace("price: 8000", "price: 八千"))


def test_many_dates_wrap(cfg):
    events = [{"day": date(2026, 11, d), "title": "物件A", "description": ""} for d in range(1, 31)]
    mj = ledger.build_jobs(events, 2026, 11, cfg)
    doc = ledger.build_invoice(mj, cfg, TODAY)
    assert doc.rows[0][1] == "30回"
    assert render.to_png(doc)[:4] == b"\x89PNG"
    assert render.to_pdf(doc)[:4] == b"%PDF"


def test_render_all(mj, cfg):
    docs = [ledger.build_statement(mj, cfg, [], TODAY), ledger.build_invoice(mj, cfg, TODAY),
            ledger.build_payslip(mj, cfg, "田中", TODAY),
            ledger.build_payslip(mj, cfg, "誰もいない", TODAY)]
    for d in docs:
        assert render.to_pdf(d)[:4] == b"%PDF"
        assert render.to_xlsx(d)[:2] == b"PK"
        assert render.to_png(d)[:4] == b"\x89PNG"


def test_example_config_loads():
    from pathlib import Path
    config.parse((Path(__file__).parent.parent / "seisou.example.yml").read_text(encoding="utf-8"))


@pytest.mark.parametrize("title,expect", [
    ("物件A", ("清掃", None)),
    ("物件A 清掃", ("清掃", None)),
    ("物件A ルームクリーニング 15000", ("ルームクリーニング", 15000)),
    ("物件A　ルームクリーニング　１５,０００円", ("ルームクリーニング", 15000)),
    ("A邸 エアコン洗浄 ¥12,000", ("エアコン洗浄", 12000)),
    ("物件A 窓拭き 1.5万", ("窓拭き", 15000)),
    ("物件A 8000", ("清掃", 8000)),
])
def test_split_work(cfg, title, expect):
    assert ledger.split_work(title, cfg.property_by_name("物件A")) == expect


def test_property_digits_not_amount():
    cfg = config.parse(YAML.replace("物件C", "コーポ101"))
    assert ledger.split_work("コーポ101 清掃", cfg.property_by_name("コーポ101")) == ("清掃", None)


def test_special_work_rows(cfg):
    ev = lambda d, t, desc="": {"day": date(2026, 11, d), "title": t, "description": desc}
    mj = ledger.build_jobs([
        ev(1, "物件A"), ev(8, "物件A"),
        ev(20, "物件A ルームクリーニング 15000", "賃金: 9000"),
        ev(3, "物件A エアコン洗浄 12000"),            # 賃金なし → 通常の賃金で要確認
    ], 2026, 11, cfg)
    doc = ledger.build_invoice(mj, cfg, TODAY)
    assert [r[0] for r in doc.rows] == [
        "物件A 清掃\n11/1(日)・11/8(日)",
        "物件A エアコン洗浄\n11/3(火)",
        "物件A ルームクリーニング\n11/20(金)",
    ]
    assert doc.rows[2][2:] == ["¥15,000", "¥15,000"]
    assert doc.total == (16000 + 12000 + 15000) * 110 // 100

    slip = ledger.build_payslip(mj, cfg, "田中", TODAY)
    assert ["11/20(金)", "物件A ルームクリーニング", "¥9,000"] in slip.rows
    assert sum(int(r[2][1:].replace(",", "")) for r in slip.rows) == 5000 * 3 + 9000
    assert any("エアコン洗浄" in w and "賃金が書いていない" in w for w in slip.warnings)
