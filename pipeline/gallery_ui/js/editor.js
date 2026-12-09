// Editor de trechos (tela cheia): vídeo original, linha do tempo com os trechos, transcrição clicável,
// lista de trechos na ordem da edição (mover começo/fim palavra a palavra, reordenar, tirar, criar) e legenda.
import {$, $$, esc, nn, fmtTs, fmtDur, api, toast, fail, confirmBox, showMenu, closeMenu, menuOpen, active} from './util.js';
import {VOL} from './player.js';
import {UI} from './state.js';
import {startRender} from './desk.js';

const T = {c: null, words: [], segs: [], sel: 0, fix: {}, n0: 0, lo: 0, hi: 1, pending: null, stopAt: null, preview: null, nowK: -1, tab: 'segs'};
const vid = $('#srcPrev');
const ed = $('#editor');
const COLORS = 6;
const color = k => `var(--s${(k % COLORS) + 1})`;
const mid = w => (w.s + w.e) / 2;
let uid = 0;

export const editorOpen = () => !ed.hidden;

/* ---------- abrir / fechar ---------- */
export async function openEditor(c) {
  if (active(c.render)) return toast('Esse corte está renderizando. Espere terminar para ajustar.');
  let d;
  try { d = await api(`/api/trim?source=${encodeURIComponent(c.source.id)}&clip=${c.id}`); }
  catch (e) { return fail('Não deu para abrir o editor', e); }
  const W = d.words;
  if (!W.length) return toast('Sem transcrição para este corte');
  T.c = c; T.words = W; T.fix = {}; T.pending = null; T.sel = 0; T.preview = null; T.stopAt = null; T.nowK = -1;
  const holds = d.hold || [];
  T.segs = d.segments.map(([a, b]) => {
    let si = W.findIndex(w => mid(w) >= a), ei = W.findLastIndex(w => mid(w) <= b);
    if (si < 0) si = 0; if (ei < si) ei = si;
    const hold = holds.some(([x, y]) => x < b && y > a);  // pausas mantidas (morte no jogo, reação sem fala)
    return {id: ++uid, a0: a, b0: b, si, ei, si0: si, ei0: ei, hold, hold0: hold};
  });
  T.order0 = T.segs.map(g => g.id).join(',');
  T.mus = T.mus0 = d.music || null; T.def = d.music_default ?? -24;
  T.lufs = T.lufs0 = d.music_lufs ?? T.def;
  loadTracks();
  T.lo = Math.min(W[0].s, ...T.segs.map(segA)) - 0.5;
  T.hi = Math.max(W[W.length - 1].e, ...T.segs.map(segB)) + 0.5;
  $('#capAll').checked = false;
  $('#eTitle').textContent = `Ajustar corte ${nn(c.id)}`;
  $('#eSub').textContent = c.title;
  vid.hidden = !d.source_url; $('#eNoVid').hidden = !!d.source_url;
  $('#ePlayAll').disabled = $('#ePlaySel').disabled = !d.source_url;
  if (d.source_url && vid.dataset.src !== d.source_url) { vid.src = d.source_url; vid.dataset.src = d.source_url; }
  vid.volume = VOL.v; vid.muted = VOL.m;
  setTab('segs');
  ed.hidden = false; behind(true);
  renderAll();
  if (d.source_url) { const a = segA(T.segs[0]); if (vid.readyState) vid.currentTime = a; else vid.addEventListener('loadedmetadata', () => { vid.currentTime = a; }, {once: true}); }
  scrollToWord(T.segs[0].si);
  $('#ePlayAll').focus();  // Salvar começa desativado: foco no 1º controle do editor, não na mesa por baixo
}

// editor por cima: mesa e barra do topo ficam inertes (Tab não sai do editor, leitor de tela não lê o que está atrás)
function behind(on) { for (const el of [$('.desk'), $('.bar')]) el.inert = on; }

const musDirty = () => T.mus !== T.mus0 || (T.mus && T.lufs !== T.lufs0);
const dirty = () => Object.keys(T.fix).length > 0 || T.segs.map(g => g.id).join(',') !== T.order0
  || T.segs.some(g => g.si !== g.si0 || g.ei !== g.ei0 || !!g.hold !== !!g.hold0) || musDirty();

