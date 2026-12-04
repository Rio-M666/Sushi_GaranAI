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
    $('top-modes').hidden = screen === 'start';
    window.scrollTo({ top: 0, behavior: 'instant' });
  }

  // ---- 立場 -------------------------------------------------------------
  function setMode(mode) {
    if (!MODE_NAMES[mode]) return;
    const changed = mode !== state.mode;
    state.mode = mode;
    document.body.dataset.mode = mode;
    document.querySelectorAll('.mode').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.mode === mode)));
    $('hint').textContent = HINTS[mode];
    if (changed && state.screen !== 'start') run();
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
  function appendWithRefs(node, text, known) {
    const used = new Set();
    const parts = String(text || '').split(/\s*\[(\d+)\]/);
    parts.forEach((part, i) => {
      if (i % 2 === 0) { if (part) node.append(document.createTextNode(part)); return; }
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
  function pointBody(p, id, known) {
    const box = el('div', 'body');
    const title = String(p.title || '').trim();
    const detail = el('p', 'detail');
    const used = appendWithRefs(detail, p.detail, known);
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

    setName($('res-company'), ev.company || input.value.trim());
    $('basis').textContent = sources.length ? `${sources.length}件の記事をもとにまとめました` : '';
    $('basis').hidden = !sources.length;
    $('h-summary').textContent = L.summary;
    const summary = $('summary');
    summary.replaceChildren();
    appendWithRefs(summary, data.summary, known);

    const groups = $('groups');
    groups.replaceChildren();
    let k = 0;
    for (const [key, numbered] of GROUPS) {
      const items = Array.isArray(data[key]) ? data[key] : [];
      if (!items.length) continue;
      const sec = el('section', 'block');
      sec.append(el('h2', '', L[key]));
      const ol = el('ol', 'points');
      items.forEach((p, i) => {
        const li = el('li', 'rise');
        li.style.animationDelay = `${(k++ * 0.07).toFixed(2)}s`;
        if (numbered) li.append(el('span', 'no', String(i + 1)));
        li.append(pointBody(p, `${key}-${i}`, known));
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

    show('result');
  }

  // ---- 起動時 -----------------------------------------------------------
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
