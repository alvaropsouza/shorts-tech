// Tarefas em segundo plano: acompanhamento (/api/version), avisos quando acabam, gaveta "Tarefas", log.
import {$, esc, nn, fmtLen, hhmm, plural, api, toast, fail, notify, askNotify, active, running} from './util.js';
import {S, UI, srcOf, find, warnings} from './state.js';
import {load, renderStage, paintRow, rerenderOne} from './desk.js';
import {loadDisc} from './discover.js';
import {openSource} from './nav.js';

const KIND = {prepare: 'Preparo', shorts: 'Cortes (Claude)', render: 'Render', thumbs: 'Capas', discover: 'Busca', covers: 'Capa (Claude)'};
const STATUS = {running: ['run', 'rodando'], queued: ['', 'na fila'], waiting: ['wait', 'esperando'], ok: ['aprovado', 'pronto'], error: ['err', 'falhou'], cancelled: ['', 'cancelada']};
const JW = {seen: new Map(), ui: null, boot: null, timer: null, dismissed: null, latest: null};

/* ---------- acompanhamento ---------- */
function jobDone(j) {
  const ok = j.status === 'ok', t = j.title || '';
  const log = {label: 'Ver log', run: () => openLog(j.key, t)};  // falhou: o motivo está no log
  if (j.kind === 'render') {
    // já na tela esse corte: sem botão; senão "Ver corte" leva até ele (pode estar em outro vídeo)
    const here = UI.view === 'desk' && S.cur && S.cur.source.id === j.vid && S.cur.id === j.clip;
    const act = !ok ? log : here ? null : {label: 'Ver corte', run: () => openSource(j.vid, j.clip)};
    if (!ok) { notify(`A renderização do corte ${nn(j.clip)} falhou`, '', false, act); return load(); }
    // depois de recarregar: o render novo pode ter aviso de QA (abertura fraca, duração…); diz qual
    return load(here ? `${j.vid}/${j.clip}` : null).then(() => {
      const c = find(`${j.vid}/${j.clip}`), w = c ? warnings(c) : [];
      notify(`Corte ${nn(j.clip)} renderizado`, w.length ? `${w.length === 1 ? '1 aviso' : w.length + ' avisos'} (${w[0]}${w.length > 1 ? '…' : ''})` : '', true, act);
    });
  }
  if (j.kind === 'shorts') {
    // conta depois de recarregar: "5 cortes prontos"; zero corte não é "prontos" (motivo no log)
    const name = t.replace(/^Gerando cortes: /, '');
    return load().then(() => {
      const n = j.vid ? (srcOf(j.vid)?.clips.length ?? 0) : null;
      if (!ok) notify('A geração de cortes falhou', name, false, log);
      else if (n === 0) notify('O Claude não gerou nenhum corte', name, false, log);
      else notify(n ? plural(n, 'corte pronto', 'cortes prontos') : 'Cortes prontos', name, true,
        j.vid ? {label: 'Abrir vídeo', run: () => openSource(j.vid)} : null);
      return loadDisc();
    });
  }
  if (j.kind === 'covers') {  // texto/cena/estilo da capa sugeridos: recarrega para aparecer no painel
    const here = UI.view === 'desk' && S.cur && S.cur.source.id === j.vid;
    return load().then(() => notify(ok ? 'Capas sugeridas' : 'Não deu para sugerir as capas', t.replace(/^Sugerindo capas?: /, ''), ok,
      !ok ? log : here ? null : {label: 'Abrir vídeo', run: () => openSource(j.vid)}));
  }
  if (j.kind === 'prepare') {
    // "Preparar e cortar" já encadeia os cortes; senão o próximo passo fica no próprio aviso
    const gen = ok && j.vid && !j.then_shorts ? {label: 'Gerar cortes', run: async () => {
      try { askNotify(); await api('/api/shorts/run', {id: j.vid}); toast('O Claude está escolhendo os cortes. Aviso quando acabar.'); kickPoll(); }
      catch (err) { fail('Não deu para gerar os cortes', err); }
    }} : null;
    notify(ok ? 'Vídeo preparado' : 'O preparo falhou', t, ok, ok ? gen : log);
    return loadDisc();
  }
}