export async function closeEditor(ask = true) {
  if (ask && dirty() && !(await confirmBox({title: 'Descartar as mudanças?', body: 'Os trechos, as correções de legenda e a trilha deste corte voltam como estavam.', ok: 'Descartar'}))) return;
  stopPlay(); closeMenu();
  ed.hidden = true; behind(false);
  if (UI.view === 'desk') $('#trimBtn').focus();  // volta para onde estava
}
$('#eCancel').onclick = () => closeEditor();

/* ---------- tempos ---------- */
const segA = g => g.si === g.si0 ? g.a0 : T.words[g.si].s;
const segB = g => g.ei === g.ei0 ? g.b0 : T.words[g.ei].e;
const segOf = k => T.segs.findIndex(g => k >= g.si && k <= g.ei);
const wtxt = ws => ws.map(w => esc(w.w)).join(' ');
function overlaps() {
  const o = T.segs.map(g => [segA(g), segB(g)]).sort((x, y) => x[0] - y[0]);
  return o.some(([, b1], i) => i + 1 < o.length && o[i + 1][0] < b1);
}

/* ---------- desenho ---------- */
function renderAll() { renderSum(); renderTimeline(); renderWords(); renderSegs(); renderCaps(); renderMus(); }

function renderSum() {
  const c = T.c, tot = T.segs.reduce((n, g) => n + segB(g) - segA(g), 0), est = tot * 0.92;
  const warn = est < 45 ? '<span class="bad">curto: o canal prefere 60–90 s</span>' : est > 125 ? '<span class="bad">longo: acima de 2 min cansa</span>' : '';
  $('#eSum').innerHTML = `<b>≈ ${fmtDur(est)}</b><span>antes ${fmtDur(c.duration)}</span>${warn}`;
  const ov = overlaps();
  $('#eFoot').innerHTML = `<span>${ov ? '<span style="color:var(--red);font-weight:700">Dois trechos se sobrepõem: ajuste antes de salvar.</span>' : 'Tempo estimado já sem os silêncios.'}</span>
    ${dirty() ? '<button class="linkbtn" id="eReset">desfazer tudo</button>' : ''}`;
  const d = dirty();
  $('#eSave').disabled = ov || !T.segs.length || !d;  // sem mudança não há o que renderizar
  $('#eSave').title = !d ? 'Nada mudou ainda: mova trechos, corrija a legenda ou troque a trilha' : ov ? 'Dois trechos se sobrepõem' : 'Grava trechos, legenda e trilha e renderiza o corte de novo';
  $('#eSegN').textContent = T.segs.length;
}

