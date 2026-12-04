"""Web 画面(web/)と、それを配信する api.py のテスト."""

from __future__ import annotations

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
        js = self.client.get("/static/app.js")
        self.assertEqual(js.status_code, 200)
        self.assertIn("javascript", js.headers["content-type"])
        self.assertEqual(js.headers["x-content-type-options"], "nosniff")

        css = self.client.get("/static/style.css")
        self.assertEqual(css.status_code, 200)
        self.assertIn("text/css", css.headers["content-type"])

    def test_index_html_is_not_exposed_under_static(self) -> None:
        # /static/ では CSP なしの index.html を返さない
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


class ModeLabelsTest(unittest.TestCase):
    """画面が /presets から読む見出しの形が変わっていないこと."""

    def test_every_mode_has_all_label_keys(self) -> None:
        self.assertEqual(set(MODE_LABELS), set(MODES))
        for mode in MODES:
            self.assertEqual(set(MODE_LABELS[mode]), LABEL_KEYS, mode)

    def test_presets_returns_labels(self) -> None:
        res = TestClient(api.app).get("/presets")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["labels"], MODE_LABELS)


if __name__ == "__main__":
    unittest.main()
