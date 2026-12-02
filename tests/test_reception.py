"""受付のツール定義と、AIの返事の扱いを確かめる（通信はしない）。"""

import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import reception


def objects(schema):
    if schema.get("type") == "object":
        yield schema
        for child in schema["properties"].values():
            yield from objects(child)
    elif schema.get("type") == "array":
        yield from objects(schema["items"])


def test_tools_are_strict_and_unique():
    names = [t["name"] for t in reception.TOOLS]
    assert len(names) == len(set(names)) <= 20
    assert reception.CONFIRM_ACTIONS <= set(names)
    for tool in reception.TOOLS:
        assert tool["strict"] is True
        for schema in objects(tool["input_schema"]):
            assert schema["additionalProperties"] is False
            assert schema["required"] == list(schema["properties"])


def client(content, stop_reason="tool_use"):
    sent = {}

    def create(**kwargs):
        sent.update(kwargs)
        return NS(content=content, stop_reason=stop_reason, usage=NS(input_tokens=1, output_tokens=1))

    fake = NS(messages=NS(create=create))
    fake.with_options = lambda **kwargs: fake
    return fake, sent


def decide(fake, **kwargs):
    return reception.decide(fake, "model", "こんにちは", datetime(2026, 12, 1), ["その他経費"], **kwargs)


def test_tool_is_read_by_type_not_position():
    fake, sent = client([NS(type="thinking"), NS(type="tool_use", name="show", input={"year": 2026, "month": 12})])
    assert decide(fake, recent=[("前の文", "前の返事")], pending="確認待ち") == {
        "intent": "show", "year": 2026, "month": 12}
    assert sent["tool_choice"] == {"type": "any", "disable_parallel_tool_use": True}
    assert "前の返事" in sent["messages"][0]["content"] and "確認待ち" in sent["messages"][0]["content"]


@pytest.mark.parametrize("content, reason", [
    ([NS(type="text", text="記録しました")], "end_turn"),
    ([NS(type="tool_use", name="expense", input={})], "max_tokens"),
    ([], "refusal"),
])
def test_incomplete_answer_is_never_used(content, reason):
    with pytest.raises(reception.ReceptionError):
        decide(client(content, reason)[0])


def test_cleaning_request_text():
    base = {"year": 2026, "month": 10, "target": "物件A", "document": "明細"}
    assert reception.cleaning_request(base) == "2026年10月の物件Aの明細"
    assert reception.cleaning_request({**base, "target": "", "document": "請求書"}) == "2026年10月の請求書"


def test_system_prompt_has_hints_and_inference_rules():
    text = reception.build_system(datetime(2026, 12, 2), ["その他経費"], None, ["CASA01", "Reef Stay"])
    assert "CASA01、Reef Stay" in text and "推測" in text and "calendar_count" in text
    assert "なし" in reception.build_system(datetime(2026, 12, 2), ["その他経費"], None).splitlines()[-1]


def test_inference_rules_and_combined_statement_request():
    text = reception.build_system(datetime(2026, 12, 2), ["その他経費"], None, ["明華", "睦月"])
    assert "銘菓" in text and "search を選ばず" in text and "target に物件名をすべて" in text
    from datetime import date
    from seisou import config, ledger
    cfg = config.parse("properties:\n" + "".join(f"  - {{name: {n}, price: 1, wage: 1}}\n" for n in ("明華", "睦月", "椿"))
                       + "calendar: {ids: [x]}\n")
    req = ledger.parse_request(reception.cleaning_request(
        {"year": 2026, "month": 11, "target": "明華と睦月", "document": "明細"}), cfg, date(2026, 12, 2))
    assert req.unknown == "" and len(req.targets) == 1
    assert [p.name for p in req.targets[0][0]] == ["明華", "睦月"] and (req.year, req.month) == (2026, 11)


def test_cleaning_request_for_period_summary():
    base = {"year": 2026, "month": 1, "month_to": 10, "target": "", "document": "集計"}
    assert reception.cleaning_request(base) == "2026年1〜10月の集計"
    assert reception.cleaning_request({**base, "target": "物件A"}) == "2026年1〜10月の物件Aの集計"


def test_cleaning_tool_has_summary_and_month_to():
    tool = next(t for t in reception.TOOLS if t["name"] == "cleaning")
    props = tool["input_schema"]["properties"]
    assert "集計" in props["document"]["enum"] and "month_to" in props
    assert "month_to" in tool["input_schema"]["required"]