function niceStep(span) { for (const s of [5, 10, 15, 30, 60, 120, 300]) if (span / s <= 9) return s; return 600; }
const pct = t => ((t - T.lo) / (T.hi - T.lo) * 100).toFixed(3) + '%';
function renderTimeline() {
  const span = T.hi - T.lo, step = niceStep(span);
  let h = '';
  for (let t = Math.ceil(T.lo / step) * step; t < T.hi; t += step) h += `<span class="tick" style="left:${pct(t)}">${fmtDur(t)}</span>`;
  h += T.segs.map((g, k) => { const a = segA(g), b = segB(g);
    return `<button class="blk${k === T.sel ? ' sel' : ''}${T.drag && T.drag.k === k ? ' drag' : ''}" data-k="${k}" style="--c:${color(k)};left:${pct(a)};width:calc(${pct(b)} - ${pct(a)})" title="Trecho ${k + 1}: ${fmtTs(a)} – ${fmtTs(b)} (arraste as bordas)"><span class="hdl l" data-h="s"></span>${k + 1}<span class="hdl r" data-h="e"></span></button>`; }).join('');
  h += '<span class="ph" id="ePh"></span>';
  if (T.drag) h += `<span class="dtip" style="left:${pct(T.drag.h === 's' ? segA(T.segs[T.drag.k]) : segB(T.segs[T.drag.k]))}">${fmtTs(T.drag.h === 's' ? segA(T.segs[T.drag.k]) : segB(T.segs[T.drag.k]))}</span>`;
  $('#eTl').innerHTML = h;
  movePlayhead();
}
function movePlayhead() {
  const ph = $('#ePh'); if (!ph) return;
  const t = vid.currentTime || 0;
  ph.style.left = pct(Math.max(T.lo, Math.min(T.hi, t)));
  $('#eNow').textContent = fmtTs(t);
  const k = T.words.findIndex(w => t >= w.s && t <= w.e + 0.05);
  if (k !== T.nowK) {
    document.querySelector('#eWords .w.now')?.classList.remove('now');
    if (k >= 0) document.querySelector(`#eWords .w[data-k="${k}"]`)?.classList.add('now');
    T.nowK = k;
  }
}
// arrastar a borda de um trecho: encaixa no começo (ou fim) da palavra mais próxima
const tlTime = x => { const r = $('#eTl').getBoundingClientRect(); return T.lo + (x - r.left) / r.width * (T.hi - T.lo); };
$('#eTl').addEventListener('pointerdown', e => {
  const h = e.target.closest('.hdl'); if (!h) return;
  e.preventDefault();
  const k = +h.closest('.blk').dataset.k;
  T.drag = {k, h: h.dataset.h, moved: false};
  $('#eTl').setPointerCapture(e.pointerId);
  stopPlay(); selectSeg(k); renderTimeline();
});
$('#eTl').addEventListener('pointermove', e => {
  if (!T.drag) return;
  const g = T.segs[T.drag.k], t = tlTime(e.clientX), W = T.words;
  let best = -1, dist = Infinity;
  const lo = T.drag.h === 's' ? 0 : g.si, hi = T.drag.h === 's' ? g.ei : W.length - 1;
  for (let i = lo; i <= hi; i++) { const d = Math.abs((T.drag.h === 's' ? W[i].s : W[i].e) - t); if (d < dist) { dist = d; best = i; } }
  if (best < 0) return;
  const key = T.drag.h === 's' ? 'si' : 'ei';
  if (g[key] !== best) { g[key] = best; T.drag.moved = true; renderTimeline(); renderSum(); }
});
const endDrag = () => {
  if (!T.drag) return;
  const {k, h, moved} = T.drag; T.drag = null;
  T.justDragged = moved;
  changed(k);
  if (moved) { const g = T.segs[k]; h === 's' ? listen(segA(g), Math.min(segB(g), segA(g) + 2.5)) : listen(Math.max(segA(g), segB(g) - 2.5), segB(g)); }
};
$('#eTl').addEventListener('pointerup', endDrag);
$('#eTl').addEventListener('pointercancel', endDrag);
$('#eTl').addEventListener('click', e => {
  if (T.justDragged) { T.justDragged = false; return; }
  if (e.target.closest('.hdl')) return;
  const b = e.target.closest('.blk');
  if (b) { selectSeg(+b.dataset.k); return seek(segA(T.segs[+b.dataset.k])); }
  const r = $('#eTl').getBoundingClientRect();
  seek(T.lo + (e.clientX - r.left) / r.width * (T.hi - T.lo));
});

function renderWords() {
  const W = T.words, out = [];

  for (let k = 0; k < W.length; k++) {
    const w = W[k], sg = segOf(k);
    if (k > 0 && (w.i - W[k - 1].i > 1)) out.push('<span class="gap"></span><span class="muted">· · ·</span><span class="gap"></span>');
    else if (k > 0 && w.s - W[k - 1].e > 1.5) out.push('<span class="gap"></span>');
    if (sg >= 0 && k === T.segs[sg].si) out.push(`<span class="mk" style="--c:${color(sg)}">${sg + 1}</span>`);
    out.push(`<button class="w${sg >= 0 ? ' in' : ''}${T.pending === k ? ' pick' : ''}" data-k="${k}"${sg >= 0 ? ` style="--c:${color(sg)}"` : ''}>${esc(k in T.fix ? T.fix[k] || '∅' : w.w)}</button>`);
    if (sg >= 0 && k === T.segs[sg].ei) out.push(`<span class="mk end" style="--c:${color(sg)}" aria-hidden="true">◂</span>`);

  }
  $('#eWords').innerHTML = out.join(' ');
  T.nowK = -1; movePlayhead();
  $('#eHint').textContent = T.pending != null ? 'agora clique na palavra onde o trecho novo termina (Esc cancela)' : 'clique numa palavra para ouvir, marcar começo ou fim';
}
function scrollToWord(k) {
  const el = document.querySelector(`#eWords .w[data-k="${k}"]`);
  el?.scrollIntoView({block: 'center', behavior: 'smooth'});
}

