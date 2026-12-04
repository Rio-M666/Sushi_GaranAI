"""Backend A: GaranScope エージェント本体（Tool Calling ループ・出典自動採番・JSON生成）."""

from __future__ import annotations

import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator

from prompts import (
    AGENT_TOOLS,
    MODE_LABELS,
    build_initial_user_prompt,
    build_second_angle_prompt,
    build_synthesis_prompt,
    build_system_prompt,
    normalize_mode,
)

DEFAULT_LLM_MODEL = "gpt-4o-mini"
DEFAULT_MAX_CHUNK_CHARS = 1200
MAX_LIMIT_PER_SEARCH = 10
MIN_REQUIRED_SEARCHES = 2
# 1 回の応答で両面を検索し、出典がこの件数以上集まったら、次の検索判断を省いてまとめへ進む
EARLY_SYNTHESIS_MIN_SOURCES = 4

SearchFn = Callable[..., list[dict[str, Any]]]
CompletionFn = Callable[..., Any]

_ENV_LOADED = False
_REF_PATTERN = re.compile(r"\[(\d+)\]")


def _load_dotenv_if_available() -> None:
    """python-dotenv が利用可能な場合のみ .env を読み込む（1回のみ）."""
    global _ENV_LOADED
    if _ENV_LOADED:
        return
    _ENV_LOADED = True
    try:
        from dotenv import load_dotenv  # type: ignore[import-not-found]
    except ImportError:
        return
    load_dotenv()


def _resolve_search_fn(search_fn: SearchFn | None) -> SearchFn:
    """検索関数を解決する（未指定時は Backend B の garanai_client.search_garanai を遅延インポート）."""
    if search_fn is not None:
        return search_fn
    try:
        from garanai_client import search_garanai  # type: ignore[import-not-found]
    except ImportError as exc:
        raise ImportError(
            "Backend B の `garanai_client.py` が見つかりません。"
            "結合前に単体テストする場合は `search_fn=` を渡してください。"
        ) from exc
    return search_garanai


@dataclass
class SourceRegistry:
    """取得記事をメモリ上で管理し、(provider, title, published_at) で重複排除・ref_id 採番を行う."""

    _key_to_ref_id: dict[tuple[str, str, str], int] = field(default_factory=dict)
    _sources: list[dict[str, Any]] = field(default_factory=list)
    _chunks_by_ref_id: dict[int, list[str]] = field(default_factory=dict)

    @property
    def count(self) -> int:
        return len(self._sources)

    @property
    def ref_ids(self) -> list[int]:
        return [s["ref_id"] for s in self._sources]

    def register(self, article: dict[str, Any]) -> tuple[int, bool]:
        """記事を登録して (ref_id, is_new) を返す."""
        provider = str(article.get("provider") or "不明").strip()
        title = str(article.get("title") or "無題").strip()
        published_at = str(article.get("published_at") or "").strip()
        key = (provider, title, published_at)

        existing_id = self._key_to_ref_id.get(key)
        if existing_id is not None:
            # 既存ソースに url がなく今回の記事に url がある場合は補完
            url = str(article.get("url") or "").strip()
            if url and not self._sources[existing_id - 1].get("url"):
                self._sources[existing_id - 1]["url"] = url
            return existing_id, False

        ref_id = len(self._sources) + 1
        entry: dict[str, Any] = {
            "ref_id": ref_id,
            "provider": provider,
            "title": title,
            "published_at": published_at,
        }
        url = str(article.get("url") or "").strip()
        if url:
            entry["url"] = url

        self._key_to_ref_id[key] = ref_id
        self._sources.append(entry)
        self._chunks_by_ref_id[ref_id] = []
        return ref_id, True

    def _add_chunk(self, ref_id: int, chunk: str) -> None:
        if not chunk:
            return
        chunks = self._chunks_by_ref_id.setdefault(ref_id, [])
        if chunk not in chunks:
            chunks.append(chunk)

    def format_articles_for_llm(
        self,
        articles: list[dict[str, Any]],
        max_chunk_chars: int = DEFAULT_MAX_CHUNK_CHARS,
    ) -> tuple[str, int]:
        """記事リストを採番・重複排除しつつ LLM 向けツール出力文字列に変換する.

        Returns:
            (formatted_text, newly_registered_count)
        """
        if not articles:
            return "検索結果: 0件（該当する報道記事が見つかりませんでした）。別のキーワードで再検索を検討してください。", 0

        lines: list[str] = []
        new_count = 0
        seen_chunk_keys: set[tuple[int, str]] = set()

        for article in articles:
            if not isinstance(article, dict):
                continue
            ref_id, is_new = self.register(article)
            if is_new:
                new_count += 1

            provider = str(article.get("provider") or "不明").strip()
            title = str(article.get("title") or "無題").strip()
            published_at = str(article.get("published_at") or "日付不明").strip() or "日付不明"
            chunk = str(article.get("chunk") or "").strip()
            if len(chunk) > max_chunk_chars:
                chunk = chunk[:max_chunk_chars].rstrip() + "..."

            self._add_chunk(ref_id, chunk)

            chunk_key = (ref_id, chunk)
            if chunk_key in seen_chunk_keys:
                continue
            seen_chunk_keys.add(chunk_key)

            lines.append(
                f"[{ref_id}] タイトル: {title} | 提供元: {provider} | 公開日: {published_at}\n"
                f"本文: {chunk}"
            )

        if not lines:
            return "検索結果: 0件（有効な記事データがありませんでした）。", 0

        header = f"検索結果: {len(lines)}件（うち新規出典: {new_count}件 / 累計出典: {self.count}件）"
        return header + "\n\n" + "\n\n---\n\n".join(lines), new_count

    def render_evidence_corpus(self) -> str:
        """収集済みの全一次報道データを ref_id 昇順でクリーンに整形する（最終統合用）."""
        blocks: list[str] = []
        for src in self._sources:
            ref_id = src["ref_id"]
            pub = src["published_at"] or "日付不明"
            chunks = self._chunks_by_ref_id.get(ref_id) or []
            body = "\n".join(chunks) if chunks else "（本文抜粋なし）"
            blocks.append(
                f"[{ref_id}] タイトル: {src['title']} | 提供元: {src['provider']} | 公開日: {pub}\n"
                f"本文:\n{body}"
            )
        return "\n\n---\n\n".join(blocks)

    def to_list(self) -> list[dict[str, Any]]:
        """契約スキーマに沿った出典リスト（ref_id 昇順）のコピーを返す."""
        return [dict(item) for item in self._sources]


