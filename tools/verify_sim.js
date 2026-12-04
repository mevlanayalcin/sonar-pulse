// Headless harness: runs the real <script> from sonar-pulse/index.html in a Node vm with a stubbed
// DOM / WebAudio / fetch and a simulated audio clock. Results are read back from the DOM only.
const fs = require('fs'), vm = require('vm'), path = require('path');
const SITE = process.argv[2] || path.join(__dirname, '..');
const html = fs.readFileSync(path.join(SITE, 'index.html'), 'utf8');
const script = html.slice(html.indexOf('<script>') + 8, html.lastIndexOf('</script>'));
const beatmap = JSON.parse(fs.readFileSync(path.join(SITE, 'beatmap.json'), 'utf8'));

function mulberry(a) { return () => { a |= 0; a = a + 0x6D2B79F5 | 0; let t = Math.imul(a ^ a >>> 15, 1 | a); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; }; }
function gauss(r) { return Math.sqrt(-2 * Math.log(1 - r())) * Math.cos(2 * Math.PI * r()); }

function makeWorld({ search = '', store = {} } = {}) {
  let clock = 0;                                   // seconds, shared by AudioContext.currentTime and performance.now
  const els = {}, log = { voices: [], duckCalls: 0, errors: [] };
  class CL { constructor() { this.s = new Set(); } add(c) { this.s.add(c); } remove(c) { this.s.delete(c); } contains(c) { return this.s.has(c); }
    toggle(c, f) { const on = f === undefined ? !this.s.has(c) : !!f; if (on) this.s.add(c); else this.s.delete(c); return on; } }
  const ctx2d = new Proxy({}, { get: (t, k) => (k in t ? t[k] : () => ({ addColorStop() {} })), set: (t, k, v) => { t[k] = v; return true; } });
  class El {
    constructor(id) { this.id = id; this.style = {}; this.dataset = {}; this.textContent = ''; this.innerHTML = ''; this.value = '0'; this.L = {}; this.classList = new CL(); this.tagName = 'DIV'; }
    addEventListener(t, f) { (this.L[t] = this.L[t] || []).push(f); }
    fire(t, e = {}) { (this.L[t] || []).forEach(f => f(Object.assign({ preventDefault() {}, currentTarget: this, target: this, timeStamp: clock * 1000 }, e))); }
    getContext(type) { return type === '2d' ? ctx2d : null; }
    focus() {} blur() {} get offsetWidth() { return 0; }
  }
  const byId = id => els[id] || (els[id] = new El(id));
  const pads = [0, 1, 2, 3].map(l => { const e = new El('pad' + l); e.dataset.lane = String(l); return e; });
  const diffBtns = ['easy', 'normal', 'hard'].map(d => { const e = new El('diff-' + d); e.dataset.diff = d; return e; });
  const sliders = [byId('offsetStart'), byId('offsetPause')];
  const document = { L: {}, hidden: false, getElementById: byId, createElement: () => new El('tmp'),
    querySelectorAll: q => q === '.pad' ? pads : q === '#diffRow .mode-btn' ? diffBtns : q === '.offset-slider' ? sliders : [],
    addEventListener(t, f) { (this.L[t] = this.L[t] || []).push(f); } };
  const param = () => ({ value: 1, setValueAtTime() {}, linearRampToValueAtTime() {}, exponentialRampToValueAtTime() {}, cancelScheduledValues() {},
    setTargetAtTime(v) { if (Math.abs(v - 0.18) < 1e-9) log.duckCalls++; } });
  const node = extra => Object.assign({ connect() {}, disconnect() {}, gain: param(), frequency: param(), threshold: param(), knee: param(), ratio: param(), attack: param(), release: param() }, extra);
  class AudioContext {
    constructor() { this.state = 'running'; this.destination = node(); }
    get currentTime() { return clock; }
    createGain() { return node(); } createDynamicsCompressor() { return node(); } createBiquadFilter() { return node(); }
    createAnalyser() { return node({ frequencyBinCount: 512, getByteFrequencyData() {} }); }
    createOscillator() { return node({ start() {}, stop() {} }); }
    createBufferSource() { const n = node({ buffer: null, start() { if (n.buffer) log.voices.push(n.buffer.name); }, stop() {} }); return n; }
    decodeAudioData(ab, res) { const b = { name: ab.__name, duration: 1 }; res(b); return Promise.resolve(b); }
    resume() { this.state = 'running'; return Promise.resolve(); } suspend() { this.state = 'suspended'; return Promise.resolve(); }
  }
  const timers = [];
  const win = { L: {}, innerWidth: 1366, innerHeight: 768, devicePixelRatio: 1, AudioContext,
    addEventListener(t, f) { (this.L[t] = this.L[t] || []).push(f); } };
  let raf = null;
  const sandbox = { window: win, document, location: { search }, URLSearchParams, console: { warn: (...a) => log.errors.push(a.join(' ')), log() {}, error: (...a) => log.errors.push(a.join(' ')) },
    localStorage: { getItem: k => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); } },
    performance: { now: () => clock * 1000 }, requestAnimationFrame: f => { raf = f; return 1; },
    setTimeout: (f, ms) => { timers.push({ at: clock + ms / 1000, f }); return timers.length; }, clearTimeout() {},
    fetch: async url => url === 'beatmap.json'
      ? { ok: true, json: async () => JSON.parse(JSON.stringify(beatmap)) }
      : { ok: true, headers: { get: () => null }, body: null, arrayBuffer: async () => { const ab = new ArrayBuffer(8); ab.__name = url.replace(/^audio\/|\.mp3$/g, ''); return ab; } },
    Math, Float32Array, Uint8Array, Promise, JSON, Object, Array, String, Number, isFinite, parseInt, parseFloat, Error };
  sandbox.Math = Object.create(Math); sandbox.Math.random = mulberry(7);
  vm.createContext(sandbox);
  vm.runInContext(script, sandbox, { filename: 'sonar-index.js' });
  const tick = () => new Promise(r => setImmediate(r));
  return {
    els, byId, pads, diffBtns, store, log, win, sandbox,
    get clock() { return clock; }, set clock(v) { clock = v; },
    frame() { const f = raf; if (f) f(clock * 1000); },
    key(code) { (win.L.keydown || []).forEach(f => f({ code, repeat: false, timeStamp: clock * 1000, preventDefault() {}, target: null })); },
    tick,
  };
}

