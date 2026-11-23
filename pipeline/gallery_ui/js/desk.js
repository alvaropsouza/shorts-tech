// Mesa de corte: lista de cortes do vídeo, player, barra de revisão, apagar, menu "⋯ Vídeo".
import {$, $$, esc, errBox, nn, fmtDur, fmtBytes, plural, api, toast, fail, confirmBox, askNotify, reduced, active, showMenu, ytUrl} from './util.js';
import {S, D, UI, P, STATE_LABEL, keyOf, find, srcOf, warnings, matches, visible, setData, oldAudio, productMix} from './state.js';
import {player, applyVol, stopPlayer} from './player.js';
import {renderPanel, watchThumbs} from './sheet.js';
import {openEditor} from './editor.js';
import {renderSide} from './side.js';
import {kickPoll, openReport} from './tasks.js';
import {goHome} from './nav.js';
import {renderHome} from './home.js';
import {loadDisc} from './discover.js';

/* ---------- carga ---------- */
export async function load(selectKey) {
  let data;
  try { data = await api('/api/shorts'); }
  catch (e) { errBox($('#blank'), 'Não deu para ler os cortes', e, () => load(selectKey)); return; }
  const prevKey = S.cur && keyOf(S.cur);
  setData(data);
  S.cur = null;
  if (S.src && !srcOf(S.src)?.clips.length && UI.view === 'desk') { S.src = null; goHome(); }
  renderClips(); counts(); trashCount();
  select((selectKey && find(selectKey)) || (prevKey && find(prevKey)) || visible()[0] || null, {scroll: false});
  watchThumbs();
  if (UI.view === 'home') renderHome();
}

export async function trashCount() {
  try {
    const t = await api('/api/trash'), n = t.items.length; $('#nTrash').textContent = n || '';
    $('#trashBtn').setAttribute('aria-label', n ? `Lixeira, ${n} ${n === 1 ? 'item' : 'itens'} (${fmtBytes(t.bytes)})` : 'Lixeira, vazia');
    const changed = S.trashBytes !== t.bytes; S.trashBytes = t.bytes || 0;
    if (changed && UI.view === 'home') renderHome();  // tile "em disco" conta a lixeira
  } catch {}
}

/* ---------- lista de cortes ---------- */
const rowOf = c => c && document.querySelector(`.crow[data-key="${CSS.escape(keyOf(c))}"]`);

// nome para leitor de tela: número, título, estado, duração e avisos (o texto visível começa pela duração)
const rowLabel = c => `Corte ${nn(c.id)}: ${c.title} · ${STATE_LABEL[c.status].toLowerCase()} · ${fmtDur(c.duration)}${c.kind === 'produto' ? ' · produto' : ''}${warnings(c).length ? ` · ${warnings(c).length} ${warnings(c).length > 1 ? 'avisos' : 'aviso'}` : ''}`;

function rowHtml(c) {
  const w = warnings(c), r = c.render, th = (c.thumbs || [])[0];
  const pic = th ? `<img src="${th.url}" alt="" loading="lazy">` : `<video muted preload="metadata" src="${c.url}#t=1"></video>`;
  const rr = active(r) ? `<span class="rr">${r.status === 'queued' ? 'na fila' : `renderizando ${r.progress && r.progress.pct != null ? r.progress.pct + '%' : '…'}`}</span>`
    : r && r.status === 'error' ? '<span class="wn">render falhou</span>' : '';
  // estado = faixa de cor na miniatura; o texto só aparece quando sai do padrão (a revisar)
  return `<span class="th">${pic}<span class="du">${fmtDur(c.duration)}</span></span><span class="bd">
      <span class="top"><span class="num">${nn(c.id)}</span>${c.kind === 'produto' ? '<span class="kd">produto</span>' : ''}</span>
      <span class="t">${esc(c.title)}</span>
      <span class="ft">${w.length ? `<span class="wn" title="${esc(w.join('\n'))}">! ${w.length > 1 ? w.length + ' avisos' : 'aviso'}</span>` : ''}${rr}</span></span>`;
}