function renderSegs() {
  const W = T.words, last = W.length - 1;
  $('#eSegs').innerHTML = T.segs.map((g, k) => {
    const a = segA(g), b = segB(g);
    const sb = W.slice(Math.max(0, g.si - 5), g.si), sa = W.slice(g.si, Math.min(g.ei + 1, g.si + 5));
    const eb = W.slice(Math.max(g.si, g.ei - 4), g.ei + 1), ea = W.slice(g.ei + 1, g.ei + 6);
    return `<div class="scard${k === T.sel ? ' sel' : ''}" data-k="${k}" style="--c:${color(k)}">
      <div class="hd"><b>Trecho ${k + 1}</b><span class="tm">${fmtTs(a)} – ${fmtTs(b)} · ${(b - a).toFixed(1)} s</span><span class="sp"></span>
        <button class="ibtn" data-t="up" ${k === 0 ? 'disabled' : ''} title="Tocar antes na edição">↑</button>
        <button class="ibtn" data-t="down" ${k === T.segs.length - 1 ? 'disabled' : ''} title="Tocar depois na edição">↓</button>
        <button class="hbtn${g.hold ? ' on' : ''}" data-t="hold" aria-pressed="${!!g.hold}" title="Manter as pausas: o trecho toca inteiro, sem cortar os silêncios (morte no jogo, drop, reação sem fala)">manter pausas</button>
        <button class="ibtn" data-t="play" title="Ouvir o trecho inteiro">▶</button>
        <button class="ibtn" data-t="del" ${T.segs.length < 2 ? 'disabled' : ''} title="Tirar este trecho">✕</button></div>
      <div class="edge${g.si !== g.si0 ? ' moved' : ''}"><span class="lb">Começo</span>
        <span class="nudge"><button data-t="s-" ${g.si <= 0 ? 'disabled' : ''} title="Começar uma palavra antes">◀</button><button data-t="s+" ${g.si >= g.ei ? 'disabled' : ''} title="Começar uma palavra depois">▶</button></span>
        <span class="ctx"><span class="out">${sb.length ? '…' + wtxt(sb) : ''}</span><span class="cut">|</span><span class="in">${wtxt(sa)}…</span></span>
        <button class="ibtn" data-t="ls" title="Ouvir o começo">▶</button></div>
      <div class="edge${g.ei !== g.ei0 ? ' moved' : ''}"><span class="lb">Fim</span>
        <span class="nudge"><button data-t="e-" ${g.ei <= g.si ? 'disabled' : ''} title="Terminar uma palavra antes">◀</button><button data-t="e+" ${g.ei >= last ? 'disabled' : ''} title="Terminar uma palavra depois">▶</button></span>
        <span class="ctx"><span class="in">…${wtxt(eb)}</span><span class="cut">|</span><span class="out">${wtxt(ea)}${ea.length ? '…' : ''}</span></span>
        <button class="ibtn" data-t="le" title="Ouvir o fim até o corte">▶</button></div>
    </div>`;
  }).join('') + `<button class="addseg${T.pending != null ? ' on' : ''}" id="eAdd" title="Clique numa palavra da transcrição e escolha “Novo trecho daqui”">${T.pending != null ? 'Clique na palavra onde o trecho termina… (Esc cancela)' : '+ Novo trecho'}</button>`;
}

function renderCaps() {
  const cap = k => k in T.fix ? T.fix[k] : T.words[k].w;
  let doubt = 0;
  $('#capWords').innerHTML = T.segs.map(g => {
    const out = [];
    for (let k = g.si; k <= g.ei; k++) {
      const w = T.words[k], d = (w.p ?? 1) < 0.5 && !(k in T.fix) && !w.fixed;
      doubt += d;
      out.push(`<button class="cw${d ? ' doubt' : ''}${k in T.fix || w.fixed ? ' fixed' : ''}" data-k="${k}" title="${d ? 'Transcrição incerta: confira ouvindo' : 'Corrigir esta palavra'}">${esc(cap(k)) || '<s>(sem legenda)</s>'}</button>`);
    }
    return out.join('');
  }).join('<span class="capsep" aria-hidden="true">✂</span>');
  const nf = Object.keys(T.fix).length;
  $('#capNext').hidden = !doubt;
  $('#eCapN').textContent = [doubt ? `${doubt} em dúvida` : '', nf ? `${nf} ${nf > 1 ? 'corrigidas' : 'corrigida'}` : ''].filter(Boolean).join(' · ');
}

