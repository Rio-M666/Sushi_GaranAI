"""ふりがな（ルビ）の付与。Web 画面の読みやすさの操作から POST /ruby で使う.

- 形態素解析（fugashi + unidic-lite）で単語ごとの読みを出し、送りがなを除いた漢字の部分にだけ読みを付ける。
  例: 「調べる」→ 調（しら）べる、「取り組み」→ 取り組（とりく）み
- 各区切りに ``hard``（小学校で習わない漢字を含む）を付け、どの区切りに読みを出すかは画面側で選ぶ。
  ``hard`` は区切り（単語の漢字部分）単位の判定。「懸念」のように1つでも難しい漢字があれば区切り全体に読みが付く。
  単語の途中で読みを切ると読みにくくなるため、漢字1字ずつには分けない。
- 画面の文字（アプリの分析結果や見出し）に使う。GaranAI の記事そのもの（出典の見出しなど）には使わない。

スレッドについて:
- MeCab の解析器（Tagger）は同時に複数のスレッドから使うと安全とは言えないため、作成も解析もロックで1つずつにする。
- ロックを待つのは ``BUSY_TIMEOUT`` 秒まで。待ちきれないときは ``FuriganaBusy`` を投げ、API は 503 を返す
  （重い要求が積み重なって /analyze などを止めないようにする）。
"""

from __future__ import annotations

import re
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Any, TypedDict

_KANJI = re.compile(r"[㐀-䶿一-鿿豈-﫿々〆ヶ]")
_ITERATION_MARKS = frozenset("々〆ヶ")  # 漢字の区切りには含めるが、難しさの判定には使わない

BUSY_TIMEOUT = 5.0  # 解析器の順番を待つ最長の秒数


class FuriganaBusy(RuntimeError):
    """ほかの要求を処理中で、BUSY_TIMEOUT 秒のうちに順番が回ってこなかった."""


def _load_kyoiku_kanji() -> frozenset[str]:
    path = Path(__file__).with_name("furigana_kyoiku.txt")
    text = path.read_text(encoding="utf-8-sig")  # 先頭に BOM が付いていても読めるようにする
    chars = "".join(line.strip() for line in text.splitlines() if not line.startswith("#"))
    kanji = frozenset(chars)
    if len(kanji) != 1026:  # 一覧が壊れていたら起動時に気づけるようにする
        raise RuntimeError(f"{path.name} の教育漢字が {len(kanji)} 字です（1,026 字のはず）")
    return kanji


KYOIKU_KANJI = _load_kyoiku_kanji()


class Segment(TypedDict, total=False):
    text: str  # 元の文字列の一部（すべての text をつなぐと元の文になる）
    ruby: str  # ひらがなの読み。漢字を含む区切りにだけ付く
    hard: bool  # 区切りに小学校で習わない漢字が1字でも含まれる


def to_hiragana(text: str) -> str:
    """カタカナをひらがなにする（長音記号「ー」などはそのまま）."""
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in text)


def is_hard(text: str) -> bool:
    """小学校で習わない漢字を含むか."""
    return any(_KANJI.match(c) and c not in _ITERATION_MARKS and c not in KYOIKU_KANJI for c in text)


def split_okurigana(surface: str, reading: str) -> list[Segment]:
    """単語の表記と読み（ひらがな）から、前後のかなを外して漢字の部分にだけ読みを付ける.

    前後のかなは、表記をひらがなにしたものと読みが1字ずつ一致する間だけ外す。
    「ー」など一致しない字に当たったらそこで止めるので、外しきれなかったかなは読みの側に残る（区切りは壊れない）。

    >>> split_okurigana("調べる", "しらべる")
    [{'text': '調', 'ruby': 'しら', 'hard': False}, {'text': 'べる'}]
    """
    plain = to_hiragana(surface)
    head = 0
    while (
        head < len(surface)
        and head < len(reading)
        and not _KANJI.match(surface[head])
        and plain[head] == reading[head]
    ):
        head += 1
    tail = 0
    while (
        tail < len(surface) - head
        and tail < len(reading) - head
        and not _KANJI.match(surface[-1 - tail])
        and plain[-1 - tail] == reading[-1 - tail]
    ):
        tail += 1

    core = surface[head : len(surface) - tail]
    core_reading = reading[head : len(reading) - tail]
    out: list[Segment] = []
    if head:
        out.append({"text": surface[:head]})
    if core:
        if core_reading and _KANJI.search(core):
            out.append({"text": core, "ruby": core_reading, "hard": is_hard(core)})
        else:
            out.append({"text": core})
    if tail:
        out.append({"text": surface[len(surface) - tail :]})
    return out


# ---------------------------------------------------------------------------
# 解析器（Tagger）: 1つだけ作り、ロックで1つずつ使う
# ---------------------------------------------------------------------------

_TAGGER_LOCK = threading.Lock()
_tagger: Any = None


def _get_tagger() -> Any:
    """_TAGGER_LOCK を持った状態で呼ぶ."""
    global _tagger
    if _tagger is None:
        # 遅延インポート: ふりがなを使わない環境でも api.py は起動できる
        from fugashi import Tagger

        _tagger = Tagger()
    return _tagger


def warm_up() -> bool:
    """起動時に解析器を作っておく（初回の要求が遅くならないように）. fugashi がなければ False."""
    try:
        with _TAGGER_LOCK:
            _get_tagger()
    except ImportError:
        return False
    return True


def _reading(word: Any) -> str | None:
    try:
        kana = word.feature.kana
    except (AttributeError, IndexError):
        return None
    return to_hiragana(kana) if kana and kana != "*" else None


def _push(out: list[Segment], seg: Segment) -> None:
    """かなだけの区切りが続くときはつなげて、返すデータを小さくする."""
    if "ruby" not in seg and out and "ruby" not in out[-1]:
        out[-1]["text"] += seg["text"]
    else:
        out.append(seg)


def _segments(tagger: Any, text: str) -> list[Segment]:
    if not text or not _KANJI.search(text):
        return [{"text": text}] if text else []
    out: list[Segment] = []
    for word in tagger(text):
        if word.white_space:
            _push(out, {"text": word.white_space})
        surface = word.surface
        reading = _reading(word) if _KANJI.search(surface) else None
        if reading:
            for seg in split_okurigana(surface, reading):
                _push(out, seg)
        else:
            _push(out, {"text": surface})

    joined = "".join(seg["text"] for seg in out)
    if joined != text:
        if text.startswith(joined):  # 末尾の空白などは解析結果に残らないので足す
            _push(out, {"text": text[len(joined) :]})
        else:  # 区切りが元の文と合わないときは、読みを付けずに返す
            return [{"text": text}]
    return out


def ruby_segments_many(texts: Iterable[str], timeout: float | None = None) -> list[list[Segment]]:
    """複数の文をまとめて区切る. 解析器の順番を待つのは timeout 秒（省略時は BUSY_TIMEOUT）まで."""
    texts = list(texts)
    if not any(_KANJI.search(t or "") for t in texts):  # 漢字がなければ解析器を使わない
        return [_segments(None, t) for t in texts]
    if not _TAGGER_LOCK.acquire(timeout=BUSY_TIMEOUT if timeout is None else timeout):
        raise FuriganaBusy("ふりがなの処理が混み合っています")
    try:
        tagger = _get_tagger()
        return [_segments(tagger, t) for t in texts]
    finally:
        _TAGGER_LOCK.release()


def ruby_segments(text: str) -> list[Segment]:
    """文を区切りに分け、漢字を含む区切りに読みを付ける. すべての text をつなぐと元の文に戻る."""
    return ruby_segments_many([text])[0]