export function renderClips() {
  const box = $('#clipList');
  const s = srcOf(S.src);
  if (!s) { box.innerHTML = '<p class="none">Nenhum vídeo aberto.</p>'; return; }
  const v = visible();
  // busca só aparece com muitos cortes (ou já em uso); "/" abre mesmo escondida
  $('#q').hidden = s.clips.length <= 8 && !$('#q').value && document.activeElement !== $('#q');
  box.innerHTML = (v.length === s.clips.length ? '' : `<div class="hd"><span>${v.length} de ${s.clips.length}</span></div>`)
    + v.map(c => `<button class="crow st-${c.status}" data-key="${esc(keyOf(c))}" aria-current="${S.cur === c}" aria-label="${esc(rowLabel(c))}">${rowHtml(c)}</button>`).join('')
    + (v.length ? '' : '<p class="none">Nenhum corte com esse filtro. Clique em “Todos” ou limpe a busca.</p>');
}
export function paintRow(c) {
  const r = rowOf(c); if (!r) return;
  r.className = `crow st-${c.status}` + (r.classList.contains('okflash') ? ' okflash' : ''); r.setAttribute('aria-current', String(S.cur === c));
  r.setAttribute('aria-label', rowLabel(c));
  const th = r.querySelector('.th');  // mantém a miniatura (não recarrega o vídeo)
  const tmp = document.createElement('div'); tmp.innerHTML = rowHtml(c);
  r.querySelector('.bd').replaceWith(tmp.querySelector('.bd'));
  if (!th.querySelector('img') && (c.thumbs || [])[0]) th.replaceWith(tmp.querySelector('.th'));
  else th.querySelector('.du').textContent = fmtDur(c.duration);
}
$('#clips').addEventListener('click', e => {
  const r = e.target.closest('.crow'); if (!r) return;
  const c = find(r.dataset.key); if (c) select(c, {scroll: false});
});

export function counts() {
  const mine = S.list.filter(c => !S.src || c.source.id === S.src);
  const by = st => mine.filter(c => c.status === st).length;
  $('#nAll').textContent = mine.length;
  $('#nRev').textContent = by('revisar'); $('#nApr').textContent = by('aprovado'); $('#nPub').textContent = by('publicado');
  const nw = mine.filter(c => warnings(c).length).length;
  $('#nWarn').textContent = nw; $('#warnCount').hidden = !nw;
  if (!nw && S.filter === 'aviso') S.filter = '';  // avisos resolvidos: não deixa o filtro preso em zero
  $$('.filters button').forEach(b => { b.setAttribute('aria-pressed', String((S.filter || '') === b.dataset.f)); b.classList.toggle('zero', b.querySelector('b').textContent === '0'); });
  // mistura do canal todo (todos os vídeos): só aparece quando já há cortes suficientes para dizer algo
  const mx = productMix(S.list), mix = $('#mix');
  mix.hidden = !mx || !mx.judged;
  if (mx && mx.judged) {
    mix.innerHTML = `<b>${mx.pct}%</b> produto <small>meta ~${mx.goal}%</small>`;
    mix.classList.toggle('off', mx.off);
    mix.title = `${mx.np} de ${mx.n} cortes aprovados/publicados (todos os vídeos) são de produto. Meta dos nichos: ~${mx.goal}% produto.`;
  }
}
$$('.filters button').forEach(b => b.onclick = () => setFilter(b.dataset.f));
export function setFilter(f) {
  S.filter = f; counts(); renderClips();
  if (!S.cur || !matches(S.cur)) select(visible()[0] || null);
}
$('#q').addEventListener('blur', e => { if (!e.target.value) renderClips(); });
$('#q').addEventListener('input', e => {
  S.q = e.target.value.trim().toLowerCase(); renderClips();
  if (!S.cur || !matches(S.cur)) select(visible()[0] || null, {scroll: false});
});