function setTab(t) {
  T.tab = t;
  $$('.eright .ptabs button').forEach(b => b.setAttribute('aria-selected', String(b.dataset.et === t)));
  $('#eSegs').hidden = t !== 'segs'; $('#eCaps').hidden = t !== 'caps'; $('#eMus').hidden = t !== 'mus';
}
$$('.eright .ptabs button').forEach(b => b.onclick = () => setTab(b.dataset.et));

function selectSeg(k) {
  T.sel = Math.max(0, Math.min(T.segs.length - 1, k));
  $$('#eSegs .scard').forEach(el => el.classList.toggle('sel', +el.dataset.k === T.sel));
  $$('#eTl .blk').forEach(el => el.classList.toggle('sel', +el.dataset.k === T.sel));
  $(`#eSegs .scard[data-k="${T.sel}"]`)?.scrollIntoView({block: 'nearest', behavior: 'smooth'});
}

/* ---------- tocar ---------- */
function seek(t) { if (vid.hidden) return; stopPlay(); vid.currentTime = Math.max(0, t); movePlayhead(); }
function listen(t0, t1) {
  if (vid.hidden) return toast('O vídeo original não está mais em work/ (só dá para ajustar pelo texto)');
  T.preview = null; setPreviewBtn();
  T.stopAt = t1; vid.currentTime = Math.max(0, t0); vid.play().catch(() => {});
}
function stopPlay() { vid.pause(); T.stopAt = null; T.preview = null; setPreviewBtn(); musStop(); }
function setPreviewBtn() { $('#ePlayAll').textContent = T.preview ? '■ Parar a prévia' : '▶ Prévia da edição'; }
export function togglePreview() {
  if (vid.hidden) return;
  if (T.preview) return stopPlay();
  T.preview = {k: 0}; T.stopAt = null; setPreviewBtn();
  selectSeg(0); vid.currentTime = segA(T.segs[0]); vid.play().catch(() => {});
  musPlay(T.mus, true);
}
function tick() {
  const t = vid.currentTime;
  if (T.preview) {
    const g = T.segs[T.preview.k];
    if (!g) stopPlay();
    else if (t >= segB(g) - 0.03) {
      const nk = T.preview.k + 1;
      if (nk >= T.segs.length) stopPlay();
      else { T.preview.k = nk; selectSeg(nk); vid.currentTime = segA(T.segs[nk]); }
    }
  } else if (T.stopAt != null && t >= T.stopAt) { vid.pause(); T.stopAt = null; }
  movePlayhead();
  if (!vid.paused) requestAnimationFrame(tick);
}
vid.addEventListener('play', () => requestAnimationFrame(tick));
vid.addEventListener('seeked', movePlayhead);
vid.addEventListener('pause', () => { if (T.preview && !vid.seeking) { T.preview = null; setPreviewBtn(); musStop(); } });
vid.addEventListener('volumechange', musGain);
$('#ePlayAll').onclick = togglePreview;
$('#ePlaySel').onclick = () => { const g = T.segs[T.sel]; if (g) listen(segA(g), segB(g)); };

/* ---------- mexer nos trechos ---------- */
function changed(k = T.sel) { T.sel = Math.max(0, Math.min(T.segs.length - 1, k)); renderAll(); }