export async function pollVersion() {
  clearTimeout(JW.timer);
  let v;
  try { v = await api('/api/version'); }
  catch { JW.timer = setTimeout(pollVersion, 5000); return; }
  if (JW.ui === null) JW.ui = v.ui;
  JW.latest = v.ui;
  $('#upd').hidden = v.ui === JW.ui || JW.dismissed === v.ui;
  if (JW.boot && v.boot !== JW.boot) toast('Galeria reiniciada com o código novo');
  JW.boot = v.boot;
  const pend = $('#pend');
  pend.hidden = !v.pending; pend.textContent = v.pending ? 'atualização: ' + v.pending : '';
  pend.classList.toggle('bad', /erro/.test(v.pending || ''));
  pend.title = 'A galeria reinicia sozinha com o código novo assim que nenhuma tarefa estiver rodando.';
  let touchCur = false, homeStale = false;
  for (const j of v.jobs) {
    const before = JW.seen.get(j.key);
    // tarefa que começou fora desta aba (outra aba, terminal, /shorts no chat): o card do vídeo
    // na tela inicial só se atualiza sozinho quando já sabe de algo rodando, então recarrega aqui
    if (JW.polled && j.vid && ['prepare', 'shorts'].includes(j.kind) && active(j) && !(before && active({status: before}))) homeStale = true;
    if (before && before !== j.status && ['queued', 'running'].includes(before) && ['ok', 'error'].includes(j.status)) jobDone(j);
    if (before === 'running' && j.status === 'waiting' && j.limited) {
      notify('Limite de uso do Claude', `Os cortes saem sozinhos às ${hhmm(j.retry_at)}`, false);
      loadDisc();
    }
    JW.seen.set(j.key, j.status);
    if (j.kind === 'render') {  // progresso ao vivo na lista e no palco
      const c = S.list.find(x => x.source.id === j.vid && x.id === j.clip);
      if (c && (active(j) || j.status === 'error')) { c.render = j; paintRow(c); if (c === S.cur) touchCur = true; }
    }
  }
  if (touchCur && UI.view === 'desk') renderStage();
  if (homeStale && UI.view === 'home') loadDisc();
  JW.polled = true;
  badge(v.jobs);
  if (drawerOpen()) renderTasks();
  const busy = v.jobs.some(active);
  JW.timer = setTimeout(pollVersion, busy ? 2000 : 6000);
}
export const kickPoll = () => setTimeout(pollVersion, 400);
$('#updGo').onclick = () => location.reload();
$('#updX').onclick = () => { JW.dismissed = JW.latest; $('#upd').hidden = true; };

function badge(jobs) {
  const run = jobs.filter(active).length, wait = jobs.filter(j => j.status === 'waiting').length;
  const b = $('#tasksBadge');
  const n = run + wait;
  b.hidden = !n;
  b.className = n ? (run ? 'badge' : 'badge wait') : '';
  b.textContent = n || '';
  // estado + o que é a gaveta (o title do HTML sumia no 1º poll); aria-label p/ não ler só "Tarefas 2"
  const st = n ? `${run} rodando ou na fila${wait ? `, ${wait} esperando nova tentativa` : ''}` : 'nenhuma rodando';
  const t = $('#tasksBtn');
  t.title = `Tarefas em segundo plano (preparo, cortes, render, capas): ${st} (G)`;
  t.setAttribute('aria-label', `Tarefas, ${st}`);
}

/* ---------- gaveta ---------- */
const drawer = $('#tasks');
const drawerOpen = () => drawer.classList.contains('on');
let listTimer;
export function toggleTasks(open = !drawerOpen()) {
  drawer.classList.toggle('on', open);
  $('#tasksBtn').setAttribute('aria-expanded', String(open));
  clearTimeout(listTimer);
  if (open) { renderTasks(); $('#tasksX').focus(); }
}
$('#tasksBtn').onclick = () => toggleTasks();
$('#tasksX').onclick = () => toggleTasks(false);
export const tasksOpen = drawerOpen;
// clique fora da gaveta fecha (menos em diálogo aberto por ela, como o log, e no aviso com Desfazer)
document.addEventListener('pointerdown', e => {
  if (!drawerOpen() || drawer.contains(e.target) || e.target.closest('#tasksBtn,dialog,.toast,.menu')) return;
  toggleTasks(false);
});

