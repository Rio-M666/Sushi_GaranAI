"""【Backend B】GaranAI API 接続・正規化・モック切替.

公開関数は PLAN.md §4.1 の契約どおり ``search_garanai`` のみ。

    search_garanai(query, date_from=None, limit=5) -> list[Article]

- ``USE_MOCK=true`` のときはメモリ上のダミー記事を返す(ネットワーク不要)。
- 実 API の応答はどんな形でも 4 キー(title / published_at / provider / chunk)
  + 任意 url に正規化して返す。
- GaranAI 利用ルール(ハッカソン):
  * 蓄積・キャッシュの禁止: 記事は呼び出しごとに都度 API から取得し、メモリ上でのみ扱う。
    ファイル・DB・メモリキャッシュ(lru_cache / st.cache_data 等)に保存しない。
    ※ 保持するのは認証トークンだけ(記事データではない)。
  * 二次利用の禁止: 取得した記事をそのまま／翻訳・要約・翻案して提供したり、
    テンプレートに流し込んで表示したりしない。複数記事を根拠にアプリ独自の分析として提示する。
  * 学習の禁止: 取得結果で基盤モデルを学習・ファインチューニングしない(RAG 利用のみ)。
- 失敗してもエージェントを止めないよう、例外は投げずに空リストを返す
  (``GARANAI_RAISE=true`` で例外を投げるデバッグモード)。

当日 API 仕様が判明したら、下の「実 API 設定」セクションだけ直せばよい。

CLI(実データ探索用):
    python garanai_client.py "トヨタ 決算"            # 正規化後の結果
    python garanai_client.py "トヨタ 決算" --raw      # API の生レスポンス
    python garanai_client.py "トヨタ 決算" --from 2026-06-01 --limit 10
"""
from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any

import httpx
from dotenv import load_dotenv

from schemas import Article

load_dotenv()
logger = logging.getLogger("garanai_client")

# ===========================================================================
# 実 API 設定(当日の仕様に合わせてここを調整)
# ===========================================================================

def _env_bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


def _config() -> dict[str, Any]:
    # テストや Streamlit から環境変数を切り替えられるよう、毎回読む
    return {
        "use_mock": _env_bool("USE_MOCK", True),
        "raise_errors": _env_bool("GARANAI_RAISE", False),
        "url": (os.getenv("GARANAI_API_URL") or "https://api.garanai.net/v1/rag/search").strip(),
        "api_key": os.getenv("GARANAI_API_KEY", "").strip(),
        # "Authorization" なら "Bearer <key>"、それ以外("x-api-key" 等)ならキーそのまま
        "auth_header": os.getenv("GARANAI_AUTH_HEADER", "Authorization").strip(),
        "timeout": float(os.getenv("GARANAI_TIMEOUT", "15")),
        # OAuth2 client credentials(client_id / client_secret 方式の場合)
        "client_id": os.getenv("GARANAI_CLIENT_ID", "").strip(),
        "client_secret": os.getenv("GARANAI_CLIENT_SECRET", "").strip(),
        "token_url": (os.getenv("GARANAI_TOKEN_URL") or "https://idcs-47012173cd0e43aa84f5927c17222369.ap-westtokyo-idcs-1.identity.oci.svcl.jp/oauth2/v1/token").strip(),
        "scope": (os.getenv("GARANAI_SCOPE") or "dep-beta:rag-data-api:call").strip(),
    }


# アクセストークンのメモリキャッシュ(ファイルには保存しない)
_token_cache: dict[str, Any] = {"token": None, "expires_at": 0.0}