def _default_completion(
    *,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    tool_choice: str | None = None,
    response_format: dict[str, Any] | None = None,
    temperature: float = 0.2,
    stream: bool = False,
) -> Any:
    """litellm（優先）または openai SDK でチャット補完を実行する.

    stream=True のときはチャンクのイテレータを返す（最終まとめの逐次表示用）。

    OpenAI 互換のカスタムエンドポイント（ai& https://api.aiand.com/v1 等）を使う場合は
    `LLM_API_BASE`（または `OPENAI_BASE_URL`）と `LLM_API_KEY`（または `AIAND_API_KEY` / `OPENAI_API_KEY`）
    を設定するだけで、`LLM_MODEL=moonshotai/kimi-k3` のようなモデル ID をそのまま呼び出せる。
    """
    _load_dotenv_if_available()

    api_base = (os.getenv("LLM_API_BASE") or os.getenv("OPENAI_BASE_URL") or "").strip() or None
    api_key = (
        os.getenv("LLM_API_KEY")
        or os.getenv("AIAND_API_KEY")
        or ""
    ).strip() or None

    kwargs: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
    }
    if tools is not None:
        kwargs["tools"] = tools
        if tool_choice is not None:
            kwargs["tool_choice"] = tool_choice
    if response_format is not None:
        kwargs["response_format"] = response_format
    if stream:
        kwargs["stream"] = True

    try:
        import litellm  # type: ignore[import-not-found]

        litellm_kwargs = dict(kwargs)
        if api_base:
            litellm_kwargs["api_base"] = api_base
            # ai& 等の OpenAI 互換エンドポイントで "moonshotai/kimi-k3" のように "/" を含むモデル ID を
            # プロバイダ名と誤認されないよう、未指定時は custom_llm_provider="openai" を補完する
            if not model.startswith(("openai/", "anthropic/", "gemini/", "deepseek/", "openrouter/")):
                litellm_kwargs["custom_llm_provider"] = "openai"
        if api_key:
            litellm_kwargs["api_key"] = api_key
        return litellm.completion(drop_params=True, **litellm_kwargs)
    except ImportError:
        pass

    try:
        from openai import OpenAI  # type: ignore[import-not-found]

        client_kwargs: dict[str, Any] = {}
        if api_base:
            client_kwargs["base_url"] = api_base
        if api_key:
            client_kwargs["api_key"] = api_key
        client = OpenAI(**client_kwargs)
        # 生 OpenAI SDK フォールバックは openai/ プレフィックスのみ除去（他プロバイダ接頭辞は非対象）
        sdk_kwargs = dict(kwargs)
        if sdk_kwargs["model"].startswith("openai/"):
            sdk_kwargs["model"] = sdk_kwargs["model"][len("openai/") :]
        return client.chat.completions.create(**sdk_kwargs)
    except ImportError as exc:
        raise RuntimeError(
            "LLM クライアントが見つかりません。`pip install litellm` または `pip install openai` を実行してください。"
        ) from exc


