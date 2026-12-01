"""
voice_input.py
Discordのボイスメッセージを、このPCの中で文字にするモジュール。
音声は外部サービスに送らない（初回だけ音声認識モデルをダウンロードする）。
"""

import asyncio
import io
import logging

logger = logging.getLogger("kakeibo")

MAX_BYTES   = 10 * 1024 * 1024  # 10MB
MAX_SECONDS = 120

# よく使う言葉。「明細」を「名前」などと聞き間違えにくくする
HOTWORDS = "予定、明細、支払明細、請求書、今月、先月、昨日、今日、明日、収支、まとめて、経費、レシート"

_model      = None
_model_name = ""
_lock       = asyncio.Lock()


class VoiceError(Exception):
    """利用者にそのまま見せるエラー"""


def find_voice(message):
    """ボイスメッセージの添付を返す。なければ None。"""
    return next((a for a in message.attachments if a.is_voice_message()), None)


def clean_text(text: str) -> str:
    """認識結果を、文字で送ったときと同じ形に近づける（「予定。」→「予定」）。"""
    return text.strip().rstrip("。．.").strip()


def _hotwords() -> str:
    """よく使う言葉に、清掃の設定（seisou.yml）の物件名・別名・グループ名・担当者名を足す。"""
    names = []
    try:
        from seisou import config
        cfg = config.load()
        for p in cfg.properties:
            names += [p.name, *p.aliases, p.cleaner]
        names += [*cfg.groups, *cfg.cleaners]
    except Exception:
        pass  # 清掃の設定がなくても、音声は使える（名前はログに出さない）
    return "、".join(dict.fromkeys([*HOTWORDS.split("、"), *filter(None, names)]))


def _transcribe(audio: bytes, model_name: str) -> str:
    global _model, _model_name
    if _model is None or _model_name != model_name:
        from faster_whisper import WhisperModel
        logger.info(f"🎤 音声認識モデルを準備中: {model_name}")
        _model = WhisperModel(model_name, device="cpu", compute_type="int8")
        _model_name = model_name
    # vad_filter: 無音の部分を飛ばす（無音から文章が作られるのを防ぐ）
    segments, _ = _model.transcribe(
        io.BytesIO(audio), language="ja", vad_filter=True,
        condition_on_previous_text=False, hotwords=_hotwords())
    text = clean_text("".join(s.text for s in segments))
    logger.info(f"🎤 音声を文字にしました（{len(text)}文字）")
    return text


async def transcribe(attachment, model_name: str) -> str:
    """ボイスメッセージを文字にする。聞き取れなければ VoiceError を出す。"""
    if attachment.size > MAX_BYTES or (attachment.duration or 0) > MAX_SECONDS:
        raise VoiceError(f"ボイスメッセージが長すぎます。{MAX_SECONDS // 60}分以内で送ってください。")
    audio = await attachment.read()
    try:
        async with _lock:  # PCの負荷を抑えるため、1件ずつ処理する
            text = await asyncio.to_thread(_transcribe, audio, model_name)
    except (ImportError, FileNotFoundError) as e:
        logger.error(f"音声認識を読み込めません: {e}")
        raise VoiceError("音声認識の準備ができていません。READMEの「ボイスメッセージ」を確認してください。") from e
    except Exception as e:
        logger.exception("音声認識に失敗")
        raise VoiceError("音声を文字にできませんでした。もう一度試すか、文字で送ってください。") from e
    if not text:
        raise VoiceError("声を聞き取れませんでした。もう一度、はっきり話してみてください。")
    return text
