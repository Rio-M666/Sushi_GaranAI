"""【Backend B】UI が別スタック(Next.js 等)の場合の FastAPI + SSE ラッパー.

起動:
    uvicorn api:app --reload --port 8000
    → ブラウザで http://localhost:8000/ を開くと Web 画面(web/index.html)が表示される

エンドポイント:
    GET /                                    Web 画面(web/index.html)
    GET /health                              動作モード確認
    GET /presets                             デモ用プリセット企業 + モード別表示ラベル
    GET /analyze?company=トヨタ&mode=investor  エージェント実行(SSE)

/analyze の SSE は agent.run_company_agent の yield をそのまま 1 イベント = 1 行の
``data: {json}`` で流す。最後に result(エラー時は error → result)が届いたら終了。

    const es = new EventSource(`/analyze?company=${c}&mode=${m}`);
    es.onmessage = (e) => { const ev = JSON.parse(e.data); ... if (ev.type === "result") es.close(); };

agent.py(Backend A)がまだ無い/import できない間は、USE_MOCK=true のときだけ
モック記事から結果を組み立てる簡易エージェントで代用する(UI 開発を止めないため)。

GaranAI 利用ルールへの対応:
- 検索結果(記事本文)をそのまま返すエンドポイントは置かない(二次利用の禁止)。
- 簡易エージェントは記事を並べるだけなので、本物のデータ(USE_MOCK=false)では動かさない。
- 記事や結果をキャッシュ・保存しない(Cache-Control: no-store)。
"""
from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse

from garanai_client import _config, search_garanai  # search_garanai は簡易エージェント(モック)用
from schemas import MODE_LABELS, MODES, empty_result

logger = logging.getLogger("api")

try:
    from agent import run_company_agent  # Backend A

    AGENT_SOURCE = "agent.py"
except Exception as e:  # noqa: BLE001 - agent.py 未完成でも起動させる
    logger.warning("agent.py を読み込めないため簡易エージェントを使用します: %s", e)
    run_company_agent = None  # type: ignore[assignment]
    AGENT_SOURCE = "fallback"

app = FastAPI(title="GaranScope API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET"],
    allow_headers=["*"],
)


WEB_DIR = Path(__file__).resolve().parent / "web"


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/health")
def health() -> dict[str, Any]:
    return {"ok": True, "use_mock": _config()["use_mock"], "agent": AGENT_SOURCE}


@app.get("/presets")
def presets() -> dict[str, Any]:
    from mock_data import DEMO_COMPANIES

    return {"companies": DEMO_COMPANIES, "labels": MODE_LABELS}


@app.get("/analyze")
def analyze(
    company: str = Query(..., min_length=1, max_length=100),
    mode: str = "investor",
) -> StreamingResponse:
    if mode not in MODES:
        raise HTTPException(400, f"mode は {MODES} のいずれかです")
    return StreamingResponse(
        _sse(company.strip(), mode),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


def _sse(company: str, mode: str) -> Iterator[str]:
    got_result = False
    if run_company_agent is None and not _config()["use_mock"]:
        # 本物の記事を加工せず並べることになるため、簡易エージェントは使わない
        yield f"data: {json.dumps(empty_result(company, mode, 'agent.py が未接続です（本番データでは簡易モードを使用しません）。'), ensure_ascii=False)}\n\n"
        return
    agent = run_company_agent or _fallback_agent
    try:
        for event in agent(company, mode):
            if event.get("type") == "result":
                got_result = True
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
    except Exception as e:  # noqa: BLE001
        logger.exception("agent failed")
        yield f"data: {json.dumps({'type': 'error', 'message': str(e)}, ensure_ascii=False)}\n\n"
    if not got_result:  # UI が必ず描画できるよう、結果イベントを保証する
        fallback = empty_result(company, mode, "分析中にエラーが発生しました。時間をおいて再実行してください。")
        yield f"data: {json.dumps(fallback, ensure_ascii=False)}\n\n"


# ---------------------------------------------------------------------------
# agent.py 完成までの代用エージェント(LLM 不使用・検索結果を並べるだけ)
# ※ USE_MOCK=true(架空の記事)のときだけ使う。本物の GaranAI データには使わない。
# ---------------------------------------------------------------------------

_FALLBACK_QUERIES = {
    "investor": ("決算 業績 成長投資 提携", "リスク 規制 競合 業績懸念"),
    "student": ("注力事業 新規取り組み 働き方 組織", "課題 逆風 業界の構造変化"),
}


def _fallback_agent(company: str, mode: str = "investor", max_steps: int = 4) -> Iterator[dict]:
    sources: dict[tuple[str, str, str], int] = {}
    source_list: list[dict] = []
    buckets: list[list[dict]] = []

    for step, words in enumerate(_FALLBACK_QUERIES[mode], 1):
        query = f"{company} {words}"
        yield {"type": "log", "step": step, "action": "search", "message": f"GaranAI検索: 『{query}』"}
        arts = search_garanai(query, limit=4)
        yield {"type": "log", "step": step, "action": "fetch", "message": f"{len(arts)}件取得"}
        points = []
        for a in arts:
            key = (a["provider"], a["title"], a["published_at"])
            if key in sources:  # 別の観点で既出の記事は重複表示しない
                continue
            if key not in sources:
                sources[key] = len(sources) + 1
                source_list.append({"ref_id": sources[key], "provider": a["provider"],
                                    "title": a["title"], "published_at": a["published_at"]})
            ref = sources[key]
            points.append({"title": a["title"][:30], "detail": f"{a['chunk'][:80]} [{ref}]", "refs": [ref]})
        buckets.append(points)

    yield {"type": "log", "step": 3, "action": "synthesize", "message": "結果を統合中（簡易モード）"}
    if not source_list:
        yield empty_result(company, mode, "該当する報道データが見つかりませんでした。")
        return

    pos, neg = buckets[0][:3], buckets[1][:3]
    q = "注目ポイント" if mode == "investor" else "逆質問"
    yield {
        "type": "result",
        "mode": mode,
        "company": company,
        "data": {
            "summary": f"【簡易モード: agent.py 未接続】{company}に関する報道を{len(source_list)}件取得しました。",
            "positive_points": pos,
            "negative_points": neg,
            "action_items": [
                {"title": f"{q}{i}", "detail": f"「{p['title']}」の今後について [{p['refs'][0]}]", "refs": p["refs"]}
                for i, p in enumerate((pos + neg)[:3], 1)
            ],
        },
        "sources": source_list,
    }