/* ---------- seleção ---------- */
export function select(c, {scroll = true} = {}) {
  const old = S.cur; S.cur = c;
  if (old && old !== c) paintRow(old);
  if (c) {
    paintRow(c);
    const r = rowOf(c);
    if (r && scroll) r.scrollIntoView({block: 'nearest', inline: 'center', behavior: reduced.matches ? 'auto' : 'smooth'});
  }
  renderStage(); renderPanel();
}
export function move(d) {
  const v = visible(); if (!v.length) return;
  let i = v.indexOf(S.cur);
  i = i < 0 ? 0 : Math.max(0, Math.min(v.length - 1, i + d));
  if (v[i] !== S.cur) select(v[i]);
}
$('#prev').onclick = () => move(-1);
$('#next').onclick = () => move(1);

/* ---------- palco ---------- */
function reviewHtml(c) {
  if (c.status === 'revisar') return `<button class="btn go lg" data-do="approve" title="Aprovar e ir para o próximo a revisar (A)">Aprovar e próximo<kbd>A</kbd></button>`;
  if (c.status === 'aprovado') return `<span class="is">Aprovado</span>
    <button class="btn lg" data-do="publish" title="Já subi no YouTube (P)">Marcar publicado<kbd>P</kbd></button>
    <button class="linkbtn" data-do="back">voltar para a revisar</button>`;
  return `<span class="is pub">Publicado</span><button class="linkbtn" data-do="unpublish">desmarcar</button>`;
}
export function renderStage() {
  const c = S.cur, blank = $('#blank');
  $('#review').hidden = !c;
  renderSide(c);
  if (!c) {
    stopPlayer(); player.hidden = true; blank.hidden = false;
    blank.textContent = S.list.length ? 'Nenhum corte com esse filtro.' : 'Nenhum corte ainda. Na lista de vídeos, cole um link e clique em Preparar e cortar.';
    return;
  }
  const r = c.render, busy = active(r);
  if (busy) {  // renderizando de novo: o arquivo vai ser trocado, não dá para tocar
    if (player.dataset.key) stopPlayer();
    player.hidden = true; blank.hidden = false;
    const pr = r.progress || {};
    blank.innerHTML = `<div class="rendering">${r.status === 'queued' ? 'Na fila para renderizar (espera a GPU)…'
      : `Renderizando de novo: ${esc(pr.label || 'começando')}${pr.pct != null ? ` ${pr.pct}%` : '…'}`}<div class="prog"><i style="width:${pr.overall || 2}%"></i></div></div>`;
  } else {
    blank.hidden = true; player.hidden = false;
    if (player.dataset.key !== c.url) {
      const wasPlaying = !!player.dataset.key && !player.paused && !player.ended;  // revisando em sequência: segue tocando
      player.src = c.url; player.dataset.key = c.url; applyVol(false);
      if (wasPlaying) player.play().catch(() => {});
    }
  }
  $('#rmain').innerHTML = reviewHtml(c);
  const v = visible(), i = v.indexOf(c);
  $('#pos').textContent = i < 0 ? '' : `${i + 1} de ${v.length}`;
  $('#prev').disabled = i <= 0; $('#next').disabled = i < 0 || i >= v.length - 1;
  $('#trimBtn').disabled = busy || !(c.segments && c.segments.length);
}
$('#trimBtn').onclick = () => S.cur && openEditor(S.cur);
$('#rmain').addEventListener('click', e => {
  const b = e.target.closest('[data-do]'), c = S.cur; if (!b || !c) return;
  ({approve: () => toggleApprove(c, true), publish: () => publishNext(c),
    back: () => setStatus(c, 'revisar'), unpublish: () => setStatus(c, 'aprovado')})[b.dataset.do]();
});

