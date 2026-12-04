"""Backend A (`prompts.py` / `agent.py`) の単体テスト."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from typing import Any

# リポジトリルートをインポートパスに追加
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent import (
    SourceRegistry,
    _build_llm_error_result_data,
    _extract_json_object,
    parse_and_normalize_report,
    run_company_agent,
)
from prompts import (
    AGENT_TOOLS,
    build_initial_user_prompt,
    build_system_prompt,
    normalize_mode,
)


def _mock_response(
    content: str = "",
    tool_calls: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "choices": [
            {
                "message": {
                    "content": content,
                    "tool_calls": tool_calls or [],
                }
            }
        ]
    }


def _tool_call(call_id: str, query: str, date_from: str | None = None, limit: int = 5) -> dict[str, Any]:
    args: dict[str, Any] = {"query": query, "limit": limit}
    if date_from is not None:
        args["date_from"] = date_from
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": "search_garanai",
            "arguments": json.dumps(args, ensure_ascii=False),
        },
    }


class TestPrompts(unittest.TestCase):
    def test_prompts_contain_required_rules(self) -> None:
        inv_prompt = build_system_prompt("ソフトバンク", "investor")
        self.assertIn("ソフトバンク", inv_prompt)
        self.assertIn("業績", inv_prompt)
        self.assertIn("リスク", inv_prompt)
        self.assertIn("断定", inv_prompt)

        stu_prompt = build_system_prompt("ソニー", "student")
        self.assertIn("ソニー", stu_prompt)
        self.assertIn("逆質問", stu_prompt)
        self.assertIn("課題", stu_prompt)

        self.assertEqual(AGENT_TOOLS[0]["function"]["name"], "search_garanai")
        self.assertIn("ソフトバンク", build_initial_user_prompt("ソフトバンク", "investor"))

    def test_invalid_mode_raises(self) -> None:
        with self.assertRaises(ValueError):
            normalize_mode("unknown_mode")


class TestSourceRegistry(unittest.TestCase):
    def test_deduplication_and_numbering(self) -> None:
        reg = SourceRegistry()
        articles_1 = [
            {
                "title": "A社、AIデータセンターに大型投資",
                "published_at": "2026-11-20",
                "provider": "共同通信社",
                "chunk": "A社は国内データセンターへ1000億円を投資する。",
            },
            {
                "title": "A社、増収増益の見通し",
                "published_at": "2026-11-18",
                "provider": "時事通信社",
                "chunk": "主力の法人向けクラウドが堅調に推移した。",
            },
        ]
        articles_2 = [
            # 1件目と同一メタデータ（別チャンク）→ ref_id=1 を再利用
            {
                "title": "A社、AIデータセンターに大型投資",
                "published_at": "2026-11-20",
                "provider": "共同通信社",
                "chunk": "電力確保と減価償却費の増加が今後の課題とされる。",
                "url": "https://example.com/article-1",
            },
            {
                "title": "通信業界で価格競争が再燃",
                "published_at": "2026-11-15",
                "provider": "地方新聞社",
                "chunk": "各社の新プラン投入により収益圧迫が懸念されている。",
            },
        ]

        text1, new1 = reg.format_articles_for_llm(articles_1)
        text2, new2 = reg.format_articles_for_llm(articles_2)

        self.assertEqual(new1, 2)
        self.assertEqual(new2, 1)
        self.assertEqual(reg.count, 3)
        self.assertIn("[1] タイトル: A社、AIデータセンターに大型投資", text1)
        self.assertIn("[1] タイトル: A社、AIデータセンターに大型投資", text2)
        self.assertIn("[3] タイトル: 通信業界で価格競争が再燃", text2)

        sources = reg.to_list()
        self.assertEqual([s["ref_id"] for s in sources], [1, 2, 3])
        self.assertEqual(sources[0]["url"], "https://example.com/article-1")

        corpus = reg.render_evidence_corpus()
        self.assertIn("1000億円を投資", corpus)
        self.assertIn("電力確保と減価償却費", corpus)


class TestRunCompanyAgent(unittest.TestCase):
    def test_investor_full_flow_and_source_integrity(self) -> None:
        search_calls: list[dict[str, Any]] = []

        def mock_search(query: str, date_from: str | None = None, limit: int = 5) -> list[dict[str, Any]]:
            search_calls.append({"query": query, "date_from": date_from, "limit": limit})
            if "リスク" in query or "懸念" in query:
                return [
                    {
                        "title": "ソフトバンク、AI投資拡大で設備投資負担増",
                        "published_at": "2026-11-22",
                        "provider": "時事通信社",
                        "chunk": "大型投資に伴う減価償却費の増加が短期的な利益圧迫要因となる可能性がある。",
                    },
                    # 1回目の検索と同じ記事（重複排除テスト）
                    {
                        "title": "ソフトバンク、次世代AI基盤へ大型投資",
                        "published_at": "2026-11-20",
                        "provider": "共同通信社",
                        "chunk": "AIデータセンター整備を加速し、法人向け収益拡大を狙う。",
                    },
                ]
            return [
                {
                    "title": "ソフトバンク、次世代AI基盤へ大型投資",
                    "published_at": "2026-11-20",
                    "provider": "共同通信社",
                    "chunk": "AIデータセンター整備を加速し、法人向け収益拡大を狙う。",
                }
            ]

        llm_turn = {"n": 0}

        def mock_completion(**kwargs: Any) -> dict[str, Any]:
            llm_turn["n"] += 1
            n = llm_turn["n"]
            if n == 1:
                return _mock_response(
                    tool_calls=[_tool_call("tc_1", "ソフトバンク 決算 成長投資")]
                )
            if n == 2:
                return _mock_response(
                    tool_calls=[_tool_call("tc_2", "ソフトバンク リスク 懸念")]
                )
            if n == 3:
                return _mock_response(content="十分な記事が集まりました。")

            # 最終統合ターン（tools=None, response_format=json_object）
            self.assertIsNone(kwargs.get("tools"))
            self.assertEqual(kwargs.get("response_format"), {"type": "json_object"})
            payload = {
                "summary": "AIデータセンター投資による成長期待と設備負担懸念が交錯している [1][2]。",
                "positive_points": [
                    {
                        "title": "次世代AI基盤への大型投資",
                        "detail": "法人向け収益拡大に向けAIデータセンター整備を加速している [1]。",
                        "refs": [1, 99],  # 99 は存在しないので除去されるべき
                    }
                ],
                "negative_points": [
                    {
                        "title": "設備投資に伴う利益圧迫懸念",
                        "detail": "減価償却費の増加が短期的な利益を圧迫する可能性がある [2]。",
                        "refs": [],  # 空でも本文の [2] から補完されるべき
                    }
                ],
                "action_items": [
                    {
                        "title": "AI関連事業の収益化ペース",
                        "detail": "次期決算で法人向けAI売上の伸びと償却費負担のバランスに注目 [1][2]。",
                        "refs": [1, 2],
                    }
                ],
                # LLM が勝手に偽の sources を出しても無視されること
                "sources": [{"ref_id": 999, "provider": "偽ニュース", "title": "架空", "published_at": "2099-01-01"}],
            }
            return _mock_response(content=json.dumps(payload, ensure_ascii=False))

        events = list(
            run_company_agent(
                "ソフトバンク",
                mode="investor",
                max_steps=4,
                search_fn=mock_search,
                completion_fn=mock_completion,
            )
        )

        self.assertEqual(len(search_calls), 2)
        logs = [e for e in events if e["type"] == "log"]
        results = [e for e in events if e["type"] == "result"]
        self.assertGreaterEqual(len(logs), 5)
        self.assertEqual(len(results), 1)

        # 画面(web/static/app.js)が読む log イベントの形: action と message は必ずある
        for log in logs:
            self.assertIn(log["action"], {"think", "search", "fetch", "synthesize"})
            self.assertIsInstance(log["message"], str)
        # fetch には新しく付いた ref_id と累計が付き、最後の累計は sources の数と一致する
        fetches = [e for e in logs if e["action"] == "fetch"]
        new_refs = [r for e in fetches for r in e["new_refs"]]
        self.assertEqual(new_refs, [s["ref_id"] for s in results[0]["sources"]])
        self.assertEqual(fetches[-1]["total_refs"], len(results[0]["sources"]))

        result = results[0]
        self.assertEqual(result["mode"], "investor")
        self.assertEqual(result["company"], "ソフトバンク")

        # 重複排除により sources は 2 件、偽の 999 は含まれない
        self.assertEqual(len(result["sources"]), 2)
        self.assertEqual([s["ref_id"] for s in result["sources"]], [1, 2])
        self.assertEqual(result["sources"][0]["provider"], "共同通信社")
        self.assertEqual(result["sources"][1]["provider"], "時事通信社")

        # refs のサニタイズ確認
        self.assertEqual(result["data"]["positive_points"][0]["refs"], [1])
        self.assertEqual(result["data"]["negative_points"][0]["refs"], [2])
        self.assertEqual(result["data"]["action_items"][0]["refs"], [1, 2])

    def test_student_mode_second_angle_guard(self) -> None:
        """1回しか検索せずに終了しようとした場合、反対視点の追加検索が促されること."""
        queries_seen: list[str] = []

        def mock_search(query: str, date_from: str | None = None, limit: int = 5) -> list[dict[str, Any]]:
            queries_seen.append(query)
            return [
                {
                    "title": f"{query} に関する記事",
                    "published_at": "2026-11-10",
                    "provider": "共同通信社",
                    "chunk": f"{query} の詳細報道。",
                }
            ]

        turn = {"n": 0}

        def mock_completion(**kwargs: Any) -> dict[str, Any]:
            turn["n"] += 1
            if turn["n"] == 1:
                return _mock_response(tool_calls=[_tool_call("tc_1", "トヨタ 新規事業 人材")])
            if turn["n"] == 2:
                # ここで勝手に検索終了しようとする → ガードが差し戻すはず
                return _mock_response(content="これで分析します。")
            if turn["n"] == 3:
                # 差し戻しメッセージが入っていることを確認
                last_msg = kwargs["messages"][-1]["content"]
                self.assertIn("反対側の視点", last_msg)
                return _mock_response(tool_calls=[_tool_call("tc_2", "トヨタ 課題 構造変化")])
            if turn["n"] == 4:
                return _mock_response(content="両面揃いました。")
            return _mock_response(
                content=json.dumps(
                    {
                        "summary": "新規事業と業界構造変化の双方に直面している [1][2]。",
                        "positive_points": [{"title": "新規事業投資", "detail": "注力領域を拡大 [1]", "refs": [1]}],
                        "negative_points": [{"title": "構造変化への対応", "detail": "課題がある [2]", "refs": [2]}],
                        "action_items": [{"title": "変革期の人材育成について", "detail": "現場の裁量は？ [1][2]", "refs": [1, 2]}],
                    },
                    ensure_ascii=False,
                )
            )

        events = list(
            run_company_agent(
                "トヨタ",
                mode="student",
                max_steps=4,
                search_fn=mock_search,
                completion_fn=mock_completion,
            )
        )

        self.assertEqual(len(queries_seen), 2)
        result = [e for e in events if e["type"] == "result"][0]
        self.assertEqual(result["mode"], "student")
        self.assertEqual(len(result["sources"]), 2)

    def test_zero_articles_honest_response(self) -> None:
        """検索結果0件時にハルシネーションせず正直な結果を返すこと."""
        synthesis_called = {"flag": False}

        def mock_search(query: str, date_from: str | None = None, limit: int = 5) -> list[dict[str, Any]]:
            return []

        turn = {"n": 0}

        def mock_completion(**kwargs: Any) -> dict[str, Any]:
            if kwargs.get("tools") is None:
                synthesis_called["flag"] = True
            turn["n"] += 1
            if turn["n"] <= 2:
                return _mock_response(tool_calls=[_tool_call(f"tc_{turn['n']}", f"謎の企業{turn['n']}")])
            return _mock_response(content="見つかりませんでした。")

        events = list(
            run_company_agent(
                "存在しないテスト株式会社",
                mode="investor",
                max_steps=3,
                search_fn=mock_search,
                completion_fn=mock_completion,
            )
        )

        self.assertFalse(synthesis_called["flag"])
        result = [e for e in events if e["type"] == "result"][0]
        self.assertEqual(result["sources"], [])
        self.assertIn("見つかりませんでした", result["data"]["summary"])
        self.assertEqual(result["data"]["positive_points"], [])
        self.assertEqual(result["data"]["negative_points"], [])

    def test_json_fallback_and_response_format_retry(self) -> None:
        """response_format非対応時のリトライ＆コードフェンス付きJSON・破損テキスト両方を検証."""
        # 1. コードフェンス付きJSONのパース
        fenced = '以下が結果です:\n```json\n{"summary": "要約 [1]", "positive_points": [], "negative_points": [], "action_items": []}\n```'
        parsed = parse_and_normalize_report(
            fenced, company="テスト社", mode="investor", valid_ref_ids={1}
        )
        self.assertEqual(parsed["summary"], "要約 [1]")

        # 2. 完全破損テキストのフォールバック
        broken = parse_and_normalize_report(
            "これはJSONではない通常のテキストです。",
            company="テスト社",
            mode="investor",
            valid_ref_ids={1, 2},
        )
        self.assertIn("これはJSONではない", broken["summary"])
        self.assertIsInstance(broken["positive_points"], list)
        self.assertIsInstance(broken["negative_points"], list)
        self.assertIsInstance(broken["action_items"], list)

        # 3. response_format=json_object で失敗しても自動でリトライして成功すること
        def mock_search(query: str, date_from: str | None = None, limit: int = 5) -> list[dict[str, Any]]:
            return [
                {
                    "title": f"{query}ニュース",
                    "published_at": "2026-11-01",
                    "provider": "共同通信社",
                    "chunk": "記事本文",
                }
            ]

        synth_attempts = {"count": 0}
        step_calls = {"count": 0}

        def mock_completion(**kwargs: Any) -> dict[str, Any]:
            if kwargs.get("tools") is not None:
                step_calls["count"] += 1
                if step_calls["count"] == 1:
                    return _mock_response(tool_calls=[_tool_call("t1", "A社 成長")])
                if step_calls["count"] == 2:
                    return _mock_response(tool_calls=[_tool_call("t2", "A社 リスク")])
                return _mock_response(content="done")

            synth_attempts["count"] += 1
            if kwargs.get("response_format") is not None:
                raise RuntimeError("response_format json_object not supported")
            return _mock_response(
                content='```json\n{"summary": "リトライ成功 [1]", "positive_points": [{"title": "強み", "detail": "詳細 [1]", "refs": [1]}], "negative_points": [], "action_items": []}\n```'
            )

        events = list(
            run_company_agent(
                "A社",
                mode="investor",
                max_steps=3,
                search_fn=mock_search,
                completion_fn=mock_completion,
            )
        )
        self.assertEqual(synth_attempts["count"], 2)
        result = [e for e in events if e["type"] == "result"][0]
        self.assertEqual(result["data"]["summary"], "リトライ成功 [1]")

    def test_empty_company_and_max_steps_cap(self) -> None:
        empty_events = list(run_company_agent("   ", mode="investor"))
        result = [e for e in empty_events if e["type"] == "result"][0]
        self.assertEqual(result["company"], "")
        self.assertEqual(result["sources"], [])

        # max_steps=2 で毎回 tool_call が返っても 2 ステップで打ち切り最終統合に進む
        search_count = {"n": 0}

        def mock_search(query: str, date_from: str | None = None, limit: int = 5) -> list[dict[str, Any]]:
            search_count["n"] += 1
            return [
                {
                    "title": f"記事{search_count['n']}",
                    "published_at": "2026-11-05",
                    "provider": "共同通信社",
                    "chunk": "本文",
                }
            ]

        def mock_completion(**kwargs: Any) -> dict[str, Any]:
            if kwargs.get("tools") is not None:
                return _mock_response(tool_calls=[_tool_call("tc", f"B社 クエリ{search_count['n'] + 1}")])
            return _mock_response(
                content=json.dumps(
                    {
                        "summary": "上限到達後に統合完了 [1][2]",
                        "positive_points": [],
                        "negative_points": [],
                        "action_items": [],
                    },
                    ensure_ascii=False,
                )
            )

        events = list(
            run_company_agent(
                "B社",
                mode="investor",
                max_steps=2,
                search_fn=mock_search,
                completion_fn=mock_completion,
            )
        )
        self.assertEqual(search_count["n"], 2)
        result = [e for e in events if e["type"] == "result"][0]
        self.assertEqual(result["data"]["summary"], "上限到達後に統合完了 [1][2]")
        self.assertEqual(len(result["sources"]), 2)

    def test_search_error_recovery(self) -> None:
        """search_garanai が一時的に例外を投げてもクラッシュせず継続できること."""
        attempt = {"n": 0}

        def flaky_search(query: str, date_from: str | None = None, limit: int = 5) -> list[dict[str, Any]]:
            attempt["n"] += 1
            if attempt["n"] == 1:
                raise ConnectionError("temporary timeout")
            return [
                {
                    "title": "回復後に取得できた記事",
                    "published_at": "2026-11-25",
                    "provider": "共同通信社",
                    "chunk": "業績は堅調だが為替リスクが残る。",
                }
            ]

        turn = {"n": 0}

        def mock_completion(**kwargs: Any) -> dict[str, Any]:
            if kwargs.get("tools") is not None:
                turn["n"] += 1
                if turn["n"] == 1:
                    return _mock_response(tool_calls=[_tool_call("t1", "C社 業績")])
                if turn["n"] == 2:
                    return _mock_response(tool_calls=[_tool_call("t2", "C社 リスク")])
                return _mock_response(content="done")
            return _mock_response(
                content=json.dumps(
                    {
                        "summary": "堅調な業績と為替リスクが併存 [1]。",
                        "positive_points": [{"title": "堅調な業績", "detail": "業績は堅調 [1]", "refs": [1]}],
                        "negative_points": [{"title": "為替リスク", "detail": "為替変動が懸念 [1]", "refs": [1]}],
                        "action_items": [{"title": "為替前提の確認", "detail": "次期想定レートを確認 [1]", "refs": [1]}],
                    },
                    ensure_ascii=False,
                )
            )

        events = list(
            run_company_agent(
                "C社",
                mode="investor",
                max_steps=3,
                search_fn=flaky_search,
                completion_fn=mock_completion,
            )
        )
        result = [e for e in events if e["type"] == "result"][0]
        self.assertEqual(len(result["sources"]), 1)
        self.assertIn("為替リスク", result["data"]["summary"])

    def test_llm_error_reports_api_failure_instead_of_no_articles(self) -> None:
        """Step 1 の LLM 呼び出しが失敗したとき、0件誤認ではなく LLM エラーとして返すこと."""
        def failing_completion(**kwargs: Any) -> dict[str, Any]:
            raise RuntimeError("402 PaymentRequiredError: credits depleted")

        events = list(
            run_company_agent(
                "トヨタ自動車",
                mode="investor",
                max_steps=4,
                search_fn=lambda query, date_from=None, limit=5: [],
                completion_fn=failing_completion,
            )
        )
        result = [e for e in events if e["type"] == "result"][0]
        self.assertEqual(result["sources"], [])
        self.assertIn("LLM API", result["data"]["summary"])
        self.assertIn("402 PaymentRequiredError", result["data"]["action_items"][0]["detail"])

    def test_nested_json_inside_code_fence(self) -> None:
        """ネストした JSON オブジェクトを含むコードフェンスが正しく抽出できること."""
        fenced_nested = (
            "出力します:\n```json\n"
            '{"summary": "ネスト要約 [1]", '
            '"positive_points": [{"title": "強み", "detail": "詳細 [1]", "refs": [1]}], '
            '"negative_points": [], '
            '"action_items": [{"title": "注目", "detail": "確認点 [1]", "refs": [1]}]}\n'
            "```\n以上です。"
        )
        parsed = parse_and_normalize_report(
            fenced_nested, company="テスト社", mode="investor", valid_ref_ids={1}
        )
        self.assertEqual(parsed["summary"], "ネスト要約 [1]")
        self.assertEqual(len(parsed["positive_points"]), 1)
        self.assertEqual(parsed["positive_points"][0]["refs"], [1])


    def test_extract_json_object_edge_cases(self) -> None:
        """複数コードフェンス・ネストJSON・前後テキスト混在を正しく抽出できること."""
        # 1. 複数コードフェンス（例 + 本回答）: 貪欲マッチ回帰の防止
        two_fences = (
            'Here is an example: ```json\n{"example": 1}\n```\n'
            'And here is the real answer: ```json\n'
            '{"summary": "本回答 [1]", "positive_points": [{"title": "A", "detail": "B [1]", "refs": [1]}]}\n'
            "```"
        )
        parsed_two = _extract_json_object(two_fences)
        self.assertIsNotNone(parsed_two)
        assert parsed_two is not None
        self.assertEqual(parsed_two["summary"], "本回答 [1]")

        # 2. プレーン JSON
        plain = _extract_json_object('{"summary": "plain", "nested": {"k": "v"}}')
        self.assertEqual(plain, {"summary": "plain", "nested": {"k": "v"}})

        # 3. JSON の前後に文章や波括弧が混在
        with_prose = '前置き {not valid json} の後に {"summary": "抽出成功", "items": [{"a": 1}]} です。'
        parsed_prose = _extract_json_object(with_prose)
        self.assertEqual(parsed_prose, {"summary": "抽出成功", "items": [{"a": 1}]})

        # 4. JSON が全く含まれないテキスト
        self.assertIsNone(_extract_json_object("JSON は含まれません。"))

    def test_build_llm_error_result_data_truncation(self) -> None:
        """エラー詳細が 180 文字超のときに空白正規化＋切り詰めされること."""
        long_err = "ERR\n" + ("x" * 250)
        data = _build_llm_error_result_data("テスト社", long_err)
        detail = data["action_items"][0]["detail"]
        self.assertIn("ERR " + ("x" * 176) + "...", detail)
        self.assertNotIn("x" * 190, detail)


if __name__ == "__main__":
    unittest.main()
