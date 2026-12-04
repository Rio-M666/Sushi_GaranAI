"""ふりがな（furigana.py）のテスト."""

from __future__ import annotations

import importlib.util
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import furigana
from furigana import (
    KYOIKU_KANJI,
    FuriganaBusy,
    is_hard,
    ruby_segments,
    ruby_segments_many,
    split_okurigana,
    to_hiragana,
)

HAS_FUGASHI = importlib.util.find_spec("fugashi") is not None and importlib.util.find_spec("unidic_lite") is not None


class KyoikuKanjiTest(unittest.TestCase):
    def test_list_has_1026_kanji_including_2020_additions(self) -> None:
        self.assertEqual(len(KYOIKU_KANJI), 1026)
        for ch in "茨媛岡潟岐熊香佐埼崎滋鹿縄井沖栃奈梨阪阜":  # 2020年度に加わった都道府県名の漢字
            self.assertIn(ch, KYOIKU_KANJI)

    def test_is_hard(self) -> None:
        self.assertFalse(is_hard("会社"))
        self.assertTrue(is_hard("懸念"))  # 懸 は中学校で習う
        self.assertFalse(is_hard("人々"))  # 々 は難しさの判定に使わない
        self.assertFalse(is_hard("トヨタ"))


class SplitOkuriganaTest(unittest.TestCase):
    def test_kanji_only(self) -> None:
        self.assertEqual(split_okurigana("会社", "かいしゃ"), [{"text": "会社", "ruby": "かいしゃ", "hard": False}])

    def test_trailing_okurigana(self) -> None:
        self.assertEqual(
            split_okurigana("調べる", "しらべる"),
            [{"text": "調", "ruby": "しら", "hard": False}, {"text": "べる"}],
        )

    def test_kana_in_the_middle_is_kept_in_one_ruby(self) -> None:
        self.assertEqual(
            split_okurigana("取り組み", "とりくみ"),
            [{"text": "取り組", "ruby": "とりく", "hard": False}, {"text": "み"}],
        )

    def test_to_hiragana(self) -> None:
        self.assertEqual(to_hiragana("シラベル"), "しらべる")
        self.assertEqual(to_hiragana("ソフトバンクー"), "そふとばんくー")


@unittest.skipUnless(HAS_FUGASHI, "fugashi と unidic-lite が必要")
class RubySegmentsTest(unittest.TestCase):
    def test_segments_join_back_to_the_original_text(self) -> None:
        for text in ["トヨタ自動車は全固体電池の量産に向けて設備投資を決めた。", "今日は 懸念点を確かめる ", "ABC 123", ""]:
            with self.subTest(text=text):
                self.assertEqual("".join(seg["text"] for seg in ruby_segments(text)), text)

    def test_readings_follow_context(self) -> None:
        segs = ruby_segments("今日は懸念点を調べる")
        rubies = {seg["text"]: seg["ruby"] for seg in segs if "ruby" in seg}
        self.assertEqual(rubies["今日"], "きょう")
        self.assertEqual(rubies["懸念"], "けねん")
        self.assertEqual(rubies["調"], "しら")
        self.assertTrue(next(seg for seg in segs if seg["text"] == "懸念")["hard"])

    def test_text_without_kanji_has_no_ruby(self) -> None:
        self.assertEqual(ruby_segments("トヨタ"), [{"text": "トヨタ"}])

    def test_words_with_long_vowel_mark_join_back(self) -> None:
        # 長音「ー」を含む語でも区切りは壊れない
        for text in ["コーヒー豆を買う", "ソフトバンクグループの決算", "スーパーで見る"]:
            with self.subTest(text=text):
                segs = ruby_segments(text)
                self.assertEqual("".join(seg["text"] for seg in segs), text)
        rubies = {seg["text"]: seg["ruby"] for seg in ruby_segments("コーヒー豆を買う") if "ruby" in seg}
        self.assertEqual(rubies["豆"], "まめ")

    def test_parallel_calls_give_the_same_result(self) -> None:
        # 解析器はロックで1つずつ使うので、同時に呼んでも結果は変わらない
        text = "トヨタ自動車は全固体電池の量産に向けて設備投資を決めた。懸念点も調べる。"
        expected = ruby_segments(text)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: ruby_segments(text), range(32)))
        self.assertTrue(all(r == expected for r in results))

    def test_raises_busy_when_the_tagger_is_in_use_too_long(self) -> None:
        acquired = furigana._TAGGER_LOCK.acquire(timeout=5)
        self.assertTrue(acquired)
        try:
            with self.assertRaises(FuriganaBusy):
                ruby_segments_many(["漢字"], timeout=0.01)
            # 漢字がない文は解析器を使わないので、待たずに返る
            self.assertEqual(ruby_segments_many(["かな"], timeout=0.01), [[{"text": "かな"}]])
        finally:
            furigana._TAGGER_LOCK.release()


if __name__ == "__main__":
    unittest.main()