/* ---------- estado ---------- */
export async function setStatus(c, st, msg = null) {
  if (c.status === st) return;
  const before = c.status; c.status = st;
  const redraw = () => { paintRow(c); counts(); renderStage(); renderPanel(); };
  redraw();
  try {
    await api('/api/status', {source: c.source.id, clip: c.id, status: st});
    // aprovar/publicar tem desfazer: volta o estado e reabre o corte (o A já pulou para o próximo)
    const undo = st !== 'revisar' && before !== 'publicado' ? () => { setStatus(c, before, before === 'revisar' ? 'Voltou para a revisar' : 'Voltou para aprovado'); if (S.cur !== c && matches(c)) select(c); } : null;
    toast(msg || {revisar: 'Voltou para a revisar', aprovado: before === 'publicado' ? 'Voltou para aprovado' : 'Corte aprovado', publicado: 'Marcado como publicado'}[st], {undo});
    if (S.filter && S.cur === c && !matches(c)) { renderClips(); select(visible()[0] || null); }
  } catch (e) { c.status = before; redraw(); fail('Não deu para salvar o estado', e); }
}
export function toggleApprove(c, advance = false) {
  if (c.status !== 'revisar') return setStatus(c, 'revisar');
  const v = visible(), i = v.indexOf(c);
  const next = advance && ([...v.slice(i + 1), ...v.slice(0, Math.max(i, 0))].find(x => x.status === 'revisar') || null);
  const last = !S.list.some(x => x !== c && x.source === c.source && x.status === 'revisar');
  setStatus(c, 'aprovado', last ? 'Corte aprovado. Todos os cortes deste vídeo foram revisados: Esc volta para os vídeos' : null);
  const row = rowOf(c);
  if (row && !reduced.matches) { row.classList.remove('okflash'); void row.offsetWidth; row.classList.add('okflash'); row.addEventListener('animationend', () => row.classList.remove('okflash'), {once: true}); }
  if (next) select(next);
}
// publicar segue para o próximo pronto (como aprovar segue para o próximo a revisar); Desfazer volta
export function publishNext(c) {
  const v = visible(), i = v.indexOf(c);
  const next = [...v.slice(i + 1), ...v.slice(0, Math.max(i, 0))].find(x => x !== c && x.status === 'aprovado') || null;
  setStatus(c, 'publicado', next ? null : 'Marcado como publicado. Nenhum outro corte pronto neste vídeo');
  if (next) select(next);
}
export const togglePublish = c => c.status === 'publicado' ? setStatus(c, 'aprovado') : publishNext(c);

/* ---------- renderizar / apagar ---------- */
export function releaseVideos(pred) {  // Windows não sobrescreve nem move arquivo aberto: solta player e miniaturas
  if (S.cur && pred(S.cur)) stopPlayer();
  for (const c of S.list) if (pred(c)) { const v = rowOf(c)?.querySelector('video'); if (v) { v.removeAttribute('src'); v.load(); } }
}
export async function startRender(c, call, after) {
  askNotify();
  releaseVideos(x => x === c);
  try {
    const r = await call();
    c.render = r.job; if (after) after();
    paintRow(c); counts(); renderStage(); renderPanel();
    toast('Renderizando o corte de novo. Aviso quando acabar.');
    kickPoll();
  } catch (e) { renderStage(); fail('Não deu para renderizar', e); }
}
export const rerenderOne = c => startRender(c, () => api('/api/rerender', {source: c.source.id, clip: c.id}));

export async function deleteClip(c) {
  const ok = await confirmBox({title: `Apagar corte ${nn(c.id)}?`, body: `“${c.title}” vai para a lixeira. Dá para restaurar depois.`, ok: 'Apagar corte'});
  if (!ok) return;
  const v = visible(), i = v.indexOf(c), next = v[i + 1] || v[i - 1] || null;
  const row = rowOf(c);
  releaseVideos(x => x === c);
  row?.classList.add('striking');
  let r;
  try { r = await api('/api/delete', {source: c.source.id, clip: c.id}); }
  catch (e) { row?.classList.remove('striking'); renderStage(); return fail('Não deu para apagar o corte', e); }
  const s = c.source, k = keyOf(c);
  s.clips.splice(s.clips.indexOf(c), 1); S.list.splice(S.list.indexOf(c), 1);
  S.cur = null; renderClips(); counts(); select(next, {scroll: false}); trashCount();
  if (!s.clips.length) goHome();
  toast('Corte apagado', {undo: () => restoreItem(r.item, k, 'Corte restaurado')});
}
$('#delBtn').onclick = () => S.cur && deleteClip(S.cur);

