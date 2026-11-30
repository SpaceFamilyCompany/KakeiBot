from datetime import date

import pytest

from seisou import config, ledger, render

YAML = """
issuer: {name: テスト清掃, address: 東京都テスト区1-1, tel: 090-0000-0000,
         registration_number: T1234567890123, bank: テスト銀行 本店 普通 1234567}
client: {name: 株式会社親会社, suffix: 御中, payment_due: next_month_end, invoice_prefix: INV}
tax: {mode: exclusive, rate: 10}
calendar: {ids: [cal1], skip_keywords: [キャンセル]}
properties:
  - {name: 物件A, aliases: [A邸], price: 8000, wage: 5000, cleaner: 田中}
  - {name: 物件AB, price: 12000, wage: 7000, cleaner: 田中}
  - {name: 物件C, price: 10000, wage: 6000, cleaner: 佐藤}
  - {name: 物件D, price: 9000, wage: 5500}
groups: {まとめ1: [物件A, 物件C]}
cleaners:
  田中: {full_name: 田中 太郎, withholding: true}
payslip: {title: 支払明細書, pay_day: 翌月25日}
"""

TODAY = date(2026, 12, 1)


@pytest.fixture
def cfg():
    return config.parse(YAML)


def ev(d, t, desc=""):
    return {"day": date(2026, 11, d), "title": t, "description": desc}


@pytest.fixture
def mj(cfg):
    events = [
        ev(1, "物件A 清掃"),
        ev(2, "ａ邸"),                                  # 全角・小文字でも当たる
        ev(3, "物件AB"),                                # 長く一致した物件AB を採る
        ev(4, "物件C"),
        ev(5, "物件C"),
        ev(6, "物件A キャンセル"),                      # 除外
        ev(7, "打ち合わせ"),                            # 物件名なし
        ev(9, "物件D"),
        {"day": date(2026, 10, 31), "title": "物件A", "description": ""},  # 他の月
    ]
    return ledger.build_jobs(events, 2026, 11, cfg)


def props(cfg, *names):
    return [cfg.property_by_name(n) for n in names]


def test_jobs(mj):
    assert [(j.day.day, j.prop.name) for j in mj.jobs] == [
        (1, "物件A"), (2, "物件A"), (3, "物件AB"), (4, "物件C"), (5, "物件C"), (9, "物件D")]
    assert {s.reason for s in mj.skipped} == {"除外キーワード", "物件名が見つからない"}


def test_statement_combined(mj, cfg):
    doc = ledger.build_statement(mj, cfg, props(cfg, "物件A", "物件C"), "まとめ1", TODAY)
    assert doc.rows == [
        ["物件A 清掃\n11/1(日)・11/2(月)", "2回", "¥8,000", "¥16,000"],
        ["物件C 清掃\n11/4(水)・11/5(木)", "2回", "¥10,000", "¥20,000"],
    ]
    assert doc.total == (8000 * 2 + 10000 * 2) * 110 // 100
    assert any("打ち合わせ" in w for w in doc.warnings)
    assert not any("キャンセル" in w for w in doc.warnings)


def test_invoice(mj, cfg):
    doc = ledger.build_invoice(mj, cfg, TODAY)
    assert doc.number == "INV-202611"
    assert doc.rows[0] == ["物件A 清掃\n11/1(日)・11/2(月)", "2回", "¥8,000", "¥16,000"]
    assert [c.name for c in doc.columns] == ["品目", "数量", "単価", "金額"]
    assert doc.total == (16000 + 12000 + 20000 + 9000) * 110 // 100
    assert ("お支払期限", "2026年12月31日") in doc.info   # 11月分 → 翌月末


@pytest.mark.parametrize("mode,amount,expect", [
    ("exclusive", 10001, (10001, 1000, 11001)),
    ("inclusive", 11001, (10001, 1000, 11001)),
    ("none", 5000, (5000, 0, 5000)),
])
def test_tax(mode, amount, expect):
    assert ledger.calc_tax(amount, mode, 10) == expect


def test_payslip_by_properties(mj, cfg):
    doc = ledger.build_payslip(mj, cfg, props(cfg, "物件A", "物件AB"), "物件A・物件AB", TODAY)
    assert doc.recipient == "田中 太郎"                 # 2物件とも田中さん担当
    assert doc.rows == [
        ["物件A 清掃\n11/1(日)・11/2(月)", "2回", "¥5,000", "¥10,000"],
        ["物件AB 清掃\n11/3(火)", "1回", "¥7,000", "¥7,000"],
    ]
    gross = 17000
    assert doc.total == gross - gross * 1021 // 10000  # 田中さんは源泉徴収あり


def test_payslip_mixed_cleaners_blank_name(mj, cfg):
    doc = ledger.build_payslip(mj, cfg, props(cfg, "物件A", "物件C"), "物件A・物件C", TODAY)
    assert doc.recipient.strip("　") == ""
    assert doc.total == 5000 * 2 + 6000 * 2             # 源泉徴収なし
    assert any("宛名が決まりません" in w for w in doc.warnings)


def test_payslip_sets(mj, cfg):
    sets = ledger.payslip_sets(mj, cfg)
    assert [([p.name for p in ps], label) for ps, label in sets] == [
        (["物件A", "物件AB"], "田中"), (["物件C"], "佐藤"), (["物件D"], "担当未設定")]