// taps: array of {t (song seconds), lane}; returns DOM-observed results
async function play({ difficulty = 'normal', taps = [], search = '', store = {} }) {
  const w = makeWorld({ search, store });
  const codes = ['KeyD', 'KeyF', 'KeyJ', 'KeyK'];
  for (let i = 0; i < 5; i++) await w.tick();                         // let the prefetch settle
  w.diffBtns.find(b => b.dataset.diff === difficulty).fire('click');
  w.clock = 1.0;
  const seek = Math.max(0, parseFloat(new URLSearchParams(search).get('seek') || '0') || 0);
  w.byId('startBtn').fire('click');
  for (let i = 0; i < 20; i++) await w.tick();
  const startTime = w.clock + 0.15 - seek;                             // mirrors startGame(): t0 = currentTime + 0.15
  const end = w.byId('endOverlay');
  taps = taps.slice().sort((a, b) => a.t - b.t);
  let ti = 0, frames = 0, duckedFrames = 0, minAccShown = 101, guard = 0;
  while (end.classList.contains('hidden') || !w.byId('rankBig').textContent) {
    const next = w.clock + 1 / 60;
    while (ti < taps.length && startTime + taps[ti].t <= next) {
      w.clock = Math.max(w.clock, startTime + taps[ti].t); w.key(codes[taps[ti].lane]); ti++;
    }
    w.clock = next; w.frame(); frames++;
    if (w.pads.some(p => p.classList.contains('ducked'))) duckedFrames++;
    const a = parseFloat(w.byId('accVal').textContent); if (!isNaN(a) && frames > 600) minAccShown = Math.min(minAccShown, a);
    if (++guard > 60 * 400) throw new Error('song never finished');
    if (w.byId('rankBig').textContent && !end.classList.contains('hidden')) break;
  }
  const best = w.store['sonarpulse.best.' + difficulty];
  return { difficulty, rank: w.byId('rankBig').textContent, acc: parseFloat(w.byId('resAcc').textContent), hudAcc: parseFloat(w.byId('accVal').textContent),
    score: w.byId('resScore').textContent, judge: w.byId('resJudge').textContent, ghosts: +(/GHOST TAPS (\d+)/.exec(w.byId('ghostLine').textContent) || [0, 0])[1],
    kicker: w.byId('endKicker').textContent, fail: w.byId('endCard').classList.contains('fail'), bestLine: w.byId('bestLine').innerHTML.replace(/<\/?b>/g, ''),
    savedBest: best === undefined ? null : +best, voices: w.log.voices.filter(v => v.startsWith('vo_')), banner: w.byId('voiceBanner').textContent,
    duckCalls: w.log.duckCalls, duckedPct: +(100 * duckedFrames / frames).toFixed(1), songSeconds: +(frames / 60).toFixed(1), notes: w.byId('noteCountSpec').textContent, errors: w.log.errors };
}