def _get_access_token(cfg: dict[str, Any]) -> str:
    """client_id / client_secret からアクセストークンを取得(期限内は再利用)."""
    import time

    if _token_cache["token"] and time.time() < _token_cache["expires_at"] - 30:
        return _token_cache["token"]
    if not cfg["token_url"]:
        raise RuntimeError("GARANAI_TOKEN_URL が未設定です")
    data = {"grant_type": "client_credentials"}
    if cfg["scope"]:
        data["scope"] = cfg["scope"]
    with httpx.Client(timeout=cfg["timeout"]) as client:
        # 一般的な2方式(Basic 認証 / ボディに id・secret)を順に試す
        resp = client.post(cfg["token_url"], data=data, auth=(cfg["client_id"], cfg["client_secret"]))
        if resp.status_code in (400, 401):
            resp = client.post(cfg["token_url"], data={
                **data, "client_id": cfg["client_id"], "client_secret": cfg["client_secret"]})
    resp.raise_for_status()
    body = resp.json()
    token = body.get("access_token") or body.get("token") or body.get("accessToken")
    if not token:
        raise RuntimeError(f"トークン応答に access_token がありません: {list(body)}")
    _token_cache["token"] = token
    _token_cache["expires_at"] = time.time() + float(body.get("expires_in", 3600))
    return token


# レスポンス中の記事配列が入っていそうなキー(先頭から順に探す。ネストも可)
LIST_KEYS = ("r", "results", "articles", "items", "documents", "data", "hits", "chunks", "records")

# 各正規化キーに対応しうるフィールド名(先頭優先。"a.b" はネスト)
FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "title": ("fld.t", "title", "headline", "article_title", "metadata.title", "document.title"),
    "published_at": (
        "fld.pub",
        "published_at", "publishedAt", "published_date", "publish_date", "pub_date",
        "date", "datetime", "created_at", "metadata.published_at", "metadata.date",
        "document.published_at",
    ),
    "provider": (
        "fld.src.name",
        "provider", "source", "publisher", "media", "media_name", "source_name",
        "provider_name", "company", "metadata.provider", "metadata.source",
        "document.provider",
    ),
    "chunk": (
        "fld.b", "chunk", "text", "content", "body", "snippet", "summary", "passage",
        "page_content", "metadata.chunk", "document.text",
    ),
    "url": ("fld.src.url", "url", "link", "article_url", "source_url", "metadata.url", "document.url"),
}

MAX_CHUNK_CHARS = 1200  # LLM へ渡すトークン量を抑える
# int_env は直後の MAX_LIMIT の計算(import 時)で使うので、この位置より下に移さないこと
def int_env(name: str, default: int, *, lo: int, hi: int) -> int:
    """環境変数を整数として読み、lo〜hi に丸める.

    未設定・数字でない値のときは default を使う(起動時に ValueError で落ちないように)。
    lo より小さい値は lo に、hi より大きい値は hi に切り詰める。
    """
    raw = os.getenv(name)
    try:
        value = int(raw) if raw not in (None, "") else default
    except ValueError:
        logger.warning("%s=%r は整数ではないため既定値 %d を使います", name, raw, default)
        value = default
    return max(lo, min(value, hi))


# 1 回の検索で取る最大件数(従来は 20)。LLM に渡す量を抑えて応答を速くするため既定 5 に下げた。
# GARANAI_MAX_LIMIT で変更可。上限は従来どおり 20(設定ミスでトークン量や待ち時間が膨らまないように)
MAX_LIMIT = int_env("GARANAI_MAX_LIMIT", 5, lo=1, hi=20)


# ===========================================================================
# 公開関数
# ===========================================================================