export async function restoreItem(item, selectKey, msg) {
  try { await api('/api/restore', {item}); await load(selectKey); toast(msg); }
  catch (e) { fail('Não deu para restaurar', e); }
}

// Excluir um vídeo leva tudo junto (cortes, capas, download, transcrição/legendas) para a lixeira.
export async function deleteVideo(v) {
  const n = v.clips ? v.clips.length : 0, size = (v.output_bytes || 0) + (v.work_bytes || 0);
  if (v.prepared === false && !n && !size && !(v.job && ['running', 'queued', 'waiting'].includes(v.job.status))) {
    try { await api('/api/delete-video', {source: v.id}); } catch (e) { return fail('Não deu para remover', e); }
    if (D.data) loadDisc();
    return toast('Removido da lista (não havia nada baixado)');
  }
  const parts = [n ? `${plural(n, 'corte', 'cortes')} e capas` : null, 'o vídeo baixado', 'a transcrição e as legendas'].filter(Boolean);
  const ok = await confirmBox({title: 'Excluir vídeo?',
    body: `“${v.title}”: ${parts.join(', ')} vão para a lixeira${size ? ` (${fmtBytes(size)})` : ''}. Dá para restaurar; o espaço só é liberado ao esvaziar a lixeira.`,
    ok: 'Excluir vídeo'});
  if (!ok) return;
  releaseVideos(c => c.source.id === v.id);
  let r;
  try { r = await api('/api/delete-video', {source: v.id}); }
  catch (e) { await load(); return fail('Não deu para excluir o vídeo', e); }
  if (S.src === v.id) goHome();
  await load();
  if (D.data) loadDisc();
  if (!r.item) return toast('Removido da lista (não havia nada baixado)');
  toast('Vídeo excluído', {undo: () => restoreItem(r.item, null, 'Vídeo restaurado').then(() => D.data && loadDisc())});
}

export async function rerenderAll(s) {
  const todo = s.clips.filter(c => c.status !== 'publicado'), pub = s.clips.length - todo.length;
  const ok = await confirmBox({title: 'Renderizar de novo?', danger: false,
    body: `${todo.length} ${todo.length > 1 ? 'cortes entram' : 'corte entra'} na fila da GPU com o pipeline atual (uns minutos cada). Trechos, títulos e estados ficam como estão${pub ? `; ${plural(pub, 'publicado não muda', 'publicados não mudam')}` : ''}.`,
    ok: 'Renderizar'});
  if (!ok) return;
  askNotify();
  const ids = new Set(todo.map(c => c.id));
  releaseVideos(c => c.source.id === s.id && ids.has(c.id));
  let r;
  try { r = await api('/api/rerender-all', {source: s.id}); }
  catch (e) { return fail('Não deu para renderizar', e); }
  await load(S.cur ? keyOf(S.cur) : null);
  kickPoll();
  toast(`${plural(r.queued.length, 'corte na fila', 'cortes na fila')}. Aviso quando acabar.`);
}

// nova seleção de cortes: os atuais vão juntos para a lixeira (Restaurar devolve) e o /shorts roda de novo
export async function regenClips(s) {
  const pub = s.clips.filter(c => c.status === 'publicado').length;
  const ok = await confirmBox({title: 'Gerar os cortes de novo?', danger: true,
    body: `O Claude escolhe os momentos outra vez e renderiza tudo (uns minutos por corte). Os ${s.clips.length} cortes atuais${pub ? `, inclusive ${plural(pub, 'publicado', 'publicados')},` : ''} vão juntos para a lixeira: dá para restaurar.`,
    extra: '<label class="capall"><input type="checkbox" id="regenAvoid" checked> escolher momentos diferentes dos atuais</label>',
    ok: 'Gerar de novo'});
  if (!ok) return;
  const avoid = $('#regenAvoid')?.checked ?? true;
  askNotify();
  releaseVideos(c => c.source.id === s.id);
  try { await api('/api/shorts/regen', {id: s.id, avoid}); }
  catch (e) { return fail('Não deu para gerar de novo', e); }
  goHome(); await load(); kickPoll();
  toast('O Claude está escolhendo os cortes de novo. Os antigos estão na lixeira. Aviso quando acabar.');
}

