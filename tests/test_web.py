"""Web 画面(web/)と、それを配信する api.py のテスト.

依存: requirements.txt の fastapi と httpx(fastapi.testclient.TestClient が使う)。
"""

from __future__ import annotations

import importlib.util
import re
import sys
import unittest
from pathlib import Path

# リポジトリルートをインポートパスに追加
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

import api
from schemas import MODE_LABELS, MODES

WEB_DIR = ROOT / "web"
LABEL_KEYS = {"mode_name", "summary", "positive_points", "negative_points", "action_items"}


class WebServingTest(unittest.TestCase):
    """GET / と /static/ が正しく返ること."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.client = TestClient(api.app)

    def test_index_is_served_as_utf8_html(self) -> None:
        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.headers["content-type"], "text/html; charset=utf-8")
        self.assertIn('id="company"', res.text)
        self.assertIn('src="/static/app.js"', res.text)

    def test_index_has_security_headers(self) -> None:
        res = self.client.get("/")
        csp = res.headers["content-security-policy"]
        self.assertIn("script-src 'self'", csp)
        self.assertNotIn("unsafe-inline", csp)
        self.assertNotIn("unsafe-eval", csp)
        self.assertEqual(res.headers["x-content-type-options"], "nosniff")

    def test_static_assets_are_served(self) -> None:
        expected = {
            "/static/app.js": "text/javascript; charset=utf-8",
            "/static/style.css": "text/css; charset=utf-8",
        }
        for path, content_type in expected.items():
            with self.subTest(path=path):
                res = self.client.get(path)
                self.assertEqual(res.status_code, 200)
                self.assertEqual(res.headers["content-type"], content_type)
                self.assertEqual(res.headers["x-content-type-options"], "nosniff")
                self.assertEqual(res.headers["referrer-policy"], "no-referrer")

    def test_index_html_is_outside_static_mount(self) -> None:
        # index.html は /static の配信元(web/static/)の外に置き、CSP 付きの GET / からだけ返す
        self.assertEqual(self.client.get("/static/index.html").status_code, 404)


class WebSafetyTest(unittest.TestCase):
    """LLM の出力を HTML として解釈しないこと(CSP と合わせた二重の対策)."""

    def test_no_inline_script_or_style_in_index(self) -> None:
        html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
        for tag in re.findall(r"<script\b[^>]*>", html):
            self.assertIn("src=", tag, f"インラインの <script> は CSP で動かない: {tag}")
        self.assertNotRegex(html, r"<style\b", "スタイルは web/static/style.css に置く")
        self.assertNotRegex(html, r"\son[a-z]+\s*=", "onclick などのインラインハンドラは使わない")

    def test_app_js_never_parses_strings_as_html(self) -> None:
        js = (WEB_DIR / "static" / "app.js").read_text(encoding="utf-8")
        code = "\n".join(line for line in js.splitlines() if not line.lstrip().startswith("//"))
        for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
            self.assertNotIn(sink, code, f"サーバーの文字列は textContent で入れる: {sink}")


class WebCollapsibleTest(unittest.TestCase):
    """結果の各項目は見出しだけを先に見せ、タップで説明を開く(開閉状態を支援技術に伝える)."""

    def test_points_start_collapsed_with_aria(self) -> None:
        js = (WEB_DIR / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("setAttribute('aria-expanded', 'false')", js)
        self.assertIn("setAttribute('aria-controls'", js)
        self.assertIn("detail.hidden = true", js)


class WebTraceTest(unittest.TestCase):
    """調査中のトレース表示は、log イベントの action と、fetch の new_refs(実際の ref_id)を使う."""

    def test_trace_reads_action_and_new_refs(self) -> None:
        js = (WEB_DIR / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("addTrace(ev)", js)
        self.assertIn("ev.new_refs", js)
        self.assertNotIn("累計", js)  # 出典番号を文面の「累計 N件」から推測しない


HAS_FUGASHI = importlib.util.find_spec("fugashi") is not None and importlib.util.find_spec("unidic_lite") is not None


@unittest.skipUnless(HAS_FUGASHI, "fugashi と unidic-lite が必要")
class RubyApiTest(unittest.TestCase):
    """POST /ruby（ふりがな）."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.client = TestClient(api.app)

    def test_returns_segments_with_readings(self) -> None:
        res = self.client.post("/ruby", json={"texts": ["懸念点を調べる", "トヨタ"]})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.headers["cache-control"], "no-store")
        first, second = res.json()["results"]
        self.assertEqual("".join(seg["text"] for seg in first), "懸念点を調べる")
        self.assertIn({"text": "懸念", "ruby": "けねん", "hard": True}, first)
        self.assertEqual(second, [{"text": "トヨタ"}])

    def test_rejects_too_many_characters(self) -> None:
        half = api.RUBY_MAX_CHARS // 2
        res = self.client.post("/ruby", json={"texts": ["漢" * half, "字" * (half + 1)]})
        self.assertEqual(res.status_code, 413)

    def test_returns_503_with_retry_after_when_busy(self) -> None:
        import furigana

        original = furigana.BUSY_TIMEOUT
        furigana.BUSY_TIMEOUT = 0.01
        self.assertTrue(furigana._TAGGER_LOCK.acquire(timeout=5))
        try:
            res = self.client.post("/ruby", json={"texts": ["漢字"]})
        finally:
            furigana._TAGGER_LOCK.release()
            furigana.BUSY_TIMEOUT = original
        self.assertEqual(res.status_code, 503)
        self.assertEqual(res.headers["retry-after"], "2")

    def test_rejects_too_many_texts(self) -> None:
        res = self.client.post("/ruby", json={"texts": ["a"] * 201})
        self.assertEqual(res.status_code, 422)