$('#eSegs').addEventListener('click', e => {
  if (e.target.closest('#eAdd')) { if (T.pending != null) { T.pending = null; renderWords(); renderSegs(); } else toast('Clique numa palavra da transcrição e escolha “Novo trecho daqui”'); return; }
  const card = e.target.closest('.scard'); if (!card) return;
  const k = +card.dataset.k, g = T.segs[k], b = e.target.closest('[data-t]'), last = T.words.length - 1;
  if (!b) { if (k !== T.sel) selectSeg(k); return; }
  const t = b.dataset.t;
  if (t === 's-') g.si = Math.max(0, g.si - 1);
  else if (t === 's+') g.si = Math.min(g.ei, g.si + 1);
  else if (t === 'e-') g.ei = Math.max(g.si, g.ei - 1);
  else if (t === 'e+') g.ei = Math.min(last, g.ei + 1);
  else if (t === 'up' || t === 'down') { const j = k + (t === 'up' ? -1 : 1); [T.segs[k], T.segs[j]] = [T.segs[j], T.segs[k]]; return changed(j); }
  else if (t === 'del') { T.segs.splice(k, 1); return changed(Math.min(k, T.segs.length - 1)); }
  else if (t === 'hold') { g.hold = !g.hold; return changed(k); }
  else if (t === 'play') { selectSeg(k); return listen(segA(g), segB(g)); }
  else if (t === 'ls') { selectSeg(k); const a = segA(g); return listen(a, Math.min(segB(g), a + 3.5)); }
  else if (t === 'le') { selectSeg(k); const z = segB(g); return listen(Math.max(segA(g), z - 3.5), z); }
  changed(k);
  if (t[0] === 's') listen(segA(g), Math.min(segB(g), segA(g) + 2.5)); else listen(Math.max(segA(g), segB(g) - 2.5), segB(g));
});

// palavra da transcrição: menu com ouvir / começar aqui / terminar aqui / novo trecho
$('#eWords').addEventListener('click', e => {
  const b = e.target.closest('.w'); if (!b) return;
  const k = +b.dataset.k, w = T.words[k];
  if (T.pending != null) {  // criando trecho: este clique marca o fim
    const a = Math.min(T.pending, k), z = Math.max(T.pending, k);
    T.pending = null;
    if (T.words[z].e - T.words[a].s < 0.3) { renderWords(); renderSegs(); return toast('Trecho curto demais'); }
    T.segs.push({id: ++uid, si: a, ei: z, si0: -1, ei0: -1, a0: 0, b0: 0});
    changed(T.segs.length - 1);
    toast(`Trecho ${T.segs.length} criado no fim da edição: use ↑ para mudar a ordem`);
    return;
  }
  const g = T.segs[T.sel], n = T.sel + 1, inSeg = segOf(k);
  showMenu(b, `
    <button data-mi="hear">▶ Ouvir daqui<small>${fmtTs(w.s)}</small></button>
    ${g ? `<button data-mi="start"${k > g.ei ? ' disabled' : ''}>Começar o trecho ${n} aqui</button>
    <button data-mi="end"${k < g.si ? ' disabled' : ''}>Terminar o trecho ${n} aqui</button>` : ''}
    ${inSeg >= 0 && inSeg !== T.sel ? `<button data-mi="sel">Selecionar o trecho ${inSeg + 1}</button>` : ''}
    <hr><button data-mi="new"${inSeg >= 0 ? ' disabled' : ''}>Novo trecho daqui<small>${inSeg >= 0 ? 'já está num trecho' : 'depois clique no fim'}</small></button>`, a => {
    if (a === 'hear') listen(w.s, w.s + 6);
    else if (a === 'start') { g.si = k; changed(); listen(segA(g), Math.min(segB(g), segA(g) + 2.5)); }
    else if (a === 'end') { g.ei = k; changed(); listen(Math.max(segA(g), segB(g) - 2.5), segB(g)); }
    else if (a === 'sel') selectSeg(inSeg);
    else if (a === 'new') { T.pending = k; renderWords(); renderSegs(); }
  });
});

$('#eFoot').addEventListener('click', e => {
  if (!e.target.closest('#eReset')) return;
  const byId = new Map(T.segs.map(g => [g.id, g]));
  T.segs = T.order0.split(',').map(id => byId.get(+id)).filter(Boolean);
  if (T.segs.length !== T.order0.split(',').length) return closeEditor(false).then(() => openEditor(T.c));
  for (const g of T.segs) { g.si = g.si0; g.ei = g.ei0; }
  T.fix = {}; T.mus = T.mus0; T.lufs = T.lufs0; musStop(); changed(0); toast('Voltou como estava');
});