# ── Discord の頼み方 ──────────────────────────

def req(cfg, text):
    r = ledger.parse_request(text, cfg, TODAY)
    if r is None:
        return None
    return (r.kind, r.year, r.month,
            [([p.name for p in ps], label) for ps, label in r.targets], r.unknown)


@pytest.mark.parametrize("text,expect", [
    ("物件Aと物件Cの合計の明細書出して",
     ("statement", 2026, 11, [(["物件A", "物件C"], "物件A・物件C")], "")),
    ("物件 A と 物件C 合計の明細書出して",                         # 空白入りでも読む
     ("statement", 2026, 11, [(["物件A", "物件C"], "物件A・物件C")], "")),
    ("10月の物件ABの明細",
     ("statement", 2026, 10, [(["物件AB"], "物件AB")], "")),
    ("物件C＋物件Aの支払明細を作って",                           # 並びは設定ファイル順
     ("payslip", 2026, 11, [(["物件A", "物件C"], "物件C・物件A")], "")),
    ("田中さんの支払明細 2026年10月分",
     ("payslip", 2026, 10, [(["物件A", "物件AB"], "田中 担当分")], "")),
    ("支払明細 全員分", ("payslip", 2026, 11, [], "")),
    ("まとめ1の明細", ("statement", 2026, 11, [(["物件A", "物件C"], "まとめ1")], "")),
    ("今月の明細 全部", ("statement", 2026, 12, [(["物件A", "物件AB", "物件C", "物件D"], "全物件")], "")),
    ("請求書 11月", ("invoice", 2026, 11, [(["物件A", "物件AB", "物件C", "物件D"], "全物件")], "")),
])
def test_parse_request(cfg, text, expect):
    assert req(cfg, text) == expect


def test_parse_request_unknown_name(cfg):
    assert req(cfg, "物件Zと物件Aの明細")[4] == "物件z"


@pytest.mark.parametrize("text", ["給料15万入った", "先月の食費いくら？", "請求きた 5000円"])
def test_parse_request_ignores_kakeibo(cfg, text):
    assert req(cfg, text) is None


def test_parse_request_january(cfg):
    r = ledger.parse_request("12月の明細", cfg, date(2027, 1, 5))
    assert (r.year, r.month) == (2026, 12)
    r = ledger.parse_request("明細", cfg, date(2027, 1, 5))
    assert (r.year, r.month) == (2026, 12)


# ── 特殊作業 ─────────────────────────────────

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

    slip = ledger.build_payslip(mj, cfg, props(cfg, "物件A"), "物件A", TODAY)
    assert ["物件A ルームクリーニング\n11/20(金)", "1回", "¥9,000", "¥9,000"] in slip.rows
    assert any("エアコン洗浄" in w and "賃金が書いていない" in w for w in slip.warnings)


# ── 設定と書き出し ───────────────────────────

def test_config_errors():
    with pytest.raises(config.ConfigError):
        config.parse("properties: []\ncalendar: {ids: [x]}")
    with pytest.raises(config.ConfigError):
        config.parse(YAML.replace("[物件A, 物件C]", "[物件A, 物件Q]"))
    with pytest.raises(config.ConfigError):
        config.parse(YAML.replace("price: 8000", "price: 八千"))


def test_many_dates_wrap(cfg):
    mj = ledger.build_jobs([ev(d, "物件A") for d in range(1, 31)], 2026, 11, cfg)
    doc = ledger.build_invoice(mj, cfg, TODAY)
    assert doc.rows[0][1] == "30回"
    assert render.to_png(doc)[:4] == b"\x89PNG"
    assert render.to_pdf(doc)[:4] == b"%PDF"


def test_render_all(mj, cfg):
    docs = [ledger.build_statement(mj, cfg, list(cfg.properties), "全物件", TODAY),
            ledger.build_invoice(mj, cfg, TODAY),
            ledger.build_payslip(mj, cfg, props(cfg, "物件A", "物件AB"), "田中 担当分", TODAY),
            ledger.build_payslip(mj, cfg, props(cfg, "物件A", "物件C"), "物件A・物件C", TODAY)]
    for d in docs:
        assert render.to_pdf(d)[:4] == b"%PDF"
        assert render.to_xlsx(d)[:2] == b"PK"
        assert render.to_png(d)[:4] == b"\x89PNG"


def test_example_config_loads():
    from pathlib import Path
    config.parse((Path(__file__).parent.parent / "seisou.example.yml").read_text(encoding="utf-8"))


def test_numeric_alias_not_inside_amount():
    cfg = config.parse(YAML.replace("name: 物件D,", "name: CASA01, aliases: [\"01\"],"))
    mj = ledger.build_jobs([ev(1, "物件A エアコン 10100"), ev(2, "01"), ev(3, "CASA 01 2回目"),
                            ev(4, "01 窓 10100")], 2026, 11, cfg)
    assert [(j.prop.name, j.work, j.price) for j in mj.jobs] == [
        ("物件A", "エアコン", 10100), ("CASA01", "清掃", 9000), ("CASA01", "清掃", 9000),
        ("CASA01", "窓", 10100)]