def _get_attr_or_key(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _extract_message_and_tool_calls(response: Any) -> tuple[str, list[dict[str, Any]]]:
    """LiteLLM / OpenAI レスポンスから (content, normalized_tool_calls) を抽出する."""
    choices = _get_attr_or_key(response, "choices") or []
    if not choices:
        return "", []

    message = _get_attr_or_key(choices[0], "message")
    if message is None:
        return "", []

    content = _get_attr_or_key(message, "content") or ""
    if not isinstance(content, str):
        content = str(content)

    raw_tool_calls = _get_attr_or_key(message, "tool_calls") or []
    normalized_calls: list[dict[str, Any]] = []
    for idx, tc in enumerate(raw_tool_calls):
        tc_id = str(_get_attr_or_key(tc, "id") or f"call_{idx + 1}")
        fn = _get_attr_or_key(tc, "function") or {}
        fn_name = str(_get_attr_or_key(fn, "name") or "")
        raw_args = _get_attr_or_key(fn, "arguments")
        if isinstance(raw_args, dict):
            args_str = json.dumps(raw_args, ensure_ascii=False)
        elif isinstance(raw_args, str):
            args_str = raw_args
        else:
            args_str = "{}"

        normalized_calls.append(
            {
                "id": tc_id,
                "type": "function",
                "function": {
                    "name": fn_name,
                    "arguments": args_str,
                },
            }
        )

    return content, normalized_calls


def _parse_tool_arguments(arguments_str: str) -> dict[str, Any]:
    """ツール引数の JSON 文字列を安全に dict 化する."""
    try:
        parsed = json.loads(arguments_str)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _decode_first_json_dict(text: str) -> dict[str, Any] | None:
    """テキスト内の先頭から括弧バランスを満たす JSON オブジェクトを raw_decode で抽出する."""
    decoder = json.JSONDecoder()
    pos = 0
    while True:
        idx = text.find("{", pos)
        if idx == -1:
            return None
        try:
            obj, _ = decoder.raw_decode(text, idx)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
        pos = idx + 1


def _extract_json_object(raw_text: str) -> dict[str, Any] | None:
    """生テキストから JSON オブジェクトを可能な限り安全に抽出・パースする."""
    text = (raw_text or "").strip()
    if not text:
        return None

    # 1. そのままパース
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass

    # 2. Markdown コードフェンス ```json ... ``` / ``` ... ``` を個別に抽出して検証
    #    （複数フェンスやネストした JSON オブジェクトの両方に対応）
    fenced_dicts: list[dict[str, Any]] = []
    for match in re.finditer(r"```(?:json)?\s*(.*?)```", text, flags=re.DOTALL | re.IGNORECASE):
        block = match.group(1).strip()
        if not block:
            continue
        parsed_block: dict[str, Any] | None = None
        try:
            candidate = json.loads(block)
            if isinstance(candidate, dict):
                parsed_block = candidate
        except Exception:
            parsed_block = _decode_first_json_dict(block)
        if parsed_block is not None:
            fenced_dicts.append(parsed_block)

    if fenced_dicts:
        # 複数ブロックがある場合はレポートスキーマ（summary 等）を含むものを優先
        for item in fenced_dicts:
            if "summary" in item:
                return item
        return fenced_dicts[0]

    # 3. プレーンテキスト中から括弧バランスを満たす最初の JSON オブジェクトを抽出
    return _decode_first_json_dict(text)


def _sanitize_refs(
    raw_refs: Any,
    detail_text: str,
    valid_ref_ids: set[int],
) -> list[int]:
    """実在する ref_id のみに絞り込み、重複排除＋昇順ソートする."""
    collected: list[int] = []

    if isinstance(raw_refs, list):
        for item in raw_refs:
            try:
                num = int(str(item).strip().strip("[]"))
                if num in valid_ref_ids:
                    collected.append(num)
            except (ValueError, TypeError):
                continue

    # refs が空でも detail テキスト中に [1] 等が含まれていれば補完する
    for match in _REF_PATTERN.findall(detail_text or ""):
        num = int(match)
        if num in valid_ref_ids:
            collected.append(num)

    return sorted(set(collected))


def _normalize_point_list(
    raw_items: Any,
    valid_ref_ids: set[int],
) -> list[dict[str, Any]]:
    """positive_points / negative_points / action_items の配列を契約スキーマに正規化する."""
    if not isinstance(raw_items, list):
        return []

    normalized: list[dict[str, Any]] = []
    for item in raw_items:
        if isinstance(item, dict):
            title = str(item.get("title") or "").strip()
            detail = str(item.get("detail") or "").strip()
            if not title and not detail:
                continue
            if not title:
                title = detail[:28] + ("..." if len(detail) > 28 else "")
            if not detail:
                detail = title
            refs = _sanitize_refs(item.get("refs"), f"{title} {detail}", valid_ref_ids)
            normalized.append(
                {
                    "title": title,
                    "detail": detail,
                    "refs": refs,
                }
            )
        elif isinstance(item, str) and item.strip():
            text = item.strip()
            refs = _sanitize_refs([], text, valid_ref_ids)
            normalized.append(
                {
                    "title": text[:28] + ("..." if len(text) > 28 else ""),
                    "detail": text,
                    "refs": refs,
                }
            )
    return normalized


def parse_and_normalize_report(
    raw_text: str,
    *,
    company: str,
    mode: str,
    valid_ref_ids: set[int],
) -> dict[str, Any]:
    """LLM の最終出力を JSON パース・スキーマ正規化し、失敗時は安全なフォールバックを返す."""
    parsed = _extract_json_object(raw_text)
    if parsed is not None:
        summary = str(parsed.get("summary") or "").strip()
        positive_points = _normalize_point_list(parsed.get("positive_points"), valid_ref_ids)
        negative_points = _normalize_point_list(parsed.get("negative_points"), valid_ref_ids)
        action_items = _normalize_point_list(parsed.get("action_items"), valid_ref_ids)

        if not summary:
            summary = (
                f"「{company}」に関する取得済みの一次報道をもとに分析を整理しました。"
            )
        return {
            "summary": summary,
            "positive_points": positive_points,
            "negative_points": negative_points,
            "action_items": action_items,
        }

    # JSON パース完全失敗時のフォールバック（クラッシュ防止・生テキストを活かして表示）
    cleaned = re.sub(r"\s+", " ", (raw_text or "").strip())
    fallback_summary = (
        cleaned[:320] + ("..." if len(cleaned) > 320 else "")
        if cleaned
        else f"「{company}」の報道データを取得しましたが、構造化レポートの整形に失敗しました。"
    )
    fallback_refs = sorted(valid_ref_ids)[:3]
    mode_name = MODE_LABELS.get(mode, {}).get("mode_name", mode)
    return {
        "summary": fallback_summary,
        "positive_points": [
            {
                "title": "取得報道を確認してください",
                "detail": (
                    f"{mode_name}の構造化出力の整形に失敗したため、下の出典一覧から一次報道をご確認ください。"
                ),
                "refs": fallback_refs,
            }
        ],
        "negative_points": [],
        "action_items": [
            {
                "title": "再実行または別キーワードでの確認",
                "detail": "一時的な出力形式の乱れが発生しました。もう一度分析を実行すると改善する場合があります。",
                "refs": fallback_refs,
            }
        ],
    }


def _build_empty_result_data(company: str, mode: str) -> dict[str, Any]:
    """検索結果が 0 件だった場合に創作せず正直に返すためのデータ."""
    if mode == "student":
        action_detail = (
            "正式社名・略称・親会社名など表記を変えて再検索するか、"
            "業界全体のキーワードで周辺動向を確認してください。"
        )
    else:
        action_detail = (
            "正式社名・証券コード・主要ブランド名など表記を変えて再検索し、"
            "一次報道の有無を確認してください。"
        )
    return {
        "summary": (
            f"「{company}」に関して、GaranAI の報道データベースから該当する報道データが見つかりませんでした。"
            "推測による補完は行わず、取得結果のみを表示しています。"
        ),
        "positive_points": [],
        "negative_points": [],
        "action_items": [
            {
                "title": "企業名の表記を変えて再検索",
                "detail": action_detail,
                "refs": [],
            }
        ],
    }


def _build_llm_error_result_data(company: str, error_detail: str) -> dict[str, Any]:
    """LLM API エラーで検索を実行できなかった場合に原因を正直に返すためのデータ."""
    # UI 表示用の簡潔な要約とするため、空白正規化＋意図的に 180 文字で切り詰める
    short_err = re.sub(r"\s+", " ", (error_detail or "").strip())
    if len(short_err) > 180:
        short_err = short_err[:180] + "..."
    return {
        "summary": (
            f"「{company}」の分析中に LLM API の呼び出しでエラーが発生したため、"
            "検索・分析を完了できませんでした。"
        ),
        "positive_points": [],
        "negative_points": [],
        "action_items": [
            {
                "title": "LLM の API キー・モデル設定・残高を確認",
                "detail": (
                    f".env の LLM_MODEL / API キー / エンドポイント設定またはクレジット残高を確認して再実行してください。"
                    f"（詳細: {short_err}）"
                ),
                "refs": [],
            }
        ],
    }


def _call_synthesis_completion(
    completion_fn: CompletionFn,
    *,
    model: str,
    messages: list[dict[str, Any]],
    temperature: float,
) -> Any:
    """response_format=json_object で最終整形を試み、非対応モデル時は自動フォールバックする."""
    try:
        return completion_fn(
            model=model,
            messages=messages,
            tools=None,
            response_format={"type": "json_object"},
            temperature=temperature,
        )
    except Exception:
        return completion_fn(
            model=model,
            messages=messages,
            tools=None,
            response_format=None,
            temperature=temperature,
        )


# ---------------------------------------------------------------------------
# 最終まとめの逐次表示（完成した項目から順に log イベントで流す）
# ---------------------------------------------------------------------------

_STREAM_SECTIONS: tuple[str, ...] = ("positive_points", "negative_points", "action_items")
_STREAM_LABELS: dict[str, dict[str, str]] = {
    "investor": {
        "summary": "要約",
        "positive_points": "強気材料",
        "negative_points": "弱気材料",
        "action_items": "注目ポイント",
    },
    "student": {
        "summary": "要約",
        "positive_points": "強み",
        "negative_points": "課題",
        "action_items": "逆質問",
    },
}
_SUMMARY_PATTERN = re.compile(r'"summary"\s*:\s*"((?:\\.|[^"\\])*)"')


class _PartialReportScanner:
    """書き途中の JSON テキストから、書き上がった summary / 各項目を順に取り出す."""

    def __init__(self) -> None:
        self._summary_done = False
        self._counts = {key: 0 for key in _STREAM_SECTIONS}
        self._decoder = json.JSONDecoder()

    def scan(self, text: str) -> list[tuple[str, Any]]:
        found: list[tuple[str, Any]] = []
        if not self._summary_done:
            m = _SUMMARY_PATTERN.search(text)
            if m:
                try:
                    summary = json.loads(f'"{m.group(1)}"')
                except ValueError:
                    summary = m.group(1)
                self._summary_done = True
                found.append(("summary", summary))

        for key in _STREAM_SECTIONS:
            m = re.search(rf'"{key}"\s*:\s*\[', text)
            if not m:
                continue
            pos = m.end()
            items: list[Any] = []
            while True:
                while pos < len(text) and text[pos] in " \t\r\n,":
                    pos += 1
                if pos >= len(text) or text[pos] != "{":
                    break
                try:
                    obj, pos = self._decoder.raw_decode(text, pos)
                except ValueError:
                    break  # まだ書き途中
                items.append(obj)
            for obj in items[self._counts[key]:]:
                found.append((key, obj))
            self._counts[key] = max(self._counts[key], len(items))
        return found


def _is_full_response(response: Any) -> bool:
    """ストリームではなく、完成済みのレスポンスかどうか."""
    return isinstance(response, dict) or hasattr(response, "choices") and not hasattr(response, "__next__")


def _iter_stream_text(response: Any) -> Iterator[str]:
    """LiteLLM / OpenAI のストリームから本文の差分テキストを取り出す."""
    for chunk in response:
        choices = _get_attr_or_key(chunk, "choices") or []
        if not choices:
            continue
        delta = _get_attr_or_key(choices[0], "delta")
        piece = _get_attr_or_key(delta, "content") if delta is not None else None
        if piece:
            yield str(piece)


def _partial_log_message(mode: str, key: str, value: Any, index: int) -> str:
    labels = _STREAM_LABELS.get(mode, _STREAM_LABELS["investor"])
    if key == "summary":
        text = _REF_PATTERN.sub("", str(value or "")).strip()
        return f"✍ {labels['summary']}: {text[:120]}{'…' if len(text) > 120 else ''}"
    title = ""
    if isinstance(value, dict):
        title = str(value.get("title") or value.get("detail") or "")
    elif isinstance(value, str):
        title = value
    title = _REF_PATTERN.sub("", title).strip()
    return f"✍ {labels[key]}{index}: {title[:60]}"


def _stream_synthesis(
    completion_fn: CompletionFn,
    *,
    model: str,
    messages: list[dict[str, Any]],
    temperature: float,
    mode: str,
    step: int,
) -> Iterator[dict[str, Any]]:
    """最終まとめをストリーミングで生成し、書き上がった項目から log イベントを yield する.

    戻り値(StopIteration.value)は完成した生テキスト。ストリーミングできない場合は
    従来の一括生成(_call_synthesis_completion)にフォールバックする。
    """
    response: Any = None
    for response_format in ({"type": "json_object"}, None):
        try:
            response = completion_fn(
                model=model,
                messages=messages,
                tools=None,
                response_format=response_format,
                temperature=temperature,
                stream=True,
            )
            break
        except Exception:
            response = None
    if response is None:
        final = _call_synthesis_completion(
            completion_fn, model=model, messages=messages, temperature=temperature
        )
        text, _ = _extract_message_and_tool_calls(final)
        return text

    if _is_full_response(response):  # stream 非対応のクライアント(テスト用モック等)
        text, _ = _extract_message_and_tool_calls(response)
        return text

    scanner = _PartialReportScanner()
    counters = {key: 0 for key in _STREAM_SECTIONS}
    buf: list[str] = []
    text = ""
    try:
        for piece in _iter_stream_text(response):
            buf.append(piece)
            if "}" not in piece and '"' not in piece:
                continue  # 項目の区切りになりうる文字が来たときだけ走査する
            text = "".join(buf)
            for key, value in scanner.scan(text):
                if key in counters:
                    counters[key] += 1
                yield {
                    "type": "log",
                    "step": step,
                    "action": "synthesize",
                    "message": _partial_log_message(mode, key, value, counters.get(key, 0)),
                }
    except Exception as exc:  # ストリームが途中で切れたら一括生成でやり直す
        yield {
            "type": "log",
            "step": step,
            "action": "synthesize",
            "message": f"逐次生成が中断したため、一括生成でやり直します: {exc}",
        }
        final = _call_synthesis_completion(
            completion_fn, model=model, messages=messages, temperature=temperature
        )
        text, _ = _extract_message_and_tool_calls(final)
        return text
    return "".join(buf)


def run_company_agent(
    company: str,
    mode: str = "investor",
    max_steps: int = 4,
    *,
    search_fn: SearchFn | None = None,
    completion_fn: CompletionFn | None = None,
    model: str | None = None,
    temperature: float | None = None,
) -> Iterator[dict[str, Any]]:
    """企業名とモードを受け取り、逐次ログイベントを yield し最後に構造化結果イベントを 1 回 yield する.

    契約 (Plan.md §4.2):
        - 途中イベント: {"type": "log", "step": int, "action": str, "message": str}
          action が "fetch" で検索に成功したときは "new_refs": list[int]（新しく付いた ref_id）と
          "total_refs": int（累計の出典数）も付ける
        - 最終イベント: {"type": "result", "mode": str, "company": str, "data": dict, "sources": list}
    """
    _load_dotenv_if_available()

    normalized_mode = normalize_mode(mode)
    target_company = (company or "").strip()
    effective_max_steps = max(1, int(max_steps))

    if not target_company:
        yield {
            "type": "log",
            "step": 1,
            "action": "think",
            "message": "企業名が入力されていないため検索をスキップします。",
        }
        yield {
            "type": "result",
            "mode": normalized_mode,
            "company": "",
            "data": {
                "summary": "分析対象の企業名を入力してください。",
                "positive_points": [],
                "negative_points": [],
                "action_items": [],
            },
            "sources": [],
        }
        return

    resolved_model = (
        model
        or os.getenv("LLM_MODEL")
        or DEFAULT_LLM_MODEL
    ).strip()
    if temperature is None:
        try:
            resolved_temperature = float(os.getenv("LLM_TEMPERATURE", "0.2"))
        except ValueError:
            resolved_temperature = 0.2
    else:
        resolved_temperature = temperature

    resolved_completion = completion_fn or _default_completion
    resolved_search = _resolve_search_fn(search_fn)

    registry = SourceRegistry()
    executed_queries: list[str] = []
    mode_label = MODE_LABELS[normalized_mode]["mode_name"]

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": build_system_prompt(target_company, normalized_mode)},
        {"role": "user", "content": build_initial_user_prompt(target_company, normalized_mode)},
    ]

    last_step = 0
    # 検索ループ内の LLM 呼び出し失敗のみを記録（最終統合フェーズのエラーは別経路で処理）
    llm_loop_error: str | None = None
    for step in range(1, effective_max_steps + 1):
        last_step = step
        yield {
            "type": "log",
            "step": step,
            "action": "think",
            "message": (
                f"「{target_company}」を{mode_label}で分析中（検索方針を判断: Step {step}/{effective_max_steps}）"
            ),
        }

        try:
            response = resolved_completion(
                model=resolved_model,
                messages=messages,
                tools=AGENT_TOOLS,
                tool_choice="auto",
                temperature=resolved_temperature,
            )
            llm_loop_error = None
        except Exception as exc:
            llm_loop_error = str(exc)
            yield {
                "type": "log",
                "step": step,
                "action": "think",
                "message": f"LLM 呼び出し中にエラーが発生したため検索フェーズを終了します: {exc}",
            }
            break

        assistant_content, tool_calls = _extract_message_and_tool_calls(response)

        if tool_calls:
            messages.append(
                {
                    "role": "assistant",
                    "content": assistant_content,
                    "tool_calls": tool_calls,
                }
            )

            # 1) 引数を解釈し、検索ログを先に出す
            planned: list[dict[str, Any]] = []
            for tc in tool_calls:
                tc_id = tc["id"]
                fn_name = tc["function"]["name"]
                fn_args = _parse_tool_arguments(tc["function"]["arguments"])

                if fn_name != "search_garanai":
                    planned.append({"id": tc_id, "error": (
                        fn_name,
                        f"エラー: 未知のツール '{fn_name}' です。利用可能なツールは 'search_garanai' のみです。",
                    )})
                    continue

                query = str(fn_args.get("query") or "").strip() or target_company
                raw_date_from = fn_args.get("date_from")
                date_from = str(raw_date_from).strip() if raw_date_from else None
                try:
                    limit = int(fn_args.get("limit", 5))
                except (TypeError, ValueError):
                    limit = 5
                limit = max(1, min(limit, MAX_LIMIT_PER_SEARCH))

                search_msg = f"GaranAI検索: 『{query}』"
                if date_from:
                    search_msg += f"（{date_from}以降）"
                yield {
                    "type": "log",
                    "step": step,
                    "action": "search",
                    "message": search_msg,
                }
                executed_queries.append(query)
                planned.append({"id": tc_id, "query": query, "date_from": date_from, "limit": limit})

            # 2) 同じステップの検索は並列に実行する（追い風・向かい風の同時検索を速くする）
            searches = [p for p in planned if "query" in p]

            def _run_search(p: dict[str, Any]) -> tuple[list[dict[str, Any]] | None, Exception | None]:
                try:
                    found = resolved_search(query=p["query"], date_from=p["date_from"], limit=p["limit"])
                    return (found if isinstance(found, list) else []), None
                except Exception as exc:  # noqa: BLE001
                    return None, exc

            if len(searches) > 1:
                with ThreadPoolExecutor(max_workers=min(4, len(searches))) as pool:
                    outcomes = list(pool.map(_run_search, searches))
            else:
                outcomes = [_run_search(p) for p in searches]
            outcome_by_id = {p["id"]: o for p, o in zip(searches, outcomes)}

            # 3) 結果は呼び出し順に採番・記録する（出典番号の順序を安定させる）
            for p in planned:
                tc_id = p["id"]
                if "error" in p:
                    fn_name, err_msg = p["error"]
                    messages.append({"role": "tool", "tool_call_id": tc_id, "name": fn_name, "content": err_msg})
                    continue

                query = p["query"]
                raw_articles, search_exc = outcome_by_id[tc_id]
                if search_exc is not None or raw_articles is None:
                    yield {
                        "type": "log",
                        "step": step,
                        "action": "fetch",
                        "message": f"検索エラー（『{query}』）: {search_exc}",
                    }
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc_id,
                            "name": "search_garanai",
                            "content": f"検索中にエラーが発生しました: {search_exc}",
                        }
                    )
                    continue

                known_before = set(registry.ref_ids)
                formatted_tool_output, new_count = registry.format_articles_for_llm(raw_articles)
                yield {
                    "type": "log",
                    "step": step,
                    "action": "fetch",
                    # 画面側で新しく付いた出典番号を表示するための実際の ref_id（文面から推測させない）
                    "new_refs": [r for r in registry.ref_ids if r not in known_before],
                    "total_refs": registry.count,
                    "message": (
                        f"『{query}』から {len(raw_articles)}件取得"
                        f"（新規出典 {new_count}件 / 累計 {registry.count}件）"
                    ),
                }

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "name": "search_garanai",
                        "content": formatted_tool_output,
                    }
                )

            # 4) 1回の応答で両面の検索が済み、記事も十分なら、次の検索判断を省いて統合へ進む
            if len(searches) >= MIN_REQUIRED_SEARCHES and registry.count >= EARLY_SYNTHESIS_MIN_SOURCES:
                yield {
                    "type": "log",
                    "step": step,
                    "action": "think",
                    "message": "追い風・向かい風の両面で記事が揃ったため、分析のまとめに進みます。",
                }
                break
            continue

        # tool_calls なし: LLM が検索終了を判断した場合
        if assistant_content:
            messages.append({"role": "assistant", "content": assistant_content})

        # 自律マルチ検索ガード: 1回以下しか検索しておらず、まだステップに余裕があれば反対視点を促す
        if len(executed_queries) < MIN_REQUIRED_SEARCHES and step < effective_max_steps:
            yield {
                "type": "log",
                "step": step,
                "action": "think",
                "message": "片側の視点に偏らないよう、反対側の観点（追い風／向かい風）の追加検索を指示します。",
            }
            messages.append(
                {
                    "role": "user",
                    "content": build_second_angle_prompt(
                        company=target_company,
                        mode=normalized_mode,
                        executed_queries=executed_queries,
                        article_count=registry.count,
                    ),
                }
            )
            continue

        break

    # 検索結果が0件だった場合（LLMエラーによる中断と通常の0件を明確に分けて返す）
    if registry.count == 0:
        if llm_loop_error and not executed_queries:
            yield {
                "type": "log",
                "step": last_step + 1,
                "action": "synthesize",
                "message": "LLM API エラーにより検索を実行できなかったため、エラー情報を返却します。",
            }
            yield {
                "type": "result",
                "mode": normalized_mode,
                "company": target_company,
                "data": _build_llm_error_result_data(target_company, llm_loop_error),
                "sources": [],
            }
            return

        yield {
            "type": "log",
            "step": last_step + 1,
            "action": "synthesize",
            "message": "該当する一次報道データが見つからなかったため、結果をそのまま返却します。",
        }
        yield {
            "type": "result",
            "mode": normalized_mode,
            "company": target_company,
            "data": _build_empty_result_data(target_company, normalized_mode),
            "sources": [],
        }
        return

    # 最終統合ステップ（ツールを無効化し、クリーンなメッセージで JSON 出力を強制）
    # ※ tool_calls 履歴を残さず整理済みコーパスを渡すことで、OpenAI/Gemini/Claude 全モデルで安定動作する
    synth_step = last_step + 1
    yield {
        "type": "log",
        "step": synth_step,
        "action": "synthesize",
        "message": (
            f"収集した一次報道 {registry.count}件をもとに、{mode_label}の構造化レポートを生成中..."
        ),
    }

    executed_summary = " / ".join(f"『{q}』" for q in executed_queries)
    synthesis_user_content = (
        f"## 実行済み検索クエリ\n{executed_summary}\n\n"
        f"## 取得済み一次報道データ（GaranAI）\n"
        f"{registry.render_evidence_corpus()}\n\n"
        f"{build_synthesis_prompt(company=target_company, mode=normalized_mode, valid_ref_ids=registry.ref_ids)}"
    )
    synthesis_messages: list[dict[str, Any]] = [
        {"role": "system", "content": build_system_prompt(target_company, normalized_mode)},
        {"role": "user", "content": synthesis_user_content},
    ]

    raw_final_text = ""
    try:
        raw_final_text = yield from _stream_synthesis(
            resolved_completion,
            model=resolved_model,
            messages=synthesis_messages,
            temperature=resolved_temperature,
            mode=normalized_mode,
            step=synth_step,
        )
    except Exception as exc:
        yield {
            "type": "log",
            "step": synth_step,
            "action": "synthesize",
            "message": f"最終レポート生成時にエラーが発生したためフォールバックを返します: {exc}",
        }

    report_data = parse_and_normalize_report(
        raw_final_text,
        company=target_company,
        mode=normalized_mode,
        valid_ref_ids=set(registry.ref_ids),
    )

    yield {
        "type": "result",
        "mode": normalized_mode,
        "company": target_company,
        "data": report_data,
        "sources": registry.to_list(),
    }


if __name__ == "__main__":
    import sys

    cli_company = sys.argv[1] if len(sys.argv) > 1 else "ソフトバンク"
    cli_mode = sys.argv[2] if len(sys.argv) > 2 else "investor"
    for event in run_company_agent(cli_company, mode=cli_mode):
        if event["type"] == "log":
            print(f"[Step {event['step']}][{event['action']}] {event['message']}")
        else:
            print(json.dumps(event, ensure_ascii=False, indent=2))

