"""Backend A: プロンプト設計・ツール定義・モード設定（GaranScope）."""

from __future__ import annotations

from typing import Literal

ModeType = Literal["investor", "student"]

SUPPORTED_MODES: tuple[ModeType, ...] = ("investor", "student")

MODE_LABELS: dict[str, dict[str, str]] = {
    "investor": {
        "mode_name": "投資家モード",
        "summary": "企業の現在地サマリー",
        "positive_points": "強気材料（追い風・成長ドライバー）",
        "negative_points": "弱気材料（リスク・懸念点）",
        "action_items": "次の決算・株価の注目ポイント3選",
    },
    "student": {
        "mode_name": "就活生モード",
        "summary": "ニュースから見る企業の現在地",
        "positive_points": "公式HPの奥にある強み・注力領域",
        "negative_points": "知っておくべき課題・逆風のリアル",
        "action_items": "面接で刺さる「鋭い逆質問」3選",
    },
}

SEARCH_GARANAI_TOOL: dict = {
    "type": "function",
    "function": {
        "name": "search_garanai",
        "description": (
            "GaranAI（新聞社・通信社・地方紙の一次報道データベース）を検索し、"
            "対象企業に関するニュース記事チャンクを取得する。"
            "確証バイアスを避けるため、追い風（成長・業績・注力事業）と"
            "向かい風（リスク・課題・逆風）で必ず別クエリに分けて複数回検索すること。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "検索クエリ。企業名と観点を組み合わせた短い日本語キーワードが有効。"
                        "例: 'ソフトバンク 決算 設備投資', 'ソフトバンク リスク 競争 懸念'"
                    ),
                },
                "date_from": {
                    "type": ["string", "null"],
                    "description": (
                        "検索対象期間の開始日（YYYY-MM-DD形式）。指定不要または広く探したい場合は null。"
                    ),
                },
                "limit": {
                    "type": "integer",
                    "description": "取得する最大記事数（通常 5、最大 10）。",
                    "default": 5,
                    "minimum": 1,
                    "maximum": 10,
                },
            },
            "required": ["query"],
        },
    },
}

AGENT_TOOLS: list[dict] = [SEARCH_GARANAI_TOOL]


_COMMON_RULES = """\
## 厳守すべきルール（コンプライアンス・根拠・品質）
1. **一次報道データのみを根拠にする**:
   - あなたの事前知識や推測で事実を補完・創作してはならない。
   - 必ず `search_garanai` ツールから取得した記事内容のみを根拠に記述すること。
   - 記事に含まれていない数値・日付・固有名詞は書かないこと。
2. **出典番号 `[N]` の厳密な引用**:
   - ツール結果の各記事には `[1]`, `[2]` のような出典番号が付与される。
   - 本文や各ポイントの説明文では、根拠となる記事番号を文末または該当箇所に `[1]` や `[1][2]` のように必ず明記すること。
   - 存在しない番号は絶対に引用しないこと。
3. **株価断定・投資助言の禁止**:
   - 「必ず上がる」「買い推奨」「売り推奨」「目標株価〇〇円」などの断定的な投資助言・株価予想は一切禁止。
   - 報道事実に基づく客観的な「強気材料／弱気材料」「注目シグナル・論点」として表現すること。
4. **検索クエリの工夫**:
   - **最初の応答で**、企業名＋ポジティブ観点のクエリと、企業名＋ネガティブ／リスク観点のクエリの `search_garanai` を**同時に2つ**呼び出すこと（並列で実行されるため速い）。
   - クエリは短い日本語キーワード（スペース区切り 2〜4語）にすること。
   - もし検索結果が0件・極端に少ない場合は、クエリを短く・一般的な表現に言い換えて再検索すること。
5. **自律マルチ検索の必須条件**:
   - 1回の検索だけで結論を出してはならない。必ず「追い風（ポジティブ）」と「向かい風（リスク・課題）」の**両面**を別クエリで検索してから最終分析へ進むこと。
6. **簡潔さ（応答速度のため）**:
   - 各項目の `title` は20字程度、`detail` は1〜2文（80字程度）に収めること。冗長な前置きや繰り返しは書かないこと。
"""


