// GaranScope Web 画面のスクリプト。web/index.html から /static/app.js として読み込む。
//
// 安全のための約束:
// - サーバーから届く文字列(LLM の要約・各項目・出典の見出しなど)は、必ず textContent か
//   createTextNode で DOM に入れる。innerHTML / outerHTML / insertAdjacentHTML / document.write は使わない
//   (tests/test_web.py で確認している)。
// - インラインの <script> は置かない。api.py の CSP で script-src 'self' に絞っている。
(() => {
  // schemas.MODE_LABELS が取れなかったときの予備
  const FALLBACK_LABELS = {
    investor: {
      summary: '会社の今の状況',
      positive_points: '強気の材料（追い風・成長の要因）',
      negative_points: '弱気の材料（リスク・懸念点）',
      action_items: '次の決算・株価で見ておきたい3つのこと',
    },
    student: {
      summary: 'ニュースから見た会社の今',
      positive_points: '公式サイトには載りにくい強みと注力分野',
      negative_points: '知っておきたい課題と逆風',
      action_items: '面接で聞ける逆質問3つ',
    },
  };
  const MODE_NAMES = { investor: '投資家', student: '就活生' };
  const HINTS = {
    investor: '決算や株価に関わる材料を中心にまとめます。',
    student: '会社の強みと課題、面接で聞ける質問をまとめます。',
  };
  const GROUPS = [
    ['positive_points', false],
    ['negative_points', false],
    ['action_items', true],
  ];

  const $ = (id) => document.getElementById(id);
  const el = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  };

  const state = { mode: 'investor', screen: 'start', es: null, labels: FALLBACK_LABELS };
  const input = $('company');

  // 会社名が長いと最後の1文字だけ折り返すので、文字数に応じて少し小さくする
  function setName(node, name) {
    node.textContent = name;
    const len = [...name].length;
    node.classList.toggle('long', len >= 9 && len < 13);
    node.classList.toggle('longer', len >= 13);
  }
  const runBtn = $('run');

  // ---- 画面の切り替え（ページ遷移なし） ---------------------------------
  function show(screen) {
    state.screen = screen;
    for (const id of ['start', 'running', 'result']) $(id).hidden = id !== screen;
    if (screen !== 'result') stopSpeaking();
    // ヘッダーには選んだ立場の名前だけを出す（ここでは切り替えない）
    $('head-mode').textContent = MODE_NAMES[state.mode];
    $('head-mode').hidden = screen === 'start';
    window.scrollTo({ top: 0, behavior: 'instant' });
  }

  // ---- 立場 -------------------------------------------------------------
  function setMode(mode) {
    if (!MODE_NAMES[mode]) return;
    state.mode = mode;
    document.body.dataset.mode = mode;
    document.querySelectorAll('.mode').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.mode === mode)));
    $('hint').textContent = HINTS[mode];
    refreshRuby();
  }
  document.querySelectorAll('.mode').forEach((b) => b.addEventListener('click', () => setMode(b.dataset.mode)));

  // ---- 会社名の入力と、流れる例 ------------------------------------------
  function syncInput() {
    const v = input.value.trim();
    runBtn.disabled = !v;
    document.querySelectorAll('#lane button').forEach((b) => b.classList.toggle('on', b.dataset.name === v));
  }
  input.addEventListener('input', syncInput);
  $('form').addEventListener('submit', (e) => { e.preventDefault(); run(); });
  runBtn.addEventListener('click', run);

  function buildLane(companies) {
    const lane = $('lane');
    lane.replaceChildren();
    if (!companies.length) return;
    // 横に流し続けるため、同じ並びを2組（各組は画面幅を超えるよう繰り返す）作る
    const reps = Math.max(1, Math.ceil(8 / companies.length));
    const half = Array.from({ length: reps }, () => companies).flat();
    [...half, ...half].forEach((name, i) => {
      const b = el('button', '', name);
      b.type = 'button';
      b.dataset.name = name;
      if (i >= companies.length) { b.tabIndex = -1; b.setAttribute('aria-hidden', 'true'); b.dataset.copy = '1'; }
      b.addEventListener('click', () => { input.value = name; syncInput(); runBtn.focus({ preventScroll: true }); });
      lane.append(b);
    });
    $('examples').hidden = false;
    refreshRuby();
  }

  // ---- 調査（/analyze の SSE） ------------------------------------------
  function closeStream() {
    if (state.es) { state.es.close(); state.es = null; }
    stopTrace();
  }

  function run() {
    const company = input.value.trim();
    if (!company) return;
    closeStream();
    rubyCache.clear();
    state.lastResult = null;
    show('running');
    $('run-label').textContent = `${MODE_NAMES[state.mode]}の立場で調べています`;
    setName($('run-company'), company);
    startTrace();

    const mode = state.mode;
    const url = `/analyze?company=${encodeURIComponent(company)}&mode=${encodeURIComponent(mode)}`;
    const es = new EventSource(url);
    state.es = es;
    let finished = false;

    es.onmessage = (e) => {
      if (es !== state.es) return;
      let ev;
      try { ev = JSON.parse(e.data); } catch { return; }
      if (ev.type === 'log') {
        addTrace(ev);
      } else if (ev.type === 'error') {
        addTrace({ action: 'error', message: 'エラーが起きたため、取得できた分でまとめます' });
      } else if (ev.type === 'result') {
        finished = true;
        closeStream();
        renderResult(ev);
      }
    };
    es.onerror = () => {
      if (finished || es !== state.es) return;
      closeStream();
      renderResult(emptyResult(company, mode, 'サーバーにつながりませんでした。サーバーが起動しているか確認して、もう一度お試しください。'));
    };
  }

  // ---- 調査中のトレース表示 ----------------------------------------------
  // agent.py のログ（action と message）を読み取り、経過時間・行動の種類・ツール呼び出し・
  // 新しく付いた出典番号として1行ずつ見せる。読み取れない文はそのまま表示する。
  // 記事の本文や見出しはここには出さない（GaranAI の利用ルール）。出すのは検索語・件数・出典番号だけ。
  const ACTION_NAMES = { think: 'think', search: 'search', fetch: 'fetch', synthesize: 'synth', error: 'error' };
  const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const trace = { start: 0, total: 0, clock: null, typing: null };

  function startTrace() {
    stopTrace();
    trace.start = performance.now();
    trace.total = 0;
    $('logs').replaceChildren();
    updateTraceMeta();
    trace.clock = setInterval(updateTraceMeta, 100);
  }

  function stopTrace() {
    clearInterval(trace.clock);
    trace.clock = null;
    finishTyping();
  }

  function elapsed() {
    return `${((performance.now() - trace.start) / 1000).toFixed(1)}s`;
  }

  function updateTraceMeta() {
    $('trace-meta').textContent = `${elapsed()}   出典 ${trace.total}件`;
  }

  // ev は /analyze の log イベント: { action, message, new_refs?, total_refs? }
  function addTrace(ev) {
    finishTyping();
    const { action } = ev;
    const logs = $('logs');
    logs.querySelectorAll('li.now').forEach((li) => li.classList.remove('now'));
    const li = el('li', 'rise now');
    const body = el('span', 'm');
    li.append(el('span', 't', elapsed()), el('span', 'a', ACTION_NAMES[action] || String(action || '')), body);
    logs.append(li);
    describeTrace(body, ev, String(ev.message || ''));
  }

  function describeTrace(body, ev, msg) {
    const { action } = ev;
    let m;
    // 「GaranAI検索: 『トヨタ 決算』（2026-01-01以降）」→ search_garanai("トヨタ 決算") を打ち込むように表示
    if (action === 'search' && (m = msg.match(/『(.+?)』(.*)$/))) {
      const code = el('code', 'call');
      body.append(code);
      const note = m[2].replace(/[（）()]/g, '').trim();
      if (note) body.append(el('span', 'note', note));
      typeInto(code, `search_garanai("${m[1]}")`);
      return;
    }
    // 取得: 件数と、新しく付いた出典番号（サーバーが送る実際の ref_id）を出す。文面から番号は推測しない
    if (action === 'fetch' && Array.isArray(ev.new_refs)) {
      m = msg.match(/(\d+)件取得/);
      if (m) body.append(el('span', '', `${m[1]}件`));
      const ids = ev.new_refs.map(Number).filter((n) => Number.isInteger(n) && n > 0);
      if (ids.length) {
        const refs = el('span', 'refs', '出典');
        ids.forEach((n, i) => {
          const num = el('span', 'n rise', String(n));
          num.style.animationDelay = `${(i * 0.12).toFixed(2)}s`;
          refs.append(num);
        });
        body.append(refs);
      }
      const total = Number(ev.total_refs);
      trace.total = Number.isFinite(total) ? Math.max(trace.total, total) : trace.total + ids.length;
      updateTraceMeta();
      return;
    }
    // 「…（検索方針を判断: Step 1/4）」→ 検索の方針を決めています step 1/4
    if (action === 'think' && (m = msg.match(/Step\s*(\d+)\s*\/\s*(\d+)/))) {
      body.append(document.createTextNode('検索の方針を決めています'), el('span', 'note', `step ${m[1]}/${m[2]}`));
      return;
    }
    // 「片側の視点に偏らないよう、反対側の観点…の追加検索を指示します。」→ 短く言い換える
    if (action === 'think' && msg.includes('反対側の観点')) {
      body.textContent = '反対側の観点も調べます';
      return;
    }
    // 「収集した一次報道 7件をもとに…生成中...」→ 出典7件からレポートを書いています
    if (action === 'synthesize' && (m = msg.match(/(\d+)件をもとに/))) {
      body.textContent = `出典${m[1]}件からレポートを書いています`;
      return;
    }
    body.textContent = msg.replace(/(\.{3}|…)$/, '');
  }

  function typeInto(node, text) {
    if (reduceMotion) { node.textContent = text; return; }
    const chars = [...text];
    let i = 0;
    node.textContent = '';
    const timer = setInterval(() => {
      i += 1;
      node.textContent = chars.slice(0, i).join('');
      if (i >= chars.length) finishTyping();
    }, 28);
    trace.typing = { node, text, timer };
  }

  function finishTyping() {
    if (!trace.typing) return;
    clearInterval(trace.typing.timer);
    trace.typing.node.textContent = trace.typing.text;
    trace.typing = null;
  }

  $('stop').addEventListener('click', () => { closeStream(); show('start'); input.focus(); });
  $('again').addEventListener('click', () => {
    closeStream();
    input.value = '';
    syncInput();
    show('start');
    input.focus();
  });

  // ---- 結果 -------------------------------------------------------------
  function emptyResult(company, mode, message) {
    return {
      type: 'result', mode, company,
      data: { summary: message, positive_points: [], negative_points: [], action_items: [] },
      sources: [],
    };
  }

  // 本文中の [1] を「出典1」リンクに置き換える。使った番号を返す
  // marks を渡すと、文の部分に重要用語のマーカーを付ける（下の「重要用語のマーカー」）
  function appendWithRefs(node, text, known, marks) {
    const used = new Set();
    const parts = String(text || '').split(/\s*\[(\d+)\]/);
    parts.forEach((part, i) => {
      if (i % 2 === 0) { if (part) appendMarked(node, part, marks); return; }
      const n = Number(part);
      if (known.has(n)) { node.append(refLink(n)); used.add(n); }
    });
    return used;
  }

  // href は数字の出典番号(#src-1 など)からだけ作る。サーバーの文字列を URL に入れない
  function refLink(n) {
    const a = el('a', 'ref', `出典${n}`);
    a.href = `#src-${n}`;
    a.setAttribute('aria-label', `出典${n}を見る`);
    a.addEventListener('click', () => highlight(n));
    return a;
  }

  function highlight(n) {
    document.querySelectorAll('#sources li').forEach((li) => li.classList.toggle('hl', li.dataset.ref === String(n)));
  }

  // 項目は最初は見出しだけを見せ、見出しをタップすると説明と出典が開く
  function pointBody(p, id, known, marks) {
    const box = el('div', 'body');
    const title = String(p.title || '').trim(); // 見出しはもともと太字なのでマーカーを付けない
    const detail = el('p', 'detail');
    const used = appendWithRefs(detail, p.detail, known, marks);
    (p.refs || []).map(Number).filter((n) => known.has(n) && !used.has(n)).forEach((n) => detail.append(refLink(n)));

    // 説明が見出しと同じで出典もないときは、開くものがないので見出しだけを出す
    const detailText = String(p.detail || '').replace(/\s*\[\d+\]/g, '').trim();
    if ((!detailText || detailText === title) && !detail.querySelector('.ref')) {
      box.append(el('p', 'plain', title));
      return box;
    }

    detail.id = `detail-${id}`;
    detail.hidden = true;
    const toggle = el('button', 'toggle');
    toggle.type = 'button';
    toggle.setAttribute('aria-expanded', 'false');
    toggle.setAttribute('aria-controls', detail.id);
    toggle.append(el('span', 'title', title), chevron());
    toggle.addEventListener('click', () => {
      const open = toggle.getAttribute('aria-expanded') !== 'true';
      toggle.setAttribute('aria-expanded', String(open));
      detail.hidden = !open;
    });
    box.append(toggle, detail);
    return box;
  }

  function chevron() {
    const NS = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(NS, 'svg');
    for (const [k, v] of Object.entries({
      class: 'chev', width: '14', height: '14', viewBox: '0 0 14 14', fill: 'none', stroke: 'currentColor',
      'stroke-width': '2', 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true',
    })) svg.setAttribute(k, v);
    const path = document.createElementNS(NS, 'path');
    path.setAttribute('d', 'M3 5l4 4 4-4');
    svg.append(path);
    return svg;
  }

  function renderResult(ev) {
    const mode = MODE_NAMES[ev.mode] ? ev.mode : state.mode;
    const L = { ...FALLBACK_LABELS[mode], ...(state.labels[mode] || {}) };
    const data = ev.data || {};
    const sources = Array.isArray(ev.sources) ? ev.sources : [];
    const known = new Set(sources.map((s) => Number(s.ref_id)));
    state.lastResult = { ev, L };

    setName($('res-company'), ev.company || input.value.trim());
    $('basis').textContent = sources.length ? `${sources.length}件の記事をもとにまとめました` : '';
    $('basis').hidden = !sources.length;
    $('h-summary').textContent = L.summary;
    const summary = $('summary');
    summary.replaceChildren();
    appendWithRefs(summary, data.summary, known, markBudget(mode, new Set(), 3)); // 要約は3語まで

    const groups = $('groups');
    groups.replaceChildren();
    let k = 0;
    for (const [key, numbered] of GROUPS) {
      const items = Array.isArray(data[key]) ? data[key] : [];
      if (!items.length) continue;
      const sec = el('section', 'block');
      sec.append(el('h2', '', L[key]));
      const ol = el('ol', 'points');
      const sectionTerms = new Set(); // 同じ言葉は同じ区分で最初の1回だけ
      items.forEach((p, i) => {
        const li = el('li', 'rise');
        li.style.animationDelay = `${(k++ * 0.07).toFixed(2)}s`;
        if (numbered) li.append(el('span', 'no', String(i + 1)));
        li.append(pointBody(p, `${key}-${i}`, known, markBudget(mode, sectionTerms, 1))); // 説明は1語まで
        ol.append(li);
      });
      sec.append(ol);
      groups.append(sec);
    }

    const list = $('sources');
    list.replaceChildren();
    sources.forEach((s) => {
      const li = el('li');
      li.id = `src-${s.ref_id}`;
      li.dataset.ref = String(s.ref_id);
      const body = el('div');
      body.append(el('span', 'provider', s.provider || ''), el('span', 'date', s.published_at || ''), el('br'), document.createTextNode(s.title || ''));
      li.append(el('span', 'n', String(s.ref_id)), body);
      list.append(li);
    });
    $('sources-block').hidden = !sources.length;
    $('speak').hidden = !canSpeak;

    show('result');
    refreshRuby();
  }

  // ---- 重要用語のマーカー ---------------------------------------------------
  // 立場ごとの用語の一覧に一致した言葉にだけ、薄いマーカー（<strong class="term">）を付ける。
  // 付ける条件:
  //   - 1文に1語まで。項目の説明は1語まで、要約は3語まで
  //   - 同じ言葉は、同じ区分の中で最初の1回だけ
  //   - 1文に候補が複数あるときは、リスクの言葉（risk）を優先し、次に文の前のほうを選ぶ
  //   - 項目の見出し・出典の見出し（記事そのもの）・会社名には付けない。数字だけの語は一覧に入れない
  // 一覧はチームで足したり削ったりしてよい。別の言葉の一部になる言葉は TERM_EXCLUDE で除く。
  const TERMS = {
    investor: {
      risk: ['下方修正', '減益', '減収', '赤字', '減損', '関税', '規制', '訴訟', 'リコール', '不正', '撤退', '債務'],
      other: ['上方修正', '過去最高', '最高益', '営業利益', '営業益', '純利益', '経常利益', '売上高', '増益', '増収', '黒字',
        '自社株買い', '株主還元', '増配', '配当', '設備投資', '買収', '提携', '新規事業'],
    },
    student: {
      risk: ['人手不足', '長時間労働', '希望退職', 'リストラ', '競争激化', '再編', '撤退', '赤字', '不正', '規制', '関税'],
      other: ['プロジェクト制', 'リモート勤務', '在宅勤務', '副業', '裁量', '若手', '新卒採用', '中途採用', '採用拡大', '研修', '育成',
        '新規事業', '海外展開', '設備投資', '買収', '提携'],
    },
  };
  // その言葉が、より長い別の言葉の一部として出てきたときは付けない
  const TERM_EXCLUDE = { 不正: ['不正確'], 配当: ['配当性向'] };
  const SENTENCE_END = /[。！？!?]$/;

  function markBudget(mode, used, budget) {
    const t = TERMS[mode] || TERMS.investor;
    return { terms: [...t.risk.map((term) => ({ term, risk: true })), ...t.other.map((term) => ({ term, risk: false }))], used, budget, inSentence: false };
  }

  function isExcluded(text, at, term) {
    return (TERM_EXCLUDE[term] || []).some((word) => {
      for (let j = text.indexOf(word); j !== -1; j = text.indexOf(word, j + 1)) {
        if (j <= at && at + term.length <= j + word.length) return true;
      }
      return false;
    });
  }

  // 1文の中から付ける言葉を1つ選ぶ。リスクの言葉を優先し、同じ優先度なら文の前のほうを選ぶ
  function pickTerm(sentence, marks) {
    let best = null;
    for (const { term, risk } of marks.terms) {
      if (marks.used.has(term)) continue;
      for (let at = sentence.indexOf(term); at !== -1; at = sentence.indexOf(term, at + 1)) {
        if (isExcluded(sentence, at, term)) continue;
        if (!best || (risk && !best.risk) || (risk === best.risk && at < best.at)) best = { term, at, risk };
        break;
      }
    }
    return best;
  }

  function appendMarked(node, text, marks) {
    if (!marks) { node.append(document.createTextNode(text)); return; }
    const sentences = text.match(/[^。！？!?]*[。！？!?]?/g).filter(Boolean);
    for (const sentence of sentences) {
      let rest = sentence;
      if (!marks.inSentence && marks.budget > 0) {
        const hit = pickTerm(sentence, marks);
        if (hit) {
          if (hit.at) node.append(document.createTextNode(sentence.slice(0, hit.at)));
          node.append(el('strong', 'term', hit.term));
          rest = sentence.slice(hit.at + hit.term.length);
          marks.used.add(hit.term);
          marks.budget -= 1;
          marks.inSentence = true;
        }
      }
      if (rest) node.append(document.createTextNode(rest));
      if (SENTENCE_END.test(sentence)) marks.inSentence = false; // 文が終わったら次の文でまた選べる
    }
  }

  // ---- 読みやすさ（ふりがな・文字の大きさ・読み上げ） ----------------------------
  // ふりがなは POST /ruby で「区切りと読み」を受け取り、<ruby> 要素として組み立てる（innerHTML は使わない）。
  // 出典の見出し（GaranAI の記事そのもの）にはふりがなを付けない。
  // 読みは表示中の文字の分だけ持ち、新しく調べるときに消す（結果を保存しない）。
  const KANJI = /[\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF々〆ヶ]/;
  const RUBY_ROOTS = ['head', 'start', 'result'];
  const RUBY_SKIP = '#sources-block, rt, input, textarea, svg';
  const RUBY_LEVELS = ['none', 'hard', 'all'];
  const RUBY_MAX_TEXTS = 200;
  const RUBY_MAX_CHARS = 8000; // api.py の RUBY_MAX_CHARS と同じ
  const reading = { ruby: 'none', level: 'hard', size: 'normal' }; // level: ふりがなを付けるときの段階
  const rubyCache = new Map();
  const rubySources = new WeakMap(); // ふりがなを付けた span → 元の文字
  let rubyGen = 0;
  let rubyTimer = null;

  // 設定（ふりがなの段階・文字の大きさ）だけをブラウザに残す。分析結果は残さない
  function loadReading() {
    try {
      const saved = JSON.parse(localStorage.getItem('garanscope.reading') || '{}');
      if (saved && RUBY_LEVELS.includes(saved.ruby)) reading.ruby = saved.ruby;
      if (saved && (saved.level === 'hard' || saved.level === 'all')) reading.level = saved.level;
      if (saved && saved.size === 'large') reading.size = 'large';
    } catch { /* 保存できない環境では毎回ふつうの表示 */ }
  }

  function setReading(patch) {
    Object.assign(reading, patch);
    try { localStorage.setItem('garanscope.reading', JSON.stringify(reading)); } catch { /* 保存できなくても動く */ }
    document.body.dataset.ruby = reading.ruby;
    document.body.classList.toggle('large', reading.size === 'large');
    $('ruby-toggle').setAttribute('aria-pressed', String(reading.ruby !== 'none'));
    $('ruby-levels').hidden = reading.ruby === 'none';
    document.querySelectorAll('#ruby-levels [data-ruby]').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.ruby === reading.ruby)));
    $('size-toggle').setAttribute('aria-pressed', String(reading.size === 'large'));
    $('ruby-hint').textContent = '';
    refreshRuby();
  }

  // 画面の文字を書き換えたあとに呼ぶ。続けて呼ばれても1回にまとめる
  function refreshRuby() {
    clearTimeout(rubyTimer);
    rubyTimer = setTimeout(applyRuby, 0);
  }

  function clearRuby() {
    document.querySelectorAll('span.rb').forEach((wrap) => wrap.replaceWith(document.createTextNode(rubySources.get(wrap) ?? '')));
  }

  function collectTextNodes() {
    const nodes = [];
    for (const id of RUBY_ROOTS) {
      const walker = document.createTreeWalker($(id), NodeFilter.SHOW_TEXT, {
        acceptNode: (n) => (KANJI.test(n.data) && !n.parentElement.closest(RUBY_SKIP) ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT),
      });
      while (walker.nextNode()) nodes.push(walker.currentNode);
    }
    return nodes;
  }

  async function fetchRuby(texts) {
    const batches = [];
    let batch = [];
    let chars = 0;
    for (const t of texts) {
      if (batch.length && (batch.length >= RUBY_MAX_TEXTS || chars + t.length > RUBY_MAX_CHARS)) {
        batches.push(batch);
        batch = [];
        chars = 0;
      }
      batch.push(t);
      chars += t.length;
    }
    if (batch.length) batches.push(batch);
    for (const b of batches) {
      const send = () => fetch('/ruby', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ texts: b }) });
      let res = await send();
      if (res.status === 503 && res.headers.get('Retry-After')) { // 混み合っているときは1回だけ待って再試行
        await new Promise((r) => setTimeout(r, 2000));
        res = await send();
      }
      if (!res.ok) throw new Error(`/ruby ${res.status}`);
      const body = await res.json();
      b.forEach((t, i) => { if (Array.isArray(body.results?.[i])) rubyCache.set(t, body.results[i]); });
    }
  }

  async function applyRuby() {
    const gen = ++rubyGen;
    clearRuby();
    if (reading.ruby === 'none') return;
    const nodes = collectTextNodes();
    const need = [...new Set(nodes.map((n) => n.data))].filter((t) => !rubyCache.has(t) && t.length <= RUBY_MAX_CHARS);
    try {
      if (need.length) await fetchRuby(need);
    } catch (err) {
      console.warn('ふりがなを取得できませんでした', err);
      if (gen === rubyGen) $('ruby-hint').textContent = 'ふりがなを付けられませんでした。時間をおいて、もう一度お試しください。';
      return;
    }
    if (gen !== rubyGen) return; // 待っている間に設定や画面が変わった
    for (const node of nodes) {
      const segs = rubyCache.get(node.data);
      if (!segs || !node.isConnected) continue;
      const wrap = el('span', 'rb');
      rubySources.set(wrap, node.data);
      for (const seg of segs) {
        const text = String(seg.text ?? '');
        if (seg.ruby && (reading.ruby === 'all' || seg.hard)) {
          const r = document.createElement('ruby');
          r.append(document.createTextNode(text), el('rt', '', String(seg.ruby)));
          wrap.append(r);
        } else {
          wrap.append(document.createTextNode(text));
        }
      }
      node.replaceWith(wrap);
    }
  }

  // 読み上げ: ブラウザの音声合成で、会社名・要約・各区分の見出しを読む（出典番号は読まない）
  const canSpeak = 'speechSynthesis' in window && typeof window.SpeechSynthesisUtterance === 'function';

  function speechText() {
    if (!state.lastResult) return '';
    const { ev, L } = state.lastResult;
    const data = ev.data || {};
    const clean = (t) => String(t || '').replace(/\s*\[\d+\]/g, '').replace(/[。．.\s]+$/, '').trim();
    const parts = [clean(ev.company), clean(L.summary), clean(data.summary)];
    for (const [key] of GROUPS) {
      const items = Array.isArray(data[key]) ? data[key] : [];
      if (!items.length) continue;
      parts.push(clean(L[key]));
      items.forEach((p, i) => parts.push(`${i + 1}、${clean(p.title)}`));
    }
    return parts.filter(Boolean).join('。\n');
  }

  function setSpeakLabel(on) {
    const b = $('speak');
    b.textContent = on ? '読み上げを止める' : '読み上げる';
    b.setAttribute('aria-pressed', String(on));
    refreshRuby();
  }

  function stopSpeaking() {
    if (canSpeak && (speechSynthesis.speaking || speechSynthesis.pending)) speechSynthesis.cancel();
    if ($('speak').getAttribute('aria-pressed') === 'true') setSpeakLabel(false);
  }

  function toggleSpeak() {
    if (!canSpeak) return;
    if (speechSynthesis.speaking || speechSynthesis.pending) { stopSpeaking(); return; }
    const u = new SpeechSynthesisUtterance(speechText());
    u.lang = 'ja-JP';
    const voice = speechSynthesis.getVoices().find((v) => (v.lang || '').replace('_', '-').startsWith('ja'));
    if (voice) u.voice = voice;
    u.onend = () => setSpeakLabel(false);
    u.onerror = () => setSpeakLabel(false);
    speechSynthesis.speak(u);
    setSpeakLabel(true);
  }

  // 「ふりがな」を押すと前回の段階で付き、もう一度押すと外れる。段階は付けているときだけ選べる
  $('ruby-toggle').addEventListener('click', () => setReading({ ruby: reading.ruby === 'none' ? reading.level : 'none' }));
  document.querySelectorAll('#ruby-levels [data-ruby]').forEach((b) => b.addEventListener('click', () => setReading({ ruby: b.dataset.ruby, level: b.dataset.ruby })));
  $('size-toggle').addEventListener('click', () => setReading({ size: reading.size === 'large' ? 'normal' : 'large' }));
  $('speak').addEventListener('click', toggleSpeak);

  // ---- 起動時 -----------------------------------------------------------
  loadReading();
  setReading({});
  setMode('investor');
  syncInput();
  fetch('/presets')
    .then((r) => (r.ok ? r.json() : Promise.reject(r.status)))
    .then((p) => {
      if (p.labels) state.labels = p.labels;
      buildLane(Array.isArray(p.companies) ? p.companies : []);
    })
    .catch(() => {});
  fetch('/health')
    .then((r) => (r.ok ? r.json() : Promise.reject(r.status)))
    .then((h) => { $('mock-note').hidden = !h.use_mock; })
    .catch(() => {});
})();
