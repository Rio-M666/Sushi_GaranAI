"""最終まとめの逐次表示(完成した項目から log イベントで流す)のテスト."""
from __future__ import annotations

import json
import unittest
from typing import Any

from agent import _PartialReportScanner, run_company_agent

REPORT = {
    "summary": "北米販売が好調な一方、関税が重荷 [1][2]",
    "positive_points": [
        {"title": "HV販売が過去最高", "detail": "説明 [1]", "refs": [1]},
        {"title": "全固体電池に投資", "detail": "説明 [1]", "refs": [1]},
    ],
    "negative_points": [{"title": "米関税で減益", "detail": "説明 [2]", "refs": [2]}],
    "action_items": [{"title": "関税影響の見通し", "detail": "説明 [2]", "refs": [2]}],
}


def _chunk(text: str) -> dict[str, Any]:
    return {"choices": [{"delta": {"content": text}}]}


def _tool_call(call_id: str, query: str) -> dict[str, Any]:
    return {"id": call_id, "function": {"name": "search_garanai", "arguments": json.dumps({"query": query})}}


class PartialReportScannerTest(unittest.TestCase):
    def test_items_appear_once_as_they_complete(self) -> None:
        text = json.dumps(REPORT, ensure_ascii=False)
        scanner = _PartialReportScanner()
        seen: list[str] = []
        for end in range(1, len(text) + 1):
            for key, _ in scanner.scan(text[:end]):
                seen.append(key)
        self.assertEqual(
            seen,
            ["summary", "positive_points", "positive_points", "negative_points", "action_items"],
        )

    def test_incomplete_item_is_not_emitted(self) -> None:
        scanner = _PartialReportScanner()
        found = scanner.scan('{"summary": "途中', )
        self.assertEqual(found, [])
        found = scanner.scan('{"summary": "完成", "positive_points": [{"title": "書き途中')
        self.assertEqual(found, [("summary", "完成")])


class StreamingSynthesisTest(unittest.TestCase):
    def _run(self, stream_supported: bool) -> list[dict[str, Any]]:
        turn = {"n": 0}
        text = json.dumps(REPORT, ensure_ascii=False)

        def completion(**kwargs: Any) -> Any:
            if kwargs.get("tools"):
                turn["n"] += 1
                q = "トヨタ 決算" if turn["n"] == 1 else "トヨタ リスク"
                return {"choices": [{"message": {"content": "", "tool_calls": [_tool_call(f"c{turn['n']}", q)]}}]}
            if kwargs.get("stream") and stream_supported:
                return iter(_chunk(text[i : i + 7]) for i in range(0, len(text), 7))
            return {"choices": [{"message": {"content": text}}]}

        def search(query: str, date_from: str | None = None, limit: int = 5) -> list[dict]:
            n = 1 if "決算" in query else 2
            return [{"title": f"記事{n}", "published_at": "2026-11-0%d" % n, "provider": "共同通信", "chunk": "本文"}]

        return list(run_company_agent("トヨタ", "investor", 2, search_fn=search, completion_fn=completion))

    def test_streaming_emits_partial_logs_before_result(self) -> None:
        events = self._run(stream_supported=True)
        partial = [e["message"] for e in events if e["type"] == "log" and e["message"].startswith("✍")]
        self.assertEqual(partial[0], "✍ 要約: 北米販売が好調な一方、関税が重荷")
        self.assertIn("✍ 強気材料2: 全固体電池に投資", partial)
        self.assertIn("✍ 注目ポイント1: 関税影響の見通し", partial)
        self.assertEqual(len(partial), 5)
        self.assertEqual(events[-1]["type"], "result")
        self.assertEqual(len(events[-1]["data"]["positive_points"]), 2)

    def test_broken_stream_falls_back_to_one_shot(self) -> None:
        text = json.dumps(REPORT, ensure_ascii=False)

        def broken_stream():
            yield _chunk(text[:30])
            raise ConnectionError("切断")

        def completion(**kwargs: Any) -> Any:
            if kwargs.get("tools"):
                return {"choices": [{"message": {"content": "", "tool_calls": [_tool_call("c1", "トヨタ 決算")]}}]}
            if kwargs.get("stream"):
                return broken_stream()
            return {"choices": [{"message": {"content": text}}]}

        def search(query: str, date_from: str | None = None, limit: int = 5) -> list[dict]:
            return [{"title": "記事1", "published_at": "2026-11-01", "provider": "共同通信", "chunk": "本文"}]

        events = list(run_company_agent("トヨタ", "investor", 1, search_fn=search, completion_fn=completion))
        self.assertTrue(any("一括生成でやり直します" in e.get("message", "") for e in events))
        self.assertEqual(events[-1]["data"]["summary"], REPORT["summary"])

    def test_non_streaming_client_still_works(self) -> None:
        events = self._run(stream_supported=False)
        self.assertEqual(events[-1]["type"], "result")
        self.assertEqual(events[-1]["data"]["summary"], REPORT["summary"])


if __name__ == "__main__":
    unittest.main()