export async function freeSource(s) {
  const ok = await confirmBox({title: 'Apagar o vídeo baixado?',
    body: `Apaga work/${s.id}/source.mp4 (${fmtBytes(s.source_bytes)}) de vez, sem lixeira. Os cortes, capas e a transcrição ficam. Para ajustar trechos ou renderizar de novo, vai precisar preparar o vídeo de novo (baixa outra vez).`,
    ok: `Liberar ${fmtBytes(s.source_bytes)}`});
  if (!ok) return;
  let r;
  try { r = await api('/api/delete-source', {source: s.id}); }
  catch (e) { return fail('Não deu para apagar', e); }
  await load(S.cur ? keyOf(S.cur) : null);
  toast(`${fmtBytes(r.freed)} liberados`);
}

// vídeo é de um perfil só: mover tira da lista deste e põe na do outro (o /shorts segue o perfil novo)
async function moveVideo(s, pid) {
  const to = P.list.find(p => p.id === pid); if (!to) return;
  try { await api('/api/video/profile', {id: s.id, profile: pid}); }
  catch (e) { return fail('Não deu para mover', e); }
  toast(`${s.title.slice(0, 40)} foi para ${to.name}`);
  goHome(); await load(); loadDisc();
}

/* ---------- menu ⋯ Vídeo ---------- */
$('#vmenuBtn').onclick = e => {
  const s = srcOf(S.src); if (!s) return;
  const todo = s.clips.filter(c => c.status !== 'publicado').length, old = oldAudio(s);
  const allPub = s.clips.every(c => c.status === 'publicado');
  showMenu(e.currentTarget, `
    <button data-mi="rerender"${!s.source_bytes || !todo ? ' disabled' : ''}>Renderizar ${todo > 1 ? `os ${todo} cortes` : 'o corte'} de novo<small>${!s.source_bytes ? 'sem o vídeo baixado' : old ? `${old} com áudio antigo` : 'publicados ficam'}</small></button>
    <button data-mi="regen"${!s.source_bytes ? ' disabled' : ''}>Gerar cortes de novo<small>${!s.source_bytes ? 'sem o vídeo baixado' : 'nova seleção; atuais vão p/ lixeira'}</small></button>
    <button data-mi="free"${!s.source_bytes ? ' disabled' : ''}>Liberar o vídeo baixado<small>${s.source_bytes ? fmtBytes(s.source_bytes) + (allPub ? ' · tudo publicado' : '') : 'já liberado'}</small></button>
    <hr>
    <a data-mi="yt" href="${esc(s.url || ytUrl(s.id))}" target="_blank" rel="noopener">Abrir no YouTube<small>↗</small></a>
    <button data-mi="report">Relatório do Claude</button>
    <button data-mi="covers">Sugerir capas com o Claude<small>texto e cena de todos os cortes</small></button>
    ${P.list.length > 1 ? '<hr>' + P.list.filter(p => p.id !== P.active).map(p => `<button data-mi="mv:${esc(p.id)}">Mover para ${esc(p.name)}<small>outro perfil</small></button>`).join('') : ''}
    <hr>
    <button data-mi="del" class="danger">Excluir vídeo…<small>vai para a lixeira</small></button>`, a => {
    if (a.startsWith('mv:')) moveVideo(s, a.slice(3));
    else if (a === 'rerender') rerenderAll(s);
    else if (a === 'regen') regenClips(s);
    else if (a === 'free') freeSource(s);
    else if (a === 'report') openReport(s.id, s.title);
    else if (a === 'covers') api('/api/cover/suggest', {source: s.id})
      .then(() => { toast('O Claude está escrevendo as capas. Aviso quando acabar.'); kickPoll(); }).catch(e => fail('Não deu', e));
    else if (a === 'del') deleteVideo(s);
  });
};