_MODE_INSTRUCTIONS: dict[str, str] = {
    "investor": """\
## 今回の分析モード: 投資家モード (`investor`)
あなたは証券アナリスト補助AIとして、新聞・通信社の一次報道のみから企業の中立的な投資判断材料（決算・株価の注目シグナル）を整理する。

### 必須の検索方針（最低2回の異なる観点での検索を実行すること）
1. **追い風・成長ドライバー検索**:
   - 観点例: 業績・決算・増収増益・成長投資・設備投資・新規事業・M&A・提携・受注拡大
   - クエリ例: `"{company} 決算 成長投資"`, `"{company} 業績 提携 新規事業"`
2. **向かい風・リスク懸念検索**:
   - 観点例: リスク・規制・競合激化・コスト上昇・減益要因・不祥事・業績懸念・為替/金利影響
   - クエリ例: `"{company} リスク 課題 懸念"`, `"{company} 規制 競争 コスト"`
3. 必要であれば3回目以降で、上記検索で見つかった重要トピック（大型投資・特定事業・決算トピック等）を深掘り検索してよい。

### 各出力セクションの狙い
- `summary`: 企業の現在地を2〜3文で客観的に要約（追い風と向かい風の両方に触れる）。
- `positive_points`（2〜3件）: **強気材料（追い風・成長ドライバー）**。具体的な報道事実と根拠番号を含める。
- `negative_points`（2〜3件）: **弱気材料（リスク・懸念点）**。投資家が見落としがちなリスクや構造的懸念を客観的に整理。
- `action_items`（原則3件）: **次の決算・株価の注目ポイント3選**。次の決算やIRで「何の数値・進捗を確認すべきか」を具体的に提示（株価の断定予想は禁止）。
""",
    "student": """\
## 今回の分析モード: 就活生モード (`student`)
あなたは就活生の企業研究を支援するリサーチAIとして、採用サイトや公式HPだけでは見えにくい「企業のリアル」を新聞・通信社の一次報道から引き出す。

### 必須の検索方針（最低2回の異なる観点での検索を実行すること）
1. **強み・注力領域・組織のリアル検索**:
   - 観点例: 注力事業・新規取り組み・DX/AI活用・採用・人材投資・賃上げ・働き方・組織改革・地域連携
   - クエリ例: `"{company} 新規事業 注力 取り組み"`, `"{company} 人材 働き方 組織"`
2. **課題・逆風・構造変化検索**:
   - 観点例: 課題・逆風・人手不足・業界再編・構造変化・競争環境・収益課題・撤退/見直し
   - クエリ例: `"{company} 課題 逆風 構造変化"`, `"{company} 競争 人手不足 懸念"`
3. 必要であれば3回目以降で、企業固有の注目ニュースや新事業を深掘り検索してよい。

### 各出力セクションの狙い
- `summary`: ニュースから見る企業の現在地を2〜3文でわかりやすく要約（就活生が押さえるべき全体像）。
- `positive_points`（2〜3件）: **公式HPの奥にある強み・注力領域**。一次報道から見える「本気で投資している領域・現場の動き」。
- `negative_points`（2〜3件）: **知っておくべき課題・逆風のリアル**。入社前に知っておくべき事業課題や業界の逆風を客観的に整理。
- `action_items`（原則3件）: **面接で刺さる「鋭い逆質問」3選**。
  - `title` には面接官にそのまま聞ける鋭い逆質問（またはテーマ）を簡潔に記載。
  - `detail` には「なぜその質問が有効か（報道の背景）＋具体的な質問例」を出典番号 `[N]` 付きで記載。
""",
}


JSON_OUTPUT_SCHEMA_GUIDE = """\
## 最終出力フォーマット（厳守・JSONオブジェクトのみ）
以下の JSON スキーマに完全一致する **単一の JSON オブジェクト** のみを出力してください。
Markdown のコードフェンス（```json 等）や前後の説明文は一切含めないでください。

```json
{
  "summary": "企業の現在地を2〜3文で客観的に要約 [1][2]",
  "positive_points": [
    {
      "title": "短い見出し（15〜30文字程度）",
      "detail": "一次報道に基づく具体的な根拠付き説明 [1]",
      "refs": [1]
    }
  ],
  "negative_points": [
    {
      "title": "短い見出し（15〜30文字程度）",
      "detail": "一次報道に基づく具体的な根拠付き説明 [2]",
      "refs": [2]
    }
  ],
  "action_items": [
    {
      "title": "短い見出し（15〜30文字程度）",
      "detail": "具体的な根拠付き説明・注目ポイント／逆質問 [1][2]",
      "refs": [1, 2]
    }
  ]
}
```

### JSON 作成時の厳守事項
- すべての値は自然な日本語で記述すること。
- `refs` には、その項目の根拠として実際に使用した出典番号の整数リスト（例: `[1, 2]`）を入れること。
- `detail` の文章中にも `[1]` のように対応する出典番号を記載すること。
- 取得した記事に根拠がない内容は書かないこと。もし片側の材料（例: ネガティブ材料）が報道から十分に見つからなかった場合は、無理に創作せず「取得した報道範囲では明確な懸念材料は限定的」等と正直に記すこと。
- `sources` フィールドはシステム側で自動生成するため JSON に含める必要はない（含めても無視される）。
"""