function taskHtml(j) {
  const [cls, label] = STATUS[j.status] || ['', j.status];
  const pr = j.progress || {};
  const pctv = pr.overall ?? pr.pct;
  const line = j.status === 'waiting' ? (j.limited ? `Limite do Claude: roda de novo às ${hhmm(j.retry_at)}` : `Nova tentativa às ${hhmm(j.retry_at)} (${j.attempt + 1}/${j.max_tries})`)
    : j.status === 'running' ? (pr.label ? `${pr.label}${pr.pct != null ? ` ${pr.pct}%` : ''}${pr.left ? ` · faltam ${pr.left}` : ''}` : (j.lines || [])[0] || 'começando…')
    : j.status === 'error' ? (j.bot ? 'O YouTube pediu login (anti-robô)' : j.reason || (j.lines || [])[0] || '')
    : j.ended ? `terminou às ${hhmm(j.ended)}${j.started ? ` · levou ${fmtLen(j.ended - j.started)}` : ''}` : '';
  const canOpen = j.vid && srcOf(j.vid)?.clips.length;
  const retry = j.status === 'waiting' || (j.status === 'error' && ['render', 'shorts', 'prepare', 'discover', 'covers'].includes(j.kind));
  return `<div class="task${running(j) ? '' : ' done'}" data-key="${esc(j.key)}">
    <div class="tt"><span class="k">${KIND[j.kind] || j.kind}</span><b title="${esc(j.title)}">${esc(j.title || j.key)}</b><span class="pill ${cls}">${label}</span></div>
    ${line ? `<div class="ln" title="${esc(line)}">${esc(line)}</div>` : ''}
    ${j.status === 'running' ? `<div class="prog${pctv == null ? ' indet' : ''}"><i style="${pctv == null ? '' : `width:${pctv}%`}"></i></div>` : ''}
    <div class="ac"><button class="btn quiet sm" data-ta="log">Log</button>
      ${running(j) ? '<button class="btn quiet sm" data-ta="cancel">Cancelar</button>' : ''}
      ${retry ? '<button class="btn ghost sm" data-ta="retry">Tentar de novo</button>' : ''}
      ${canOpen ? `<button class="btn ghost sm" data-ta="open">${j.kind === 'render' ? 'Abrir corte' : 'Abrir vídeo'}</button>` : ''}</div>
  </div>`;
}
let LAST = [];
export async function renderTasks() {
  clearTimeout(listTimer);
  let r;
  try { r = await api('/api/jobs'); } catch (e) { $('#taskList').innerHTML = `<p class="empty-note">Não deu para ler as tarefas: ${esc(e.message)}</p>`; return; }
  LAST = r.jobs;
  const live = r.jobs.filter(running), past = r.jobs.filter(j => !running(j)).slice(0, 15);
  // a lista é refeita a cada poll: guarda o botão com foco (tarefa + ação) para devolver depois
  const list = $('#taskList'), fb = list.contains(document.activeElement) && document.activeElement.closest('[data-ta]');
  const fk = fb && [fb.closest('.task').dataset.key, fb.dataset.ta];
  list.innerHTML = (live.length ? `<p class="grp">Agora</p>${live.map(taskHtml).join('')}` : '<p class="empty-note">Nenhuma tarefa rodando. Preparos, cortes do Claude, renders e capas aparecem aqui.</p>')
    + (past.length ? `<p class="grp">Recentes</p>${past.map(taskHtml).join('')}` : '');
  if (fk) {
    const t = [...list.querySelectorAll('.task')].find(x => x.dataset.key === fk[0]);
    // ação sumiu (ex.: Cancelar depois que terminou): foco no Log da mesma tarefa, senão no fechar
    (t?.querySelector(`[data-ta=${fk[1]}]`) || t?.querySelector('[data-ta=log]') || $('#tasksX')).focus({preventScroll: true});
  }
  if (drawerOpen()) listTimer = setTimeout(renderTasks, live.length ? 2000 : 8000);
}
$('#taskList').addEventListener('click', async e => {
  const b = e.target.closest('[data-ta]'); if (!b) return;
  const j = LAST.find(x => x.key === b.closest('.task').dataset.key); if (!j) return;
  const a = b.dataset.ta;
  try {
    if (a === 'log') return openLog(j.key, j.title);
    if (a === 'open') { toggleTasks(false); return openSource(j.vid, j.kind === 'render' ? j.clip : null); }
    if (a === 'cancel') { await api('/api/jobs/cancel', {key: j.key}); toast('Tarefa cancelada'); }
    else if (a === 'retry') {
      if (j.status === 'waiting' || j.kind === 'discover') await api('/api/jobs/retry', {key: j.key});
      else if (j.kind === 'render') { const c = S.list.find(x => x.source.id === j.vid && x.id === j.clip); if (c) rerenderOne(c); else await api('/api/rerender', {source: j.vid, clip: j.clip}); }
      else if (j.kind === 'shorts') await api('/api/shorts/run', {id: j.vid});
      else if (j.kind === 'prepare') await api('/api/prepare', {id: j.vid});
      else if (j.kind === 'covers') await api('/api/cover/suggest', {source: j.vid, clip: j.clip});
      toast('Tentando de novo');
    }
  } catch (err) { return fail('Não deu', err); }
  kickPoll(); renderTasks(); loadDisc();
});

/* ---------- log / relatório ---------- */
let logTimer;
export async function openLog(key, title) {
  const d = $('#logDlg');
  $('#logTitle').textContent = title || 'Log';
  clearTimeout(logTimer);
  const tick = async () => {
    try {
      const j = await api('/api/jobs/log?key=' + encodeURIComponent(key)), pre = $('#logPre');
      const atEnd = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 8;
      pre.textContent = j.lines.join('\n') || '(sem saída ainda)'; if (atEnd) pre.scrollTop = pre.scrollHeight;
      if (d.open && running(j)) logTimer = setTimeout(tick, 1500);
    } catch (e) { $('#logPre').textContent = e.message; }
  };
  if (!d.open) d.showModal();
  await tick(); $('#logPre').scrollTop = $('#logPre').scrollHeight;
}
$('#logDlg').addEventListener('close', () => clearTimeout(logTimer));
export async function openReport(id, title) {
  try {
    const r = await api('/api/report?id=' + encodeURIComponent(id)); clearTimeout(logTimer);
    $('#logTitle').textContent = 'Relatório do Claude: ' + title; $('#logPre').textContent = r.text;
    if (!$('#logDlg').open) $('#logDlg').showModal();
  } catch (e) { fail('Sem relatório', e); }
}
