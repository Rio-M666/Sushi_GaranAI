"""【Backend B】USE_MOCK=true 用のダミー記事データ.

- すべて架空の記事です(実在の報道ではありません)。provider に「(モック)」を付けて
  実データと取り違えないようにしています。
- エージェントが「追い風」「向かい風」の両面クエリを投げたときに、それぞれ違う記事が
  返るよう tag を付けています。
- 未登録の企業名でも、テンプレートから記事を生成して全フローが動くようにしています。
"""
from __future__ import annotations

from schemas import Article

_P = "（モック）"

# tag: "pos" = 追い風(業績・成長・注力事業・働き方), "neg" = 向かい風(リスク・課題・規制・競合)
MOCK_ARTICLES: dict[str, list[dict]] = {
    "トヨタ自動車": [
        {"tag": "pos", "title": "トヨタ、中間決算で営業益が過去最高水準　ハイブリッド車の販売好調",
         "published_at": "2026-11-05", "provider": "共同通信社" + _P,
         "chunk": "トヨタ自動車が発表した中間連結決算は、ハイブリッド車（HV）の世界販売が伸び、営業利益が前年同期を上回った。北米での値引き抑制と円安効果も寄与した。通期見通しも上方修正した。"},
        {"tag": "pos", "title": "トヨタ、全固体電池の量産へ設備投資　次世代EVで巻き返し",
         "published_at": "2026-10-21", "provider": "時事通信社" + _P,
         "chunk": "トヨタは次世代電気自動車（EV）向けの全固体電池について、量産ラインの設備投資を決めた。充電時間の短縮と航続距離の延長を武器に、EV市場での巻き返しを狙う。"},
        {"tag": "pos", "title": "トヨタ、ソフトウエア人材を大幅増員　社内で「車のスマホ化」推進",
         "published_at": "2026-09-30", "provider": "中日新聞" + _P,
         "chunk": "トヨタはソフトウエア開発子会社を中心に技術者の採用を拡大する。若手に裁量を与えるプロジェクト制を導入し、副業やリモート勤務も一部で認める。"},
        {"tag": "neg", "title": "米関税強化で自動車各社に逆風　トヨタは数千億円規模の減益要因",
         "published_at": "2026-11-12", "provider": "共同通信社" + _P,
         "chunk": "米国の輸入車関税の引き上げにより、日本の自動車メーカーの収益が圧迫されている。トヨタは関税影響を減益要因として織り込み、現地生産比率の引き上げを検討している。"},
        {"tag": "neg", "title": "中国EV勢の攻勢、東南アジアで日本車のシェア低下",
         "published_at": "2026-10-08", "provider": "時事通信社" + _P,
         "chunk": "低価格の中国製EVがタイやインドネシアで販売を伸ばし、長年日本車が強かった東南アジア市場でシェアが低下している。トヨタは現地向け低価格EVの投入を急ぐ。"},
        {"tag": "neg", "title": "グループ会社の認証不正問題、再発防止策の実効性が課題に",
         "published_at": "2026-08-19", "provider": "西日本新聞" + _P,
         "chunk": "自動車の型式認証を巡る不正を受け、トヨタグループは再発防止策を進めている。現場の負担軽減と開発スケジュールの見直しが課題として指摘されている。"},
    ],
    "ソフトバンクグループ": [
        {"tag": "pos", "title": "ソフトバンクG、ビジョン・ファンドが黒字転換　AI関連株の上昇で",
         "published_at": "2026-11-11", "provider": "共同通信社" + _P,
         "chunk": "ソフトバンクグループの中間決算は、ビジョン・ファンド事業が投資利益を計上し黒字に転換した。保有するAI関連企業の株価上昇が寄与した。"},
        {"tag": "pos", "title": "ソフトバンクG、国内でAIデータセンター建設へ　大規模投資",
         "published_at": "2026-10-15", "provider": "時事通信社" + _P,
         "chunk": "ソフトバンクグループは国内に大規模なAIデータセンターを建設する計画を発表した。生成AIの計算需要の拡大を見込み、電力会社とも提携する。"},
        {"tag": "pos", "title": "ソフトバンク、全社員にAIエージェント活用を義務化　業務改革を加速",
         "published_at": "2026-09-02", "provider": "東京新聞" + _P,
         "chunk": "ソフトバンクは全社員に生成AIエージェントの業務活用を求める方針を打ち出した。社内コンテストで優れた活用事例を表彰し、若手の提案を事業化する仕組みも設けた。"},
        {"tag": "neg", "title": "ソフトバンクG、有利子負債の増加に懸念　格付け会社が注視",
         "published_at": "2026-11-18", "provider": "共同通信社" + _P,
         "chunk": "AI関連への巨額投資で、ソフトバンクグループの有利子負債が膨らんでいる。格付け会社は財務の健全性を注視しており、資産売却による資金確保の動向が焦点となる。"},
        {"tag": "neg", "title": "AI株の調整局面、ソフトバンクGの業績変動リスク大きく",
         "published_at": "2026-10-28", "provider": "時事通信社" + _P,
         "chunk": "米国市場でAI関連株が調整した局面では、ソフトバンクグループの株価も大きく下落した。投資事業の損益が市場動向に左右されやすい構造が改めて意識された。"},
    ],
    "ソニーグループ": [
        {"tag": "pos", "title": "ソニーG、ゲーム・音楽が好調で通期予想を上方修正",
         "published_at": "2026-11-08", "provider": "共同通信社" + _P,
         "chunk": "ソニーグループはゲームと音楽事業の好調を受け、通期の業績予想を上方修正した。ゲームの有料会員サービスの収益が伸び、音楽ストリーミングも堅調だった。"},
        {"tag": "pos", "title": "ソニー、アニメなどIP事業を強化　海外配信で収益拡大",
         "published_at": "2026-10-02", "provider": "時事通信社" + _P,
         "chunk": "ソニーグループはアニメを中心とした知的財産（IP）事業を強化している。海外の配信プラットフォームを通じた収益が拡大し、グループ横断での作品展開を進める。"},
        {"tag": "pos", "title": "ソニー、社内公募制度で若手が新規事業に挑戦",
         "published_at": "2026-07-15", "provider": "神奈川新聞" + _P,
         "chunk": "ソニーグループでは社内公募や新規事業提案制度を通じ、入社数年目の社員が事業立ち上げに参加する例が増えている。事業部をまたいだ異動もしやすい組織づくりを進める。"},
        {"tag": "neg", "title": "イメージセンサー事業、スマホ市場の減速で伸び悩み",
         "published_at": "2026-11-08", "provider": "共同通信社" + _P,
         "chunk": "ソニーグループの半導体事業は、スマートフォン市場の減速で主力のイメージセンサーの販売が伸び悩んだ。中国メーカーとの競争も激しくなっている。"},
        {"tag": "neg", "title": "ゲーム機の値上げ相次ぐ、部材高と為替が重荷",
         "published_at": "2026-09-12", "provider": "時事通信社" + _P,
         "chunk": "部材価格の高騰と為替の影響で、家庭用ゲーム機の値上げが相次いでいる。ソニーも一部地域で価格を改定しており、販売台数への影響が懸念されている。"},
    ],
}