// Build the per-difficulty chart with the game's own buildChart() source (sliced out of the page script)
function chartFor(d) {
  const a = script.indexOf('  function estimateGridPhase'), b = script.indexOf('  /* ============================== ASSET LOADING');
  const consts = /const SIXTEENTH = [^\n]+\n\s*const BEAT = [^\n]+/.exec(script)[0];
  const src = `(function(){ ${consts}; let gridPhase = 0, chartCache = {}; const rawMap = ${JSON.stringify(beatmap)};\n${script.slice(a, b)}\n gridPhase = mapPhase(rawMap); return buildChart(${JSON.stringify(d)}); })()`;
  return vm.runInNewContext(src, { Math, JSON, isFinite });
}
function mashTaps(rate, mode, dur, seed) {
  const r = mulberry(seed), taps = [];
  let i = 0;
  for (let t = 0.5; t < dur; t += 1 / rate, i++) {
    if (mode === 'all4') for (let l = 0; l < 4; l++) taps.push({ t, lane: l });
    else if (mode === 'roundrobin') taps.push({ t, lane: i % 4 });
    else if (mode === 'random') taps.push({ t: t + (r() - 0.5) / rate, lane: Math.floor(r() * 4) });
    else if (mode === 'drumsonly') taps.push({ t, lane: 0 });
  }
  return taps;
}
function humanTaps(sigma, skip, extra, seed, notes = beatmap.notes) {
  const r = mulberry(seed), taps = [];
  for (const n of notes) { if (r() < skip) continue; taps.push({ t: n.t + gauss(r) * sigma, lane: n.lane }); }
  const nExtra = Math.round(notes.length * extra);
  for (let i = 0; i < nExtra; i++) taps.push({ t: 3 + r() * (beatmap.duration - 6), lane: Math.floor(r() * 4) });
  return taps;
}