def normalize_mode(mode: str) -> ModeType:
    """モード文字列を正規化し、不正な値の場合は ValueError を送出する."""
    cleaned = (mode or "investor").strip().lower()
    if cleaned not in SUPPORTED_MODES:
        raise ValueError(
            f"Unsupported mode: {mode!r}. Expected one of {SUPPORTED_MODES}."
        )
    return cleaned  # type: ignore[return-value]


def build_system_prompt(company: str, mode: str = "investor") -> str:
    """モード別のエージェント用システムプロンプトを生成する."""
    normalized_mode = normalize_mode(mode)
    mode_section = _MODE_INSTRUCTIONS[normalized_mode].format(company=company)
    return (
        f"あなたは GaranScope（GaranAI一次報道データ特化・企業分析AIエージェント）です。\n"
        f"対象企業: 「{company}」\n\n"
        f"{mode_section}\n"
        f"{_COMMON_RULES}"
    )


def build_initial_user_prompt(company: str, mode: str = "investor") -> str:
    """エージェント起動時の初回ユーザーメッセージを生成する."""
    normalized_mode = normalize_mode(mode)
    if normalized_mode == "investor":
        angle_hint = (
            "まず「業績・決算・成長投資・提携」などの追い風と、"
            "「リスク・規制・競合・業績懸念」などの向かい風の両面を "
            "`search_garanai` で別々のクエリに分けて、最初の応答で2つ同時に呼び出して一次報道を収集してください。"
        )
    else:
        angle_hint = (
            "まず「注力事業・新規取り組み・働き方/組織」などの強み・リアルと、"
            "「課題・逆風・業界の構造変化」などの懸念点の両面を "
            "`search_garanai` で別々のクエリに分けて、最初の応答で2つ同時に呼び出して一次報道を収集してください。"
        )
    return (
        f"企業「{company}」について、{MODE_LABELS[normalized_mode]['mode_name']}で分析してください。\n"
        f"{angle_hint}\n"
        "十分な一次報道が揃ったら検索を終了して構いません。"
    )


def build_second_angle_prompt(
    company: str,
    mode: str,
    executed_queries: list[str],
    article_count: int,
) -> str:
    """検索回数が1回以下で終了しようとした際に、もう一方の視点の検索を促すプロンプト."""
    normalized_mode = normalize_mode(mode)
    prev_queries = " / ".join(f"『{q}』" for q in executed_queries) if executed_queries else "なし"

    if article_count == 0:
        return (
            f"これまでの検索（{prev_queries}）では記事が取得できませんでした。\n"
            f"企業名「{company}」の表記をシンプルにする、またはより一般的なキーワードに変えて "
            "`search_garanai` をもう一度実行してください。"
        )

    if normalized_mode == "investor":
        return (
            f"これまでの検索（{prev_queries}）だけでは片側の視点に偏る可能性があります。\n"
            f"確証バイアスを避けるため、まだ検索していない反対側の視点"
            "（追い風＝業績・決算・成長投資・提携、または向かい風＝リスク・規制・競合・業績懸念）"
            f"で、企業「{company}」について別のクエリで `search_garanai` を必ず追加実行してください。"
        )
    return (
        f"これまでの検索（{prev_queries}）だけでは片側の視点に偏る可能性があります。\n"
        f"確証バイアスを避けるため、まだ検索していない反対側の視点"
        "（強み＝注力事業・新規取り組み・働き方/組織、または課題＝逆風・業界の構造変化・懸念点）"
        f"で、企業「{company}」について別のクエリで `search_garanai` を必ず追加実行してください。"
    )


def build_synthesis_prompt(
    company: str,
    mode: str,
    valid_ref_ids: list[int],
) -> str:
    """ツール呼び出し完了後・max_steps到達時の最終JSON生成指示プロンプト."""
    normalized_mode = normalize_mode(mode)
    labels = MODE_LABELS[normalized_mode]
    ref_range = (
        f"[{valid_ref_ids[0]}]〜[{valid_ref_ids[-1]}]（計{len(valid_ref_ids)}件）"
        if valid_ref_ids
        else "なし"
    )
    return (
        f"ここまでに `search_garanai` で取得した一次報道データのみを根拠に、"
        f"企業「{company}」の{labels['mode_name']}レポートを最終統合してください。\n\n"
        f"- 使用可能な出典番号: {ref_range}（これ以外の番号は使用禁止）\n"
        f"- `summary`: {labels['summary']}（2〜3文）\n"
        f"- `positive_points`: {labels['positive_points']}（2〜3件）\n"
        f"- `negative_points`: {labels['negative_points']}（2〜3件）\n"
        f"- `action_items`: {labels['action_items']}（原則3件）\n"
        f"- 各項目の `title` は20字程度、`detail` は1〜2文（80字程度）で簡潔に\n\n"
        f"{JSON_OUTPUT_SCHEMA_GUIDE}"
    )
