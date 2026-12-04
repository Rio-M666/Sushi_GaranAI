"""【共通契約】GaranScope の入出力型定義.

PLAN.md §4 のインターフェース契約をコードで表現したもの。
Backend A / Backend B / UI の全員がこのファイルを参照する。
変更する場合は必ず全員に共有すること。
"""
from __future__ import annotations

from typing import Literal, TypedDict

# ---------------------------------------------------------------------------
# 4.1 garanai_client.search_garanai の返り値
# ---------------------------------------------------------------------------


class _ArticleRequired(TypedDict):
    title: str
    published_at: str  # "YYYY-MM-DD"
    provider: str  # 例: "共同通信社"
    chunk: str  # 記事本文チャンク


class Article(_ArticleRequired, total=False):
    url: str  # 任意


# ---------------------------------------------------------------------------
# 4.2 agent.run_company_agent が yield するイベント
# ---------------------------------------------------------------------------

Mode = Literal["investor", "student"]
LogAction = Literal["think", "search", "fetch", "synthesize"]
MODES: tuple[str, ...] = ("investor", "student")


class LogEvent(TypedDict):
    type: Literal["log"]
    step: int
    action: LogAction
    message: str


class Point(TypedDict):
    title: str
    detail: str
    refs: list[int]


class ResultData(TypedDict):
    summary: str
    positive_points: list[Point]
    negative_points: list[Point]
    action_items: list[Point]


class Source(TypedDict):
    ref_id: int
    provider: str
    title: str
    published_at: str


class ResultEvent(TypedDict):
    type: Literal["result"]
    mode: Mode
    company: str
    data: ResultData
    sources: list[Source]


class ErrorEvent(TypedDict):
    """api.py が SSE で返すエラーイベント(エージェント例外時)."""

    type: Literal["error"]
    message: str


AgentEvent = LogEvent | ResultEvent | ErrorEvent


# ---------------------------------------------------------------------------
# 4.3 UI 表示ラベル(JSON 構造は共通、見出しだけ切り替える)
# ---------------------------------------------------------------------------

MODE_LABELS: dict[str, dict[str, str]] = {
    "investor": {
        "mode_name": "📈 投資家モード",
        "summary": "企業の現在地サマリー",
        "positive_points": "強気材料（追い風・成長ドライバー）",
        "negative_points": "弱気材料（リスク・懸念点）",
        "action_items": "次の決算・株価の注目ポイント3選",
    },
    "student": {
        "mode_name": "🎓 就活生モード",
        "summary": "ニュースから見る企業の現在地",
        "positive_points": "公式HPの奥にある強み・注力領域",
        "negative_points": "知っておくべき課題・逆風のリアル",
        "action_items": "面接で刺さる「鋭い逆質問」3選",
    },
}


def empty_result(company: str, mode: str, message: str) -> ResultEvent:
    """検索0件・エラー時に UI がそのまま描画できる安全な結果イベント."""
    return {
        "type": "result",
        "mode": mode,  # type: ignore[typeddict-item]
        "company": company,
        "data": {
            "summary": message,
            "positive_points": [],
            "negative_points": [],
            "action_items": [],
        },
        "sources": [],
    }
