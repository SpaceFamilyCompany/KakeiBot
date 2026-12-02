from datetime import date

from seisou import config as cfgmod
from seisou import summary

CFG = """
calendar: {ids: [x]}
tax: {mode: inclusive, rate: 10}
properties:
  - {name: 物件A, price: 1000, wage: 0}
  - {name: 物件B, price: 500, wage: 0}
"""


def event(month, day, title):
    return {"day": date(2026, month, day), "title": title, "description": ""}


EVENTS = [event(1, 5, "物件A"), event(1, 6, "物件B"), event(2, 1, "物件A"),
          event(2, 2, "打ち合わせ"), event(3, 1, "物件A")]


def test_aggregate_by_month_and_property():
    cfg = cfgmod.parse(CFG)
    totals = summary.aggregate(EVENTS, cfg, 2026, 1, 2)
    assert (totals.count, totals.amount, totals.unchecked) == (3, 2500, 1)
    assert totals.per_month == {1: (2, 1500), 2: (1, 1000)}
    assert totals.per_prop == {"物件A": (2, 2000), "物件B": (1, 500)}
    assert totals.month_props[1] == {"物件A": (1, 1000), "物件B": (1, 500)}


def test_aggregate_only_wanted_and_document():
    cfg = cfgmod.parse(CFG)
    wanted = [cfg.property_by_name("物件B")]
    totals = summary.aggregate(EVENTS, cfg, 2026, 1, 12, wanted)
    assert (totals.count, totals.amount) == (1, 500)
    doc = summary.document(cfg, date(2026, 12, 3), 2026, 1, 12, "物件B", totals, wanted, "f")
    assert doc.total == 500 and doc.rows == [["物件B", "1", "¥500", "¥500"]]