def search_garanai(
    query: str,
    date_from: str | None = None,
    limit: int = 5,
) -> list[Article]:
    """GaranAI を検索し、4 キー(+任意 url)に正規化した記事リストを返す.

    Args:
        query: 検索クエリ(例: "トヨタ 決算 設備投資")
        date_from: この日付以降の記事に絞る "YYYY-MM-DD"(None なら制限なし)
        limit: 最大件数(1〜MAX_LIMIT に丸める。既定 5)
    """
    query = (query or "").strip()
    if not query:
        return []
    limit = max(1, min(int(limit or 5), MAX_LIMIT))
    date_from = _normalize_date(date_from) if date_from else None

    cfg = _config()
    try:
        if cfg["use_mock"]:
            from mock_data import mock_search  # 実 API 時は読み込まない

            articles = mock_search(query, date_from, limit)
        else:
            raw = _request(cfg, query, date_from, limit)
            articles = normalize_response(raw)
            if date_from:  # API 側が日付フィルタ非対応でも効くように
                articles = [a for a in articles if not a["published_at"] or a["published_at"] >= date_from]
        return _dedupe(articles)[:limit]
    except Exception as e:  # エージェントを止めない
        logger.warning("search_garanai failed (query=%r): %s", query, e)
        if cfg["raise_errors"]:
            raise
        return []


def make_search_fn(recent_days: int | None) -> Callable[..., list[Article]]:
    """検索期間を「直近 recent_days 日」に制限した search_garanai を返す.

    - recent_days=None なら期間を絞らない(search_garanai そのもの)。
    - 呼び出し側の date_from が無い、または制限より古い場合は、直近 recent_days 日の
      開始日に置き換える。制限より新しい date_from はそのまま使う。

    api.py がモードごとに agent.run_company_agent(search_fn=...) へ渡す。
    """
    if not recent_days:
        return search_garanai

    def _search(query: str, date_from: str | None = None, limit: int = MAX_LIMIT) -> list[Article]:
        floor = (date.today() - timedelta(days=recent_days)).isoformat()
        # _normalize_date は読めない日付に空文字を返す。空文字は floor より小さいので floor が使われる
        given = (_normalize_date(date_from) if date_from else "") or ""
        return search_garanai(query, max(given, floor), limit)

    _search.__name__ = f"search_garanai_recent_{recent_days}d"
    return _search


# ===========================================================================
# 実 API リクエスト
# ===========================================================================

def _request(cfg: dict[str, Any], query: str, date_from: str | None, limit: int) -> Any:
    """GaranAI RAG データ API (POST /v1/rag/search) を呼ぶ.

    仕様: https://api.garanai.net/beta-docs/rag-search/
    リクエストのキーは短縮名のみ受け付ける(q / l / srt / flt.si など)。
    """
    if not cfg["url"]:
        raise RuntimeError("GARANAI_API_URL が未設定です(USE_MOCK=true でモック動作)")

    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    if cfg["client_id"] and cfg["client_secret"]:
        headers["Authorization"] = f"Bearer {_get_access_token(cfg)}"
    elif cfg["api_key"]:
        header = cfg["auth_header"]
        headers[header] = f"Bearer {cfg['api_key']}" if header.lower() == "authorization" else cfg["api_key"]

    body: dict[str, Any] = {
        "q": query[:500],
        "l": limit,
        "srt": os.getenv("GARANAI_SORT", "rel"),  # rel=関連度 / pd=新しい順 / pa=古い順
        "fld": ["t", "b", "pub", "src.name", "src.url"],
    }
    if date_from:
        body["flt"] = {"si": f"{date_from}T00:00:00Z"}

    with httpx.Client(timeout=cfg["timeout"]) as client:
        resp = client.post(cfg["url"], json=body, headers=headers)
        if resp.status_code == 401 and cfg["client_id"]:  # トークン失効 → 1 回だけ取り直す
            _token_cache["token"] = None
            headers["Authorization"] = f"Bearer {_get_access_token(cfg)}"
            resp = client.post(cfg["url"], json=body, headers=headers)
    if resp.status_code >= 400:
        raise RuntimeError(f"GaranAI API {resp.status_code}: {resp.text[:300]}")
    return resp.json()


# ===========================================================================
# 正規化
# ===========================================================================

def normalize_response(raw: Any) -> list[Article]:
    """API の生レスポンス(形式不問)を Article のリストに変換する."""
    items = _find_list(raw)
    out: list[Article] = []
    for item in items:
        if isinstance(item, dict):
            art = normalize_article(item)
            if art:
                out.append(art)
    return out


