"""検索の並列実行と、両面検索が揃ったときの早期まとめのテスト."""
from __future__ import annotations

import json
import threading
import time
import unittest
from typing import Any

from agent import run_company_agent

REPORT = json.dumps(
    {"summary": "要約 [1]", "positive_points": [], "negative_points": [], "action_items": []},
    ensure_ascii=False,
)


def _tool_call(call_id: str, query: str) -> dict[str, Any]:
    return {"id": call_id, "function": {"name": "search_garanai", "arguments": json.dumps({"query": query})}}


def _articles(prefix: str, n: int) -> list[dict[str, Any]]:
    return [
        {"title": f"{prefix}{i}", "published_at": f"2026-11-{i + 1:02d}", "provider": "共同通信", "chunk": "本文"}
        for i in range(n)
    ]


class ParallelSearchTest(unittest.TestCase):
    def _completion(self, calls: list[str]):
        def completion(**kwargs: Any) -> Any:
            if kwargs.get("tools"):
                calls.append("plan")
                return {"choices": [{"message": {"content": "", "tool_calls": [
                    _tool_call("c1", "トヨタ 決算 成長"),
                    _tool_call("c2", "トヨタ リスク 関税"),
                ]}}]}
            calls.append("synth")
            return {"choices": [{"message": {"content": REPORT}}]}
        return completion

    def test_two_searches_in_one_step_run_in_parallel_and_skip_next_plan(self) -> None:
        active = {"now": 0, "max": 0}
        lock = threading.Lock()

        def search(query: str, date_from: str | None = None, limit: int = 5) -> list[dict]:
            with lock:
                active["now"] += 1
                active["max"] = max(active["max"], active["now"])
            time.sleep(0.2)
            with lock:
                active["now"] -= 1
            return _articles("追い風" if "決算" in query else "向かい風", 3)

        calls: list[str] = []
        started = time.time()
        events = list(run_company_agent("トヨタ", "investor", 2, search_fn=search, completion_fn=self._completion(calls)))
        elapsed = time.time() - started

        self.assertEqual(active["max"], 2)  # 2 つの検索が同時に走った
        self.assertLess(elapsed, 0.35)  # 直列なら 0.4 秒以上かかる
        self.assertEqual(calls, ["plan", "synth"])  # 検索判断 1 回 + まとめ 1 回
        sources = events[-1]["sources"]
        self.assertEqual([s["title"] for s in sources][:3], ["追い風0", "追い風1", "追い風2"])  # 呼び出し順に採番
        self.assertEqual(len(sources), 6)

    def test_few_articles_keeps_searching(self) -> None:
        def search(query: str, date_from: str | None = None, limit: int = 5) -> list[dict]:
            return _articles(query, 1)  # 2 件しか集まらない

        calls: list[str] = []
        list(run_company_agent("トヨタ", "investor", 2, search_fn=search, completion_fn=self._completion(calls)))
        self.assertEqual(calls, ["plan", "plan", "synth"])  # 記事が少ないので 2 回目の検索判断に進む


if __name__ == "__main__":
    unittest.main()