class ReadingSettingsTest(unittest.TestCase):
    """ふりがなは <ruby> 要素として組み立て、出典の見出しには付けない."""

    def test_ruby_is_built_with_elements_and_skips_sources(self) -> None:
        js = (WEB_DIR / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("document.createElement('ruby')", js)
        self.assertIn("#sources-block", js.split("const RUBY_SKIP")[1].split("\n")[0])


class KeyTermsTest(unittest.TestCase):
    """重要用語のマーカーは、一覧に一致した言葉にだけ、決めた条件で付ける."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.js = (WEB_DIR / "static" / "app.js").read_text(encoding="utf-8")

    def test_terms_exist_for_every_mode(self) -> None:
        block = self.js[self.js.index("const TERMS = {") : self.js.index("const TERM_EXCLUDE")]
        for mode in MODES:
            self.assertIn(f"{mode}: {{", block)
        # 数字だけの語は一覧に入れない（大げさな数字の強調をしない）
        self.assertNotRegex(block, r"'[0-9０-９]+[^']*'")

    def test_marks_only_summary_and_details(self) -> None:
        # マーカーは本文（要約・説明）を組み立てる appendWithRefs からだけ付ける。見出しや出典の見出しには付けない
        self.assertEqual(self.js.count("appendMarked("), 2)  # 定義と、appendWithRefs からの呼び出し
        self.assertIn("markBudget(mode, new Set(), 3)", self.js)  # 要約は3語まで
        self.assertIn("markBudget(mode, sectionTerms, 1)", self.js)  # 説明は1語まで、同じ区分で同じ言葉は1回
        self.assertIn("el('strong', 'term', hit.term)", self.js)


class ModeLabelsTest(unittest.TestCase):
    """画面が /presets から読む見出しの形が変わっていないこと."""

    def test_every_mode_has_all_label_keys(self) -> None:
        self.assertEqual(set(MODE_LABELS), set(MODES))
        for mode in MODES:
            self.assertEqual(set(MODE_LABELS[mode]), LABEL_KEYS, mode)

    def test_app_js_fallback_labels_match_schemas(self) -> None:
        # /presets に届かないときの予備の見出し(app.js の FALLBACK_LABELS)が古くならないように
        js = (WEB_DIR / "static" / "app.js").read_text(encoding="utf-8")
        start = js.index("const FALLBACK_LABELS = {")
        block = js[start : js.index("\n  };", start)]
        for mode in MODES:
            for key in LABEL_KEYS - {"mode_name"}:
                with self.subTest(mode=mode, key=key):
                    self.assertIn(f"'{MODE_LABELS[mode][key]}'", block)

    def test_presets_returns_labels(self) -> None:
        res = TestClient(api.app).get("/presets")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["labels"], MODE_LABELS)


if __name__ == "__main__":
    unittest.main()
