// Tela inicial: colar link do YouTube e "Seus vídeos" (fontes já cortadas + preparadas sem cortes).
import {$, esc, nn, fmtLen, fmtBytes, plural, api, toast, fail, copy, askNotify, store, ytUrl, running, setTitle, patch} from './util.js';
import {S, D, UI, STATE_LABEL, oldAudio, srcOf, productMix} from './state.js';
import {openSource} from './nav.js';
import {deleteVideo, freeSource} from './desk.js';
import {loadDisc, vstate} from './discover.js';
import {kickPoll, openLog, openReport} from './tasks.js';

let MSORT = store.get('shorts-msort', 'todo');
export const Q720 = () => $('#q720').checked;
$('#q720').checked = store.get('shorts-q720', 0) === 1;
$('#q720').onchange = () => store.set('shorts-q720', Q720() ? 1 : 0);

export function renderHome() {
  const cut = S.data.filter(s => s.clips.length);
  const prepared = ((D.data && D.data.prepared) || []).filter(p => !cut.some(s => s.id === p.id));
  $('#mine').hidden = !cut.length && !prepared.length;
  $('#mSort').value = MSORT;
  const cnt = (s, st) => s.clips.filter(c => c.status === st).length;
  const tot = st => cut.reduce((n, s) => n + cnt(s, st), 0);
  $('#mWhen').textContent = '';
  const pend = s => cnt(s, 'revisar') ? 0 : cnt(s, 'aprovado') ? 1 : 2;  // S.data vem do mais novo para o mais velho
  const items = [...prepared.map(p => ({p})), ...cut.map((s, i) => ({s, i}))];
  const key = it => (it.p || it.s).channel || '';
  items.sort((a, b) => MSORT === 'channel' ? key(a).localeCompare(key(b), 'pt-BR')
    : MSORT === 'recent' ? (a.p ? -1 : 0) - (b.p ? -1 : 0) || (a.i ?? -1) - (b.i ?? -1)
    : (a.p ? -1 : pend(a.s)) - (b.p ? -1 : pend(b.s)) || (a.i ?? -1) - (b.i ?? -1));
  patch($('#mGrid'), items.map(it => it.p ? readyCard(it.p) : cutCard(it.s)).join(''));
  renderStats(cut, prepared);
  streamerMode();
}

/* ---------- modo streamer (instalação do próprio streamer): lives do canal no lugar de "em alta" ---------- */
const L = {items: null, error: null, at: 0, busy: false};
function streamerMode() {
  const on = !!(D.data && D.data.streamer);
  document.body.classList.toggle('streamer', on);
  $('#lives').hidden = !on;
  if (!on) return;
  if (!L.busy && Date.now() - L.at > 20000) loadLives();
  else renderLives();
}
async function loadLives(force = false) {
  L.busy = true;
  try { const r = await api('/api/lives' + (force ? '?force=1' : '')); L.items = r.items; L.error = r.error; }
  catch (e) { L.error = e.message; }
  L.busy = false; L.at = Date.now(); renderLives();
}
function renderLives() {
  const g = $('#lGrid');
  if (L.items === null) { g.innerHTML = '<p class="empty-note">Procurando as lives do canal…</p>'; return; }
  $('#lWhen').textContent = L.error ? 'não deu para ver as lives: ' + L.error : '';
  if (!L.items.length) { g.innerHTML = '<p class="empty-note">Nenhuma live encontrada no canal do perfil.</p>'; return; }
  patch(g, L.items.map(liveCard).join(''));
}
function liveCard(v) {
  const j = v.job, busy = running(j), onAir = v.live === 'is_live' || v.live === 'is_upcoming';
  const what = onAir ? '<span class="pill revisar">ao vivo agora</span>' : v.clips ? `<span class="pill aprovado">${plural(v.clips, 'corte', 'cortes')}</span>`
    : v.prepared ? 'transcrita' : '';
  const act = onAir ? '<button class="btn ghost" disabled title="Dá para cortar quando a live terminar e o YouTube liberar o replay">Espere terminar</button>'
    : v.clips ? '<button class="btn ghost" data-l="open">Ver cortes</button>'
    : busy ? '<button class="linkbtn" data-l="log">ver log</button>'
    : `<button class="btn" data-l="cut" title="Baixa o áudio, transcreve e o Claude escolhe e renderiza os cortes (uns 30–60 min numa live longa)">Cortar esta live</button>`;
  return `<div class="mcard" data-live="${esc(v.id)}">${thumbImg(v.id)}
    <span class="bd"><span class="t" title="${esc(v.title)}">${esc(v.title)}</span>
      <span class="ch">${v.duration ? fmtLen(v.duration) : ''}${what ? ' · ' : ''}${what}</span>
      ${j && busy ? vstate({...v, cuts: 0, job: j}) : ''}
      <span class="acts">${act}<span class="spacer"></span><a class="linkbtn" href="${esc(ytUrl(v.id))}" target="_blank" rel="noopener">YouTube ↗</a></span></span></div>`;
}
$('#lRefresh').onclick = () => loadLives(true);
$('#lGrid').addEventListener('click', async e => {
  const b = e.target.closest('[data-l]'); if (!b) return;
  const id = b.closest('.mcard').dataset.live, v = (L.items || []).find(x => x.id === id), m = b.dataset.l;
  if (m === 'open') return openSource(id);
  if (m === 'log' && v && v.job) return openLog(v.job.key, v.title);
  if (m === 'cut') {
    askNotify();
    try { await api('/api/prepare', {url: ytUrl(id), title: v && v.title, then_shorts: true}); toast('Cortando a live: aviso quando os cortes ficarem prontos.'); }
    catch (err) { return fail('Não deu', err); }
    L.at = 0; loadDisc(); kickPoll();
  }
});

