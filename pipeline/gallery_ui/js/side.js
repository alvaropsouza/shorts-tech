// Laterais do player: transcrição do corte (palavra atual acesa, clique pula) e checagem
// (avisos do QA, como abre e como termina, ritmo). Zona segura do Shorts por cima do vídeo.
import {$, esc, api, fmtDur, store} from './util.js';
import {keyOf, warnings} from './state.js';
import {player} from './player.js';

const cache = new Map();  // key -> {words, exact} | Promise
let shown = null, raf = 0, lastIdx = -2;

async function wordsOf(c) {
  const k = keyOf(c) + '@' + c.url;  // url muda a cada render (?v=mtime)
  if (!cache.has(k)) cache.set(k, api(`/api/clipwords?source=${encodeURIComponent(c.source.id)}&clip=${c.id}`).catch(() => null));
  return cache.get(k);
}

export async function renderSide(c) {
  const L = $('#sideL'), R = $('#sideR');
  shown = c; lastIdx = -2;
  if (!c) { L.hidden = R.hidden = true; return; }
  L.hidden = R.hidden = false;
  renderCheck(c, null);
  $('#trWords').innerHTML = '<span class="muted">carregando…</span>';
  $('#trNote').textContent = '';
  const d = await wordsOf(c);
  if (shown !== c) return;
  if (!d || !d.words.length) { $('#trWords').innerHTML = '<span class="muted">Sem transcrição para este corte.</span>'; renderCheck(c, null); return; }
  c._words = d.words;
  $('#trWords').innerHTML = d.words.map((w, i) => `<span data-i="${i}"${w.p < 0.5 ? ' class="doubt" title="O Whisper ficou em dúvida nesta palavra"' : ''}>${esc(w.w)}</span>`).join(' ');
  $('#trNote').textContent = d.exact ? 'clique numa palavra para tocar dali' : 'tempo aproximado';
  $('#trNote').title = d.exact ? '' : 'Este corte foi renderizado antes de a galeria guardar os pontos exatos. Renderizar de novo (aba Detalhes) deixa a palavra acesa no tempo certo.';
  renderCheck(c, d.words);
  sync();
}

function opening(words, upto = 3) { return words.filter(w => w.s < upto).map(w => w.w).join(' '); }
function ending(words, n = 6) { return words.slice(-n).map(w => w.w).join(' '); }
const WEAK = /^(então|e aí|tipo|né|daí|enfim|aí|e|bom)\b/i;

function renderCheck(c, words) {
  const w = warnings(c), st = c.stats || {};
  const items = w.length ? w.map(x => `<li>${esc(x)}</li>`).join('') : '<li class="ok">Sem avisos do QA</li>';
  const open = words && opening(words), end = words && ending(words);
  const still = st.static_max_s;
  $('#sideR').innerHTML = `
    <div class="shd"><b>Checagem</b><small>${fmtDur(c.duration)}</small></div>
    <div class="chk"><ul>${items}</ul></div>
    ${words ? `<div class="chk">
      <div class="lbl"><span>Primeiros 3 s</span><span>é o gancho</span></div><button class="qplay" data-seek="0" title="Ouvir o começo"><q class="${WEAK.test(open) ? 'weak' : ''}">${esc(open || '…')}</q><span aria-hidden="true">▶</span></button>
      <div class="lbl"><span>Termina em</span></div><button class="qplay" data-seek="${Math.max(0, (words[Math.max(0, words.length - 6)] || {s: 0}).s - 0.3).toFixed(2)}" title="Ouvir o final"><q>…${esc(end)}</q><span aria-hidden="true">▶</span></button>
    </div>` : ''}
    <div class="chk"><div class="nums">
      <div><b>${st.jump_cuts ?? '–'}</b><span>cortes secos</span></div>
      <div><b>${st.removed_silence_s != null ? st.removed_silence_s.toFixed(1) + ' s' : '–'}</b><span>silêncio tirado</span></div>
      <div title="Maior trecho sem corte de câmera; acima de 4,5 s ganha aproximação lenta"><b>${still != null ? still.toFixed(1) + ' s' : '–'}</b><span>maior plano sem corte</span></div>
      <div><b>${st.push_ins ?? '–'}</b><span>aproximações lentas</span></div>
    </div></div>`;
}

/* palavra atual acompanha o player */
function sync() {
  const c = shown, words = c && c._words; if (!words) return;
  const t = player.currentTime;
  let i = -1;
  for (let a = 0, b = words.length - 1; a <= b;) { const m = (a + b) >> 1; if (words[m].s <= t) { i = m; a = m + 1; } else b = m - 1; }
  if (i === lastIdx) return;
  const box = $('#trWords'), spans = box.children;
  const lo = Math.min(i, lastIdx), hi = Math.max(i, lastIdx);
  for (let j = Math.max(0, lo); j <= hi && j < spans.length; j++) spans[j].className = (j < i ? 'said' : j === i ? 'now' : '') + (words[j].p < 0.5 ? ' doubt' : '');
  if (lastIdx === -2) for (let j = 0; j < spans.length; j++) spans[j].className = (j < i ? 'said' : j === i ? 'now' : '') + (words[j].p < 0.5 ? ' doubt' : '');
  lastIdx = i;
  const cur = spans[i];
  if (cur) {  // mantém a palavra no terço de cima da caixa
    const top = cur.offsetTop - box.offsetTop;
    if (top < box.scrollTop + 20 || top > box.scrollTop + box.clientHeight * 0.66) box.scrollTop = top - box.clientHeight / 3;
  }
}
function loop() { sync(); raf = player.paused ? 0 : requestAnimationFrame(loop); }
player.addEventListener('play', () => { if (!raf) raf = requestAnimationFrame(loop); });
player.addEventListener('seeked', sync);
player.addEventListener('timeupdate', () => { if (!raf) sync(); });
player.addEventListener('loadedmetadata', () => { lastIdx = -2; sync(); });
$('#trWords').addEventListener('click', e => {
  const s = e.target.closest('span[data-i]'); if (!s || !shown?._words) return;
  player.currentTime = shown._words[+s.dataset.i].s + 0.01;
  if (player.paused) player.play().catch(() => sync());  // ouvir dali é o motivo do clique
});

// gancho / final na checagem: toca dali
$('#sideR').addEventListener('click', e => {
  const b = e.target.closest('[data-seek]'); if (!b) return;
  player.currentTime = +b.dataset.seek; player.play().catch(() => {});
});

/* zona segura */
let safe = store.get('shorts-safe', false);
export function toggleSafe(v = !safe) {
  safe = v; store.set('shorts-safe', safe);
  $('#safe').hidden = !safe;
  $('#vframe').classList.toggle('safeon', safe);
  $('#safeBtn').setAttribute('aria-pressed', String(safe));
}
$('#safeBtn').onclick = () => toggleSafe();
toggleSafe(safe);

