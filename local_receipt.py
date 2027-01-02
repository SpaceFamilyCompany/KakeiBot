"""レシートを、このPCの中だけで読む（画像も文字も、外部サービスに送らない）。

読み取りと仕分けは、Rustの部品（space-kakeibo）に任せる。文字の読み取りには、国立国会図書館の
NDLOCR-Lite（https://github.com/ndl-lab/ndlocr-lite）の学習済みモデル（CC BY 4.0）を使っている。
"""

import json
import os
import subprocess
import tempfile
from pathlib import Path

ASK = "要確認"


class ReadError(Exception):
    """部品が無い、写真を開けないなど。呼び出し側は、手入力に切り替える。"""


def enabled(conf: dict) -> bool:
    return bool(str(conf.get("program") or "").strip())


def scan(conf: dict, image: bytes, media_type: str) -> dict:
    """部品を1回動かして、読んだ結果を返す。写真は一時ファイルに置き、終わったら消す。"""
    suffix = {"image/png": ".png", "image/webp": ".webp"}.get(media_type, ".jpg")
    with tempfile.TemporaryDirectory(prefix="kakeibo-") as tmp:
        photo = Path(tmp) / f"receipt{suffix}"
        photo.write_bytes(image)
        try:
            done = subprocess.run(
                [str(conf["program"]).strip(), "scan", str(photo)],
                env={**os.environ, "KAKEIBO_MODELS": str(conf.get("models") or "").strip()},
                capture_output=True, timeout=float(conf.get("timeout_seconds") or 120),
            )
            result = json.loads(done.stdout.decode("utf-8"))
        except (OSError, ValueError, subprocess.TimeoutExpired) as e:
            raise ReadError(f"読み取り部品を動かせません：{e}") from e
    if not result.get("ok"):
        raise ReadError(result.get("error") or "読み取れませんでした")
    return result


def to_bot(result: dict, categories: list[str]) -> dict | None:
    """部品の結果を、Botが記録に使う形にそろえる。合計が読めないときは None（手入力に切り替える）。

    「要確認」の分は個人用として仮に記録し、warnings で必ず伝える。根拠なしに経費へは入れない。
    """
    if not result.get("total") or not result.get("records"):
        return None
    other = next((c for c in ("その他", "その他経費") if c in categories), categories[-1])
    records, asked = [], 0
    for r in result["records"]:
        known = r["kind"] in categories
        asked += r["amount"] if r["purpose"] == ASK else 0
        records.append({
            "purpose": "仕事" if r["purpose"] == "仕事" else "個人",
            "amount": r["amount"],
            "category": r["kind"] if known else other,
            # 設定のカテゴリに無い費目は、備考に残す
            "note": r["note"] if known else f"{r['kind']}：{r['note']}",
        })
    warnings = [w for w in result.get("reasons", []) if "個人用か仕事用か" not in w and "日付を読めません" not in w]
    if asked:
        warnings.append(f"個人用か仕事用かを決められなかった¥{asked:,}は、個人用として記録しました。仕事用なら、返信で直してください")
    return {
        "date": result.get("date") or "unknown",
        "time": result.get("time"),
        "name": " ".join(x for x in (result.get("store"), result.get("branch")) if x) or "不明",
        "confidence": "high",
        "records": records,
        "warnings": warnings,
    }


def read(conf: dict, image: bytes, media_type: str, categories: list[str]) -> dict | None:
    return to_bot(scan(conf, image, media_type), categories)