// resumo do topo: o que falta fazer e quanto disco os vídeos ocupam
function renderStats(cut, prepared) {
  const all = cut.flatMap(s => s.clips), by = st => all.filter(c => c.status === st).length;
  const rev = by('revisar'), apr = by('aprovado'), pub = by('publicado');
  if (UI.view === 'home') setTitle(rev ? `${rev} a revisar` : '');
  const disk = S.data.reduce((n, s) => n + (s.output_bytes || 0) + (s.work_bytes || 0), 0);
  const src = S.data.reduce((n, s) => n + (s.source_bytes || 0), 0);
  const freeable = cut.filter(s => s.clips.every(c => c.status === 'publicado')).reduce((n, s) => n + (s.source_bytes || 0), 0);
  const mx = productMix(all);
  const mixSub = !mx ? '' : mx.judged ? `${mx.pct}% de produto (meta ~${mx.goal}%)` : `${mx.np} de ${mx.n} ${mx.n === 1 ? 'decidido é' : 'decididos são'} de produto`;
  const old = cut.reduce((n, s) => n + oldAudio(s), 0);
  const tile = (cls, n, label, sub, act) => `<button class="stat ${cls}${n === 0 ? ' zero' : ''}"${act ? `data-hs="${act}"` : 'disabled'}><b>${n}</b><span>${label}</span>${sub ? `<small title="${esc(sub)}">${esc(sub)}</small>` : ''}</button>`;
  $('#hStats').hidden = !cut.length && !prepared.length;
  $('#hStats').innerHTML = [
    tile(rev ? 'rev hero' : 'rev', rev, rev === 1 ? 'corte a revisar' : 'cortes a revisar', rev ? 'Revisar agora →' : 'nada pendente', rev && 'revisar'),
    tile('apr', apr, apr === 1 ? 'pronto para publicar' : 'prontos para publicar', apr ? 'abre o próximo' : '', apr && 'aprovado'),
    tile('', pub, pub === 1 ? 'publicado' : 'publicados', mixSub, null),
    tile('', prepared.length, 'para cortar', prepared.length ? 'baixados, sem cortes' : '', prepared.length && 'cut'),
    // lixeira ainda ocupa disco até esvaziar: entra no total e o tile abre a lixeira
    tile(old ? 'bad quiet' : 'quiet', fmtBytes(disk + (S.trashBytes || 0)), 'em disco', S.trashBytes ? `${fmtBytes(S.trashBytes)} na lixeira: esvaziar →` : freeable ? `${fmtBytes(freeable)} liberáveis (tudo publicado)` : src ? `${fmtBytes(src)} em vídeos baixados` : '', S.trashBytes ? 'trash' : null),
    ...(old ? [tile('bad', old, 'com áudio antigo', 'renderize de novo pelo ⋯ Vídeo', null)] : []),
  ].join('');
}
$('#hStats').addEventListener('click', e => {
  const b = e.target.closest('[data-hs]'); if (!b) return;
  const st = b.dataset.hs;
  if (st === 'trash') return $('#trashBtn').click();
  if (st === 'cut') return $('#mGrid .mcard.ready')?.scrollIntoView({behavior: 'smooth', block: 'center'});
  const s = S.data.find(x => x.clips.some(c => c.status === st)), c = s && s.clips.find(x => x.status === st);
  if (c) openSource(s.id, c.id);
});
const thumbImg = id => `<span class="th"><img src="https://i.ytimg.com/vi/${encodeURIComponent(id)}/mqdefault.jpg" alt="" loading="lazy"></span>`;