(async () => {
  const out = []; let ok = true;
  const check = (name, cond, detail) => { ok = ok && cond; out.push(`${cond ? 'PASS' : 'FAIL'}  ${name}  ${detail}`); };
  const show = r => `rank ${r.rank} acc ${r.acc}% (HUD ${r.hudAcc}%) score ${r.score} P/G/M ${r.judge} ghosts ${r.ghosts} | "${r.kicker}" fail=${r.fail} saved=${r.savedBest} voices=[${r.voices}] duckedFrames=${r.duckedPct}%`;
  const dur = beatmap.duration;

  // 1. idle
  const idle = await play({});
  check('idle -> SIGNAL LOST', idle.fail && idle.kicker === 'SIGNAL LOST · RECALIBRATE' && idle.rank === 'D' && idle.acc === 0 && idle.savedBest === null && !idle.voices.includes('vo_complete') && !/MAPPED|COMPLETE/.test(idle.kicker + idle.banner), show(idle));

  // 2. blind mashing, every difficulty x rate x pattern
  let worst = null;
  for (const difficulty of ['easy', 'normal', 'hard']) for (const rate of [1, 1.5, 2.1, 3, 3.6, 5, 7, 10]) for (const mode of ['all4', 'roundrobin', 'random', 'drumsonly']) {
    const r = await play({ difficulty, taps: mashTaps(rate, mode, dur, 11 + rate * 10) });
    r.label = `${difficulty} ${mode} ${rate}/s`;
    if (!worst || r.acc > worst.acc) worst = r;
    if (mode === 'all4' && [3.6, 5, 7].includes(rate) && ((difficulty === 'easy' && rate === 3.6) || (difficulty === 'normal' && rate === 5) || (difficulty === 'hard' && rate === 7)))
      check(`mash ${r.label} (audit case)`, r.rank === 'D' && r.acc < 35 && r.fail && r.savedBest === null && r.duckedPct > 50, show(r));
    if (!(r.rank === 'D' && r.acc < 35 && r.fail && r.savedBest === null)) check(`mash ${r.label}`, false, show(r));
  }
  check('mash worst case over 96 runs (3 difficulties x 8 rates x 4 patterns)', worst.rank === 'D' && worst.acc < 35 && worst.savedBest === null, `[${worst.label}] ` + show(worst));

  // 3. honest play still ranks and saves
  const perfect = await play({ taps: beatmap.notes.map(n => ({ t: n.t, lane: n.lane })) });
  check('frame-perfect play -> S+ saved', perfect.rank === 'S+' && perfect.acc === 100 && !perfect.fail && perfect.savedBest > 0 && perfect.voices.includes('vo_complete') && /MAPPED/.test(perfect.kicker), show(perfect));
  const good = await play({ taps: humanTaps(0.028, 0.02, 0.01, 5) });
  check('good human (sigma 28 ms, 2% skipped, 1% stray)', !good.fail && ['S+', 'S', 'A'].includes(good.rank) && good.savedBest > 0, show(good));
  const avg = await play({ taps: humanTaps(0.055, 0.08, 0.04, 6) });
  check('average human (sigma 55 ms, 8% skipped, 4% stray)', !avg.fail && avg.acc >= 50 && avg.savedBest > 0, show(avg));
  for (const d of ['easy', 'hard']) {
    const chart = chartFor(d);
    const r = await play({ difficulty: d, taps: humanTaps(0.022, 0.02, 0.01, 9, chart) });
    check(`good human on ${d} (${chart.length} notes)`, !r.fail && ['S+', 'S', 'A'].includes(r.rank) && r.savedBest > 0 && +r.notes === chart.length, show(r));
  }

  // 4. a tap 0.14-0.35 s away from a note is now a ghost (was free)
  const off = await play({ taps: beatmap.notes.map(n => ({ t: n.t - 0.2, lane: n.lane })) });
  check('every tap 200 ms early -> all ghosts', off.ghosts >= beatmap.notes.length * 0.95 && off.fail && off.acc < 5, show(off));

  // 5. ?seek= cannot rank or save
  const seek = await play({ search: '?seek=165' });
  check('?seek=165 -> unranked practice', seek.rank === '—' && seek.savedBest === null && !/S\+/.test(seek.rank) && /PRACTICE/.test(seek.kicker) && !seek.voices.includes('vo_complete'), show(seek) + ` songSeconds=${seek.songSeconds}`);
  const seekPerfect = await play({ search: '?seek=120', taps: beatmap.notes.filter(n => n.t > 121).map(n => ({ t: n.t, lane: n.lane })) });
  check('?seek=120 + perfect taps -> still unranked, unsaved', seekPerfect.rank === '—' && seekPerfect.savedBest === null, show(seekPerfect));

  // 6. a failed run never overwrites an existing best
  const store = { 'sonarpulse.best.normal': '1234' };
  const m2 = await play({ taps: mashTaps(5, 'all4', dur, 3), store });
  check('mash run keeps previous best untouched', store['sonarpulse.best.normal'] === '1234', `store=${JSON.stringify(store)} score ${m2.score}`);

  const errs = [idle, perfect, good, seek].flatMap(r => r.errors);
  check('no runtime warnings/errors', errs.length === 0, JSON.stringify(errs.slice(0, 3)));
  check('prod global removed', !('__SONAR' in makeWorld().win) && !/__SONAR/.test(html), '');
  console.log(out.join('\n'));
  console.log(ok ? '\nSONAR SIM: ALL PASS' : '\nSONAR SIM: FAILURES');
  process.exit(ok ? 0 : 1);
})().catch(e => { console.error(e); process.exit(2); });