/* ---------- legenda ---------- */
$('#capWords').addEventListener('click', e => {
  const b = e.target.closest('.cw'); if (!b) return;
  const k = +b.dataset.k, w = T.words[k];
  const inp = document.createElement('input');
  inp.className = 'cwi'; inp.value = k in T.fix ? T.fix[k] : w.w; inp.size = Math.max(4, inp.value.length + 2);
  inp.setAttribute('aria-label', 'Texto da legenda');
  b.replaceWith(inp); inp.focus(); inp.select();
  listen(Math.max(0, w.s - 0.7), w.e + 0.4);
  let done = false;
  const commit = ok => {
    if (done) return; done = true;
    if (ok) { const v = inp.value.trim().replace(/\s+/g, ' '); if (v === w.w) delete T.fix[k]; else T.fix[k] = v; }
    renderCaps(); renderWords(); renderSum();
  };
  inp.addEventListener('keydown', ev => {
    if (ev.key === 'Enter') { ev.preventDefault(); commit(true); }
    else if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); commit(false); }
  });
  inp.addEventListener('blur', () => commit(true));
});

// próxima palavra incerta depois da última conferida (em ciclo)
$('#capNext').onclick = () => {
  const ds = [...$('#capWords').querySelectorAll('.cw.doubt')]; if (!ds.length) return;
  const b = ds.find(x => +x.dataset.k > (T.lastDoubt ?? -1)) || ds[0];
  T.lastDoubt = +b.dataset.k; b.scrollIntoView({block: 'nearest'}); b.click();
};

/* ---------- salvar ---------- */
$('#eSave').onclick = () => {
  const c = T.c;
  if (!dirty()) { closeEditor(false); return toast('Nada mudou'); }
  if (overlaps()) return toast('Dois trechos se sobrepõem: ajuste antes de salvar', {error: true});
  const segs = T.segs.map(g => [segA(g), segB(g)]);
  const fixes = Object.entries(T.fix).map(([k, w]) => ({i: T.words[k].i, w}));
  const fixAll = $('#capAll').checked;
  const body = {source: c.source.id, clip: c.id, segments: segs, fixes, fix_all: fixAll};
  const musChanged = T.mus !== T.mus0, tr = trackOf(T.mus);
  if (musChanged) body.music = T.mus || '';
  if (T.lufs !== T.lufs0) body.music_lufs = T.lufs;
  // pausas: só regrava se algum trecho mudou (senão preserva faixas finas escritas pelo Claude)
  if (T.segs.some(g => !!g.hold !== !!g.hold0) || T.segs.some(g => g.hold && (g.si !== g.si0 || g.ei !== g.ei0)))
    body.hold = T.segs.filter(g => g.hold).map(g => [segA(g), segB(g)]);
  closeEditor(false);
  startRender(c, () => api('/api/trim', body), () => {
    c.segments = segs; c.status = 'revisar';
    if (musChanged) { c.music = T.mus; c.music_credit = !!tr?.credit; c.description = withCredit(c.description, tr?.credit); }
  });
};