function cutCard(s) {
  const n = st => s.clips.filter(c => c.status === st).length, rev = n('revisar'), apr = n('aprovado'), pub = n('publicado');
  const main = rev ? `<button class="btn" data-m="open" title="Abre no primeiro corte a revisar">Revisar ${rev}</button>`
    : apr ? `<button class="btn go" data-m="open">Publicar ${apr}</button>` : '<button class="btn ghost" data-m="open">Ver cortes</button>';
  const old = oldAudio(s);
  return `<div class="mcard${!rev && !apr ? ' done' : ''}" data-src="${esc(s.id)}">
    ${thumbImg(s.id).replace('<span class="th">', '<span class="th go" data-m="open" title="Abrir a mesa de corte">')}
    <span class="bd"><span class="t go" data-m="open" title="Abrir: ${esc(s.title)}">${esc(s.title)}</span><span class="ch">${esc(s.channel)} · ${plural(s.clips.length, 'corte', 'cortes')}</span>
      <span class="st">${rev ? `<span class="pill revisar">${rev} a revisar</span>` : ''}${apr ? `<span class="pill aprovado">${apr} ${apr > 1 ? 'prontos' : 'pronto'}</span>` : ''}${pub ? `<span class="pill publicado">${pub} ${pub > 1 ? 'publicados' : 'publicado'}</span>` : ''}</span>
      <span class="strip">${s.clips.slice(0, 8).map(c => `<button class="mini st-${c.status}" data-m="clip" data-c="${c.id}" title="${esc(nn(c.id) + ' · ' + c.title)} (${STATE_LABEL[c.status].toLowerCase()})">${(c.thumbs || [])[0] ? `<img src="${c.thumbs[0].url}" alt="" loading="lazy">` : ''}</button>`).join('')}${s.clips.length > 8 ? `<span class="more">+${s.clips.length - 8}</span>` : ''}</span>
      ${old ? `<span class="ch warn">${old} com áudio antigo (96 kHz): abra e use ⋯ Vídeo › Renderizar de novo</span>` : ''}
      <span class="acts">${main}${!rev && !apr && s.source_bytes ? `<button class="btn ghost sm" data-m="freesrc" title="Todos publicados: o vídeo baixado não é mais necessário">Liberar ${fmtBytes(s.source_bytes)}</button>` : ''}<span class="spacer"></span><button class="linkbtn" data-m="del">Excluir</button></span></span></div>`;
}
function readyCard(p) {
  const j = p.job, busy = running(j);
  const what = p.prepared ? 'baixado e transcrito' : busy ? 'preparando' : 'não preparado';
  const acts = busy ? `<button class="btn ghost sm" data-m="cancel">Cancelar</button><button class="linkbtn" data-m="log">ver log</button>`
    : p.prepared ? `<button class="btn" data-m="gen" title="O Claude lê a transcrição, escolhe os melhores momentos e renderiza (uns 10–20 min)">Gerar cortes</button><button class="btn ghost sm" data-m="cmd" title="Copia o comando para colar no Claude Code (para conversar durante a escolha)">Copiar /shorts</button>`
    : `<button class="btn" data-m="reprep">Preparar de novo</button>`;
  return `<div class="mcard${p.prepared && !busy ? ' ready' : ''}" data-ready="${esc(p.id)}">
    ${thumbImg(p.id)}
    <span class="bd"><span class="t" title="${esc(p.title)}">${esc(p.title)}</span><span class="ch">${esc(p.channel)}${p.channel ? ' · ' : ''}${p.duration ? fmtLen(p.duration) + ' · ' : ''}${what}</span>
      ${j ? vstate({...p, cuts: 0, job: j}) : ''}
      <span class="acts">${acts}<span class="spacer"></span>${p.report && !busy ? '<button class="linkbtn" data-m="report">relatório</button>' : ''}<a class="linkbtn" href="${esc(p.url)}" target="_blank" rel="noopener">YouTube ↗</a>${busy ? '' : '<button class="linkbtn" data-m="del">Excluir</button>'}</span></span></div>`;
}
$('#mGrid').addEventListener('click', async e => {
  const b = e.target.closest('[data-m],[data-va]'); if (!b) return;
  const card = b.closest('.mcard'), m = b.dataset.m || b.dataset.va, id = card.dataset.src || card.dataset.ready;
  if (m === 'ckhelp') return $('#ckDlg').showModal();
  const p = ((D.data && D.data.prepared) || []).find(x => x.id === id);
  if (m === 'clip') return openSource(card.dataset.src, +b.dataset.c);
  if (m === 'open') {
    const s = srcOf(card.dataset.src);
    const next = s && (s.clips.find(c => c.status === 'revisar') || s.clips.find(c => c.status === 'aprovado'));
    return openSource(card.dataset.src, next ? next.id : null);
  }
  if (m === 'cmd') return copy('/shorts ' + ytUrl(id), 'Comando copiado: cole no Claude Code');
  if (m === 'del') return deleteVideo(srcOf(id) || p);
  if (m === 'freesrc') return freeSource(srcOf(id));
  if (m === 'log' && p && p.job) return openLog(p.job.key, p.title);
  if (m === 'report') return openReport(id, p ? p.title : id);
  try {
    if (m === 'gen') { askNotify(); await api('/api/shorts/run', {id}); toast('O Claude está escolhendo os cortes. Aviso quando acabar.'); }
    else if (m === 'cancel' && p && p.job) await api('/api/jobs/cancel', {key: p.job.key});
    else if (m === 'retry' && p && p.job) await api('/api/jobs/retry', {key: p.job.key});
    else if (m === 'reprep') { askNotify(); await api('/api/prepare', {id, title: p && p.title, max_height: Q720() ? 720 : null}); toast('Preparo iniciado'); }
  } catch (err) { return fail('Não deu', err); }
  loadDisc(); kickPoll();
});
$('#mSort').onchange = e => { MSORT = e.target.value; store.set('shorts-msort', MSORT); renderHome(); };