# 企業名の別表記 → MOCK_ARTICLES のキー
ALIASES: dict[str, str] = {
    "トヨタ": "トヨタ自動車", "toyota": "トヨタ自動車",
    "ソフトバンク": "ソフトバンクグループ", "ソフトバンクg": "ソフトバンクグループ", "softbank": "ソフトバンクグループ",
    "ソニー": "ソニーグループ", "ソニーg": "ソニーグループ", "sony": "ソニーグループ",
}

# デモ用プリセット企業(UI のワンクリックボタン用)
DEMO_COMPANIES: list[str] = list(MOCK_ARTICLES.keys())

NEG_WORDS = ("リスク", "懸念", "課題", "逆風", "規制", "競合", "減益", "赤字", "不正", "問題",
             "構造変化", "下落", "負債", "弱気", "懸念点", "業績懸念")
POS_WORDS = ("決算", "業績", "成長", "投資", "提携", "注力", "新規", "働き方", "組織", "採用",
             "強み", "好調", "戦略", "事業", "人材")


def _resolve_company(query: str) -> str | None:
    q = query.lower()
    for name in MOCK_ARTICLES:
        if name.lower() in q:
            return name
    for alias, name in sorted(ALIASES.items(), key=lambda kv: -len(kv[0])):
        if alias in q:
            return name
    return None


def _query_tag(query: str) -> str | None:
    neg = any(w in query for w in NEG_WORDS)
    pos = any(w in query for w in POS_WORDS)
    if neg and not pos:
        return "neg"
    if pos and not neg:
        return "pos"
    return None  # 両方 or どちらもなし → 混ぜて返す


def _generic_articles(company: str) -> list[dict]:
    """未登録企業向けのテンプレート記事."""
    return [
        {"tag": "pos", "title": f"{company}、中間決算は増収　主力事業が堅調",
         "published_at": "2026-11-10", "provider": "共同通信社" + _P,
         "chunk": f"{company}の中間決算は、主力事業の販売が堅調で増収となった。新規事業への投資も継続し、通期見通しは据え置いた。"},
        {"tag": "pos", "title": f"{company}、デジタル人材の採用を拡大　新規事業を強化",
         "published_at": "2026-10-01", "provider": "時事通信社" + _P,
         "chunk": f"{company}はデジタル分野の人材採用を拡大し、新規事業の立ち上げを加速する。若手社員の提案制度も拡充する。"},
        {"tag": "neg", "title": f"{company}、原材料高と人手不足が収益の重荷に",
         "published_at": "2026-10-20", "provider": "共同通信社" + _P,
         "chunk": f"{company}は原材料価格の高騰と人手不足によるコスト増が収益を圧迫している。価格転嫁の進み具合が今後の焦点となる。"},
        {"tag": "neg", "title": f"{company}の業界で競争激化　海外勢の参入相次ぐ",
         "published_at": "2026-09-05", "provider": "時事通信社" + _P,
         "chunk": f"{company}が属する業界では海外企業の参入が相次ぎ、価格競争が激しくなっている。差別化戦略が問われている。"},
    ]


def mock_search(query: str, date_from: str | None, limit: int) -> list[Article]:
    company = _resolve_company(query)
    if company:
        pool = MOCK_ARTICLES[company]
    else:
        # クエリ先頭の語を企業名とみなす("〇〇 決算 成長" → "〇〇")
        head = query.split()[0] if query.split() else query
        pool = _generic_articles(head)

    tag = _query_tag(query)
    if tag:
        pool = [a for a in pool if a["tag"] == tag]
    if date_from:
        pool = [a for a in pool if a["published_at"] >= date_from]
    pool = sorted(pool, key=lambda a: a["published_at"], reverse=True) if not tag else pool

    return [
        {"title": a["title"], "published_at": a["published_at"], "provider": a["provider"], "chunk": a["chunk"]}
        for a in pool[:limit]
    ]