/* ---------- trilha: escolher, ouvir, volume, enviar ---------- */
const mus = new Audio(); mus.loop = true; mus.preload = 'none';
let TRACKS = null;
for (const ev of ['play', 'pause']) mus.addEventListener(ev, () => { if (TRACKS && !ed.hidden) renderMus(); });
const trackOf = m => (TRACKS || []).find(t => t.music === m);
const withCredit = (desc, credit) => {  // = gallery._set_music_credit
  const t = String(desc || '').split('\n').filter(l => !/^\s*m[úu]sica:/i.test(l)).join('\n').trimEnd();
  return credit ? (t + '\n\n' + credit).trim() : t;
};
async function loadTracks(force) {
  if (TRACKS && !force) return renderMus();
  try { TRACKS = (await api('/api/music')).tracks; } catch (e) { TRACKS = []; fail('Não deu para listar as músicas', e); }
  renderMus();
}
// prévia aproximada: a trilha sai ~16 dB abaixo da voz no padrão (-24 LUFS); cada dB do controle = 1 dB aqui
function musGain() {
  const v = vid.muted ? 0 : vid.volume;  // segue o volume do vídeo
  mus.volume = Math.max(0, Math.min(1, mus.dataset.solo ? v * 0.6 : v * Math.pow(10, (T.lufs + 7.5) / 20)));
}
function musPlay(m, withVideo) {
  const t = trackOf(m);
  if (!t) return musStop();
  if (mus.dataset.m !== m) { mus.src = t.url; mus.dataset.m = m; }
  if (withVideo) delete mus.dataset.solo; else mus.dataset.solo = '1';
  mus.currentTime = 0; musGain(); mus.play().catch(() => {});
  renderMus();
}
function musStop() { mus.pause(); delete mus.dataset.solo; if (TRACKS) renderMus(); }
const volLabel = () => {
  const d = Math.round(T.lufs - T.def);
  return d === 0 ? 'padrão' : `${d > 0 ? '+' : ''}${d} dB · ${d <= -8 ? 'bem baixa' : d < 0 ? 'mais baixa' : d >= 5 ? 'bem alta' : 'mais alta'}`;
};
function renderMus() {
  $('#eMusN').textContent = T.mus ? '♪' : '';
  $('#musVol').value = T.lufs; $('#musVolT').textContent = volLabel();
  $('#musVol').disabled = !T.mus;
  if (!TRACKS) { $('#musList').innerHTML = '<p class="meta-sub">Carregando…</p>'; return; }
  const playing = !mus.paused && mus.dataset.m;
  const row = t => `<div class="mrow${T.mus === t.music ? ' on' : ''}">
      <button class="ibtn" data-ml="${esc(t.music)}" title="${playing === t.music ? 'Parar' : 'Ouvir a música'}" aria-label="Ouvir ${esc(t.title)}">${playing === t.music ? '■' : '▶'}</button>
      <button class="pick" data-mp="${esc(t.music)}" aria-pressed="${T.mus === t.music}"><b>${esc(t.title)}${t.mine ? '<span class="tag">sua</span>' : ''}</b>
      <small>${esc([t.mood, t.use].filter(Boolean).join(' · ') || (t.credit ? '' : 'sem crédito na descrição'))}</small></button></div>`;
  const mine = TRACKS.filter(t => t.mine), cat = TRACKS.filter(t => !t.mine);
  $('#musList').innerHTML = `<div class="mrow${!T.mus ? ' on' : ''}"><span></span><button class="pick" data-mp="" aria-pressed="${!T.mus}"><b>Sem música</b><small>só a voz</small></button></div>`
    + (mine.length ? '<div class="mgrp">Suas músicas</div>' + mine.map(row).join('') : '')
    + '<div class="mgrp">Catálogo</div>' + cat.map(row).join('');
}
$('#musList').addEventListener('click', e => {
  const l = e.target.closest('[data-ml]'), p = e.target.closest('[data-mp]');
  if (l) { const m = l.dataset.ml; if (!mus.paused && mus.dataset.m === m) musStop(); else { if (T.preview) stopPlay(); musPlay(m, false); } return; }
  if (p) {
    T.mus = p.dataset.mp || null;
    if (T.preview && T.mus) musPlay(T.mus, true); else if (T.preview || mus.dataset.solo) musStop();
    renderMus(); renderSum();
  }
});
$('#musVol').addEventListener('input', e => { T.lufs = +e.target.value; musGain(); $('#musVolT').textContent = volLabel(); renderSum(); });
$('#musFile').addEventListener('change', async e => {
  const f = e.target.files[0]; e.target.value = '';
  if (!f) return;
  if (f.size > 40 * 1024 * 1024) return toast('Arquivo grande demais (máx. 40 MB)', {error: true});
  const data = await new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = no; r.readAsDataURL(f); });
  toast('Enviando música…');
  try {
    const r = await api('/api/music/upload', {name: f.name, data});
    TRACKS = r.tracks; T.mus = r.music; renderMus(); renderSum();
    toast(`Música “${trackOf(r.music)?.title || r.music}” enviada e escolhida`);
  } catch (err) { fail('Não deu para enviar a música', err); }
});

/* ---------- teclado (chamado por keys.js quando o editor está aberto) ---------- */
export function editorKey(e) {
  const tag = e.target.tagName;
  if (tag === 'INPUT' || tag === 'TEXTAREA') return;
  if (menuOpen()) return;
  if (e.key === 'Escape') {
    e.preventDefault();
    if (T.pending != null) { T.pending = null; renderWords(); renderSegs(); return; }
    closeEditor(); return;
  }
  if (e.key === ' ' && tag !== 'VIDEO') { e.preventDefault(); togglePreview(); }
}