/* ---------- colar link do YouTube ---------- */
const YT_RE = /(?:youtube\.com\/(?:watch\?[^\s]*v=|shorts\/|live\/|embed\/)|youtu\.be\/)[A-Za-z0-9_-]{11}/;
$('#addUrl').addEventListener('submit', async e => {
  e.preventDefault();
  const url = $('#urlIn').value.trim(), cut = e.submitter && e.submitter.value === 'cut';
  if (!url) return;
  if (!YT_RE.test(url)) {
    $('#urlIn').setCustomValidity('Cole um link de vídeo do YouTube (youtube.com/watch?v=…, youtu.be/…, /shorts/ ou /live/)');
    $('#urlIn').reportValidity(); $('#urlIn').focus(); return;
  }
  askNotify();
  try {
    await api('/api/prepare', {url, max_height: Q720() ? 720 : null, then_shorts: cut});
    $('#urlIn').value = '';
    toast(cut ? 'Preparando; depois o Claude gera os cortes. Aviso quando acabar.' : 'Preparo iniciado');
  } catch (err) { return fail('Não deu', err); }
  loadDisc(); kickPoll();
});
$('#urlIn').addEventListener('input', e => e.target.setCustomValidity(''));
// colou um link do YouTube na tela inicial (fora de um campo): vai direto para a caixa
document.addEventListener('paste', e => {
  if (UI.view !== 'home' || /INPUT|TEXTAREA/.test(document.activeElement.tagName)) return;
  const t = (e.clipboardData || window.clipboardData).getData('text');
  if (YT_RE.test(t)) { e.preventDefault(); $('#urlIn').value = t.trim(); $('#urlIn').focus(); toast('Link colado: escolha Só preparar ou Preparar e cortar'); }
});
