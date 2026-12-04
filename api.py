"""【Backend B】UI が別スタック(Next.js 等)の場合の FastAPI + SSE ラッパー.

起動:
    uvicorn api:app --reload --port 8000
    → ブラウザで http://localhost:8000/ を開くと Web 画面(web/index.html)が表示される

エンドポイント:
    GET /                                    Web 画面(web/index.html)
    GET /static/...                          Web 画面の CSS / JS(web/static/)
    GET /health                              動作モード確認
    GET /presets                             デモ用プリセット企業 + モード別表示ラベル
    GET /analyze?company=トヨタ&mode=investor  エージェント実行(SSE)
    POST /ruby  {"texts": [...]}             画面の文字にふりがなを付けるための読み(furigana.py)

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
import time
from collections.abc import Callable, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from garanai_client import _config, int_env, make_search_fn
from schemas import MODE_LABELS, MODES, empty_result

logger = logging.getLogger("api")

try:
    from agent import run_company_agent  # Backend A

    AGENT_SOURCE = "agent.py"
except Exception as e:  # noqa: BLE001 - agent.py 未完成でも起動させる
    logger.warning("agent.py を読み込めないため簡易エージェントを使用します: %s", e)
    run_company_agent = None  # type: ignore[assignment]
    AGENT_SOURCE = "fallback"


@asynccontextmanager
async def _lifespan(_app: FastAPI):  # type: ignore[no-untyped-def]
    # ふりがなの解析器を起動時に1回だけ作っておく(初回の要求が遅くならないように)
    try:
        from furigana import warm_up

        if not warm_up():
            logger.info("fugashi / unidic-lite がないため、ふりがなは使えません(ほかの機能は動きます)")
    except Exception:  # ふりがなの準備に失敗しても API は起動させる
        logger.exception("ふりがなの準備に失敗しました")
    yield


app = FastAPI(title="GaranScope API", lifespan=_lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Web 画面(web/index.html + web/static/app.js + web/static/style.css)
# ---------------------------------------------------------------------------

WEB_DIR = Path(__file__).resolve().parent / "web"
# web/ を同梱し忘れたときに、リクエスト時の 500 ではなく起動時に気づけるようにする
if not (WEB_DIR / "index.html").is_file():
    raise RuntimeError(f"Web 画面が見つかりません: {WEB_DIR / 'index.html'}(api.py と web/ を一緒に配置してください)")

# LLM の出力は app.js で textContent として描画する。そのうえで CSP によって
# インライン/外部スクリプトを禁止し、万一 HTML が混入しても実行されないようにする。
WEB_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' https://fonts.googleapis.com; "
    "font-src https://fonts.gstatic.com; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "form-action 'none'; "
    "frame-ancestors 'none'"
)
# HTML / CSS / JS に共通のヘッダー。CSP は文書(HTML)にだけ効くので WEB_HEADERS で足す
_WEB_COMMON_HEADERS = {
    "Cache-Control": "no-cache",  # デモ・開発用。本番でアセットに指紋を付けるなら max-age にする
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
WEB_HEADERS = {**_WEB_COMMON_HEADERS, "Content-Security-Policy": WEB_CSP}

# nosniff を付けるので、OS の mimetypes 設定に頼らず charset まで明示する
_WEB_STATIC_TYPES = {
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
}


class _WebStatic(StaticFiles):
    """web/static/ の CSS / JS を返す。Content-Type を明示し、共通ヘッダーを付ける."""

    async def get_response(self, path, scope):  # type: ignore[no-untyped-def]
        # StaticFiles は Response オブジェクトを返してから送信を始めるので、ここでヘッダーを書き換えられる
        response = await super().get_response(path, scope)
        response.headers.update(_WEB_COMMON_HEADERS)
        content_type = _WEB_STATIC_TYPES.get(Path(path).suffix)
        if content_type:
            response.headers["Content-Type"] = content_type
        return response


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html", media_type="text/html; charset=utf-8", headers=WEB_HEADERS)


app.mount("/static", _WebStatic(directory=WEB_DIR / "static"), name="static")


@app.get("/health")
def health() -> dict[str, Any]:
    return {"ok": True, "use_mock": _config()["use_mock"], "agent": AGENT_SOURCE}


@app.get("/presets")
def presets() -> dict[str, Any]:
    from mock_data import DEMO_COMPANIES

    return {"companies": DEMO_COMPANIES, "labels": MODE_LABELS}


# ---------------------------------------------------------------------------
# ふりがな(Web 画面の「読みやすさ」設定)
# ---------------------------------------------------------------------------

# 1回の要求の上限。結果画面の文字は多くても数千字なので、それに余裕を持たせた値にする。
# 解析は CPU を使うので、大きな要求で /analyze などを待たせないよう小さめにしている。
RUBY_MAX_TEXTS = 200
RUBY_MAX_CHARS = 8000


class RubyRequest(BaseModel):
    texts: list[str] = Field(..., max_length=RUBY_MAX_TEXTS)


@app.post("/ruby")
def ruby(req: RubyRequest) -> JSONResponse:
    """画面に出している文字(分析結果・見出し)を区切り、漢字の部分に読みを付けて返す.

    返す形: {"results": [[{"text": "調", "ruby": "しら", "hard": false}, {"text": "べる"}], ...]}
    hard は小学校で習わない漢字を含むか。どこまで読みを出すかは画面側で選ぶ。
    """
    # 文の数の上限は RubyRequest(Field の max_length)で、合計の文字数はここで確かめる
    total_chars = sum(len(t) for t in req.texts)
    if total_chars > RUBY_MAX_CHARS:
        raise HTTPException(413, f"文字数が多すぎます(合計 {RUBY_MAX_CHARS} 文字まで)")
    started = time.perf_counter()
    try:
        from furigana import FuriganaBusy, ruby_segments_many

        # 解析器は1つだけで、ロックで1つずつ使う。順番を待ちきれないときは 503 で返す
        results = ruby_segments_many(req.texts)
    except ImportError:
        raise HTTPException(503, "ふりがなには fugashi と unidic-lite が必要です(pip install -r requirements.txt)") from None
    except FuriganaBusy:
        raise HTTPException(503, "ふりがなの処理が混み合っています。少し待ってから試してください", headers={"Retry-After": "2"}) from None
    # 処理時間だけを記録する(文字そのものは記録しない)
    logger.info("ruby: %d texts / %d chars in %.0f ms", len(req.texts), total_chars, (time.perf_counter() - started) * 1000)
    # 分析結果の文字を含むので保存させない
    return JSONResponse({"results": results}, headers={"Cache-Control": "no-store"})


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


# モードごとの検索期間(日数)。None は期間を絞らない。
# 投資家: 古い決算記事が関連度上位に来るのを防ぎ、直近の材料に集中する。
# 就活生: 企業の歴史や長期の取り組みも見たいので全期間。
SEARCH_WINDOW_DAYS: dict[str, int | None] = {"investor": 365, "student": None}

# エージェントの検索ステップ数の上限(agent.py の既定は 4)。
# LLM 呼び出しは 1 ステップごとに順番に行われるため、減らすほど応答が速くなる。
# 2 あれば「追い風」と「向かい風」を 1 回ずつ検索できる。AGENT_MAX_STEPS で変更可(1〜4 に丸める)。
AGENT_MAX_STEPS = int_env("AGENT_MAX_STEPS", 2, lo=1, hi=4)


def _sse(company: str, mode: str) -> Iterator[str]:
    got_result = False
    if run_company_agent is None and not _config()["use_mock"]:
        # 本物の記事を加工せず並べることになるため、簡易エージェントは使わない
        yield f"data: {json.dumps(empty_result(company, mode, 'agent.py が未接続です（本番データでは簡易モードを使用しません）。'), ensure_ascii=False)}\n\n"
        return
    agent = run_company_agent or _fallback_agent
    search_fn = make_search_fn(SEARCH_WINDOW_DAYS.get(mode))
    try:
        for event in agent(company, mode, max_steps=AGENT_MAX_STEPS, search_fn=search_fn):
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


def _fallback_agent(
    company: str, mode: str = "investor", max_steps: int | None = None, *, search_fn: Callable[..., list[dict]] | None = None
) -> Iterator[dict]:
    max_steps = max_steps if max_steps is not None else AGENT_MAX_STEPS
    search = search_fn or make_search_fn(None)
    sources: dict[tuple[str, str, str], int] = {}
    source_list: list[dict] = []
    buckets: list[list[dict]] = []

    # max_steps を超える検索はしない(既定 2 なら「追い風」と「向かい風」を 1 回ずつ)
    for step, words in enumerate(_FALLBACK_QUERIES[mode][: max(1, max_steps)], 1):
        query = f"{company} {words}"
        yield {"type": "log", "step": step, "action": "search", "message": f"GaranAI検索: 『{query}』"}
        arts = search(query, limit=4)
        known_before = len(source_list)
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
        yield {"type": "log", "step": step, "action": "fetch", "message": f"{len(arts)}件取得",
               "new_refs": [s["ref_id"] for s in source_list[known_before:]], "total_refs": len(source_list)}
        buckets.append(points)

    yield {"type": "log", "step": len(buckets) + 1, "action": "synthesize", "message": "結果を統合中（簡易モード）"}
    if not source_list:
        yield empty_result(company, mode, "該当する報道データが見つかりませんでした。")
        return

    pos = buckets[0][:3]
    neg = buckets[1][:3] if len(buckets) > 1 else []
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