def normalize_article(item: dict[str, Any]) -> Article | None:
    title = _clean_text(_pick(item, "title"))
    chunk = _clean_text(_pick(item, "chunk"))
    if not title and not chunk:
        return None
    provider = _pick(item, "provider")
    if isinstance(provider, dict):  # {"name": "共同通信社"} 形式
        provider = provider.get("name") or provider.get("title")
    art: Article = {
        "title": title or chunk[:40] + "…",
        "published_at": _normalize_date(_pick(item, "published_at")),
        "provider": _clean_text(provider) or "提供元不明",
        "chunk": _truncate(chunk or title, MAX_CHUNK_CHARS),
    }
    url = _pick(item, "url")
    if isinstance(url, str) and url.startswith("http"):
        art["url"] = url
    return art


def _find_list(raw: Any, depth: int = 0) -> list[Any]:
    if isinstance(raw, list):
        return raw
    if not isinstance(raw, dict) or depth > 3:
        return []
    for key in LIST_KEYS:
        if key in raw:
            found = _find_list(raw[key], depth + 1)
            if found:
                return found
    # 既知キーがなければ、最初に見つかった dict のリストを使う
    for value in raw.values():
        if isinstance(value, list) and value and isinstance(value[0], dict):
            return value
    return []


def _get_path(item: dict[str, Any], path: str) -> Any:
    cur: Any = item
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _pick(item: dict[str, Any], field: str) -> Any:
    for path in FIELD_ALIASES[field]:
        value = _get_path(item, path)
        if value not in (None, "", [], {}):
            return value
    return None


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        value = " ".join(str(v) for v in value)
    text = re.sub(r"<[^>]+>", "", str(value))  # ハイライト用 HTML タグ除去
    return re.sub(r"\s+", " ", text).strip()


def _truncate(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n] + "…"


def _normalize_date(value: Any) -> str:
    """様々な日付表現を "YYYY-MM-DD" に揃える。解釈できなければ空文字."""
    if value in (None, ""):
        return ""
    if isinstance(value, (int, float)):  # UNIX 秒 / ミリ秒
        ts = value / 1000 if value > 1e11 else value
        return datetime.fromtimestamp(ts).date().isoformat()
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    s = str(value).strip()
    m = re.match(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})", s)
    if m:
        y, mo, d = (int(x) for x in m.groups())
        return f"{y:04d}-{mo:02d}-{d:02d}"
    m = re.match(r"(\d{4})(\d{2})(\d{2})", s)
    if m:
        return "-".join(m.groups())
    return ""


def _dedupe(articles: list[Article]) -> list[Article]:
    seen: set[tuple[str, str, str]] = set()
    out: list[Article] = []
    for a in articles:
        key = (a["provider"], a["title"], a["published_at"])
        if key not in seen:
            seen.add(key)
            out.append(a)
    return out


# ===========================================================================
# CLI(実データ探索・デモ企業選定用)
# ===========================================================================

if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(description="GaranAI 検索の動作確認")
    parser.add_argument("query")
    parser.add_argument("--from", dest="date_from")
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--raw", action="store_true", help="正規化前の生レスポンスを表示")
    args = parser.parse_args()

    if args.raw:
        cfg = _config()
        print(json.dumps(_request(cfg, args.query, args.date_from, args.limit), ensure_ascii=False, indent=2))
    else:
        os.environ.setdefault("GARANAI_RAISE", "true")
        results = search_garanai(args.query, args.date_from, args.limit)
        print(f"mode={'MOCK' if _config()['use_mock'] else 'REAL'}  hits={len(results)}")
        for i, a in enumerate(results, 1):
            print(f"[{i}] {a['published_at']} {a['provider']} | {a['title']}")
            print(f"    {a['chunk'][:100]}")
