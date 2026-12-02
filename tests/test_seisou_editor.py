import pytest
import yaml

from seisou import editor
from seisou.config import ConfigError

BASE = {
    "calendar": {"ids": ["x"]},
    "properties": [
        {"name": "物件A", "aliases": ["A邸"], "price": 100, "wage": 50, "cleaner": ""},
        {"name": "物件B", "aliases": [], "price": 200, "wage": 0, "cleaner": ""},
    ],
    "groups": {"まとめ": ["物件A", "物件B"]},
}


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    path = tmp_path / "seisou.yml"
    path.write_text(yaml.safe_dump(BASE, allow_unicode=True), encoding="utf-8")
    monkeypatch.delenv("SEISOU_CONFIG_YAML", raising=False)
    monkeypatch.setenv("SEISOU_CONFIG", str(path))
    monkeypatch.setattr(editor, "BACKUP_DIR", tmp_path / "backups")
    return lambda: yaml.safe_load(path.read_text(encoding="utf-8"))


def test_add_update_delete(cfg, tmp_path):
    editor.add_property("物件C", "８,０００円", "", "C邸、シー")
    assert cfg()["properties"][-1] == {"name": "物件C", "aliases": ["C邸", "シー"], "price": 8000, "wage": 0, "cleaner": ""}
    editor.update_property("物件A", "150", "60", "")
    assert cfg()["properties"][0]["price"] == 150 and cfg()["properties"][0]["aliases"] == []
    editor.delete_property("物件B")
    assert [p["name"] for p in cfg()["properties"]] == ["物件A", "物件C"]
    assert cfg()["groups"] == {"まとめ": ["物件A"]}
    assert len(list((tmp_path / "backups").iterdir())) == 3


@pytest.mark.parametrize("call", [
    lambda: editor.add_property("物件A", "1", "1"),
    lambda: editor.add_property("A邸", "1", "1"),
    lambda: editor.add_property("新", "-5", "1"),
    lambda: editor.add_property("新", "9999999", "1"),
    lambda: editor.add_property("  ", "1", "1"),
    lambda: editor.update_property("物件B", "1", "1", "A邸"),
    lambda: editor.delete_property("ない"),
])
def test_bad_input_changes_nothing(cfg, call):
    before = cfg()
    with pytest.raises(ConfigError):
        call()
    assert cfg() == before
