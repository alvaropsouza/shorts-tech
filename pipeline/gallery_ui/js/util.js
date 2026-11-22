// Utilidades sem estado: DOM, formatação, API, toast, confirmação, cópia, notificação.
export const $ = s => document.querySelector(s);
export const $$ = s => [...document.querySelectorAll(s)];
export const esc = s => String(s ?? '').replace(/[&<>"']/g, m => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[m]));
export const nn = n => String(n).padStart(2, '0');
export const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
export const fmtTs = s => { const d = Math.round((s || 0) * 10) / 10; return `${Math.floor(d / 60)}:${(d % 60).toFixed(1).padStart(4, '0')}`; };
export const fmtDur = s => { s = Math.round(s || 0); return `${Math.floor(s / 60)}:${nn(s % 60)}`; };
export const fmtLen = s => { s = Math.round(s || 0); if (s < 60) return `${s} s`; const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60); return h ? `${h}h${nn(m)}` : `${m} min`; };
export const fmtBytes = b => b >= 1 << 30 ? (b / (1 << 30)).toLocaleString('pt-BR', {maximumFractionDigits: 1}) + ' GB'
  : (b / (1 << 20)).toLocaleString('pt-BR', {maximumFractionDigits: b < 10 << 20 ? 1 : 0}) + ' MB';
export const fmtN = n => n >= 1e6 ? (n / 1e6).toLocaleString('pt-BR', {maximumFractionDigits: 1}) + ' mi'
  : n >= 1e3 ? Math.round(n / 1e3).toLocaleString('pt-BR') + ' mil' : String(Math.round(n || 0));
export const fmtAge = d => d < 1 ? 'hoje' : d < 2 ? 'ontem' : `há ${Math.round(d)} dias`;
export const hhmm = t => new Date(t * 1000).toLocaleTimeString('pt-BR', {hour: '2-digit', minute: '2-digit'});
export const ddmm = t => new Date(t * 1000).toLocaleDateString('pt-BR', {day: '2-digit', month: '2-digit', year: '2-digit'});
export const stampDate = st => { const m = /^(\d{4})-(\d\d)-(\d\d)_(\d\d)(\d\d)/.exec(st || ''); return m ? `${m[3]}/${m[2]} às ${m[4]}:${m[5]}` : st; };
export const ytUrl = id => 'https://www.youtube.com/watch?v=' + id;
export const reduced = matchMedia('(prefers-reduced-motion: reduce)');

// tarefas: rodando/na fila (ocupa GPU) e "viva" (inclui esperando nova tentativa)
export const active = j => !!j && (j.status === 'running' || j.status === 'queued');
export const running = j => !!j && ['running', 'queued', 'waiting'].includes(j.status);

// localStorage pode falhar (janela anônima, bloqueio): nunca derruba a página
export const store = {
  get(k, def = null) { try { const v = localStorage.getItem(k); return v === null ? def : JSON.parse(v); } catch { return def; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} },
};

export async function api(path, body) {
  const r = await fetch(path, body === undefined ? {} : {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  let j = null; try { j = await r.json(); } catch {}
  if (!r.ok) throw new Error(j && j.error || `o servidor respondeu ${r.status}`);
  return j;
}

// caixa de erro com "Tentar de novo" (retry: função chamada no clique)
export function errBox(el, title, err, retry) {
  const why = /failed to fetch|networkerror/i.test(err?.message || '') ? 'A galeria não respondeu. Ela pode estar reiniciando; confira se o gallery.py está rodando.' : (err?.message || String(err || ''));
  el.innerHTML = `<div class="errbox" role="alert"><div><b>${esc(title)}</b><small>${esc(why)}</small></div>${retry ? '<button class="btn ghost sm">Tentar de novo</button>' : ''}</div>`;
  if (retry) el.querySelector('.errbox button').onclick = e => { e.currentTarget.disabled = true; e.currentTarget.textContent = 'Tentando…'; retry(); };
}

let toastTimer;
// act: {label, run} = botão de ação no aviso no lugar do Desfazer (ex.: "Abrir" depois de restaurar)
export function toast(msg, {undo, error, act} = {}) {
  const t = $('#toast'), u = $('#toastUndo');
  $('#toastMsg').textContent = msg;
  t.classList.toggle('err', !!error);
  const run = undo || act?.run;
  u.hidden = !run; u.title = undo ? 'Desfazer (Ctrl+Z)' : '';
  u.textContent = undo || !act ? 'Desfazer' : act.label;
  u.dataset.undo = undo ? '1' : '';
  u.onclick = run ? () => { t.classList.remove('on'); run(); } : null;
  t.classList.add('on');
  clearTimeout(toastTimer);
  // tempo de leitura: ~1,8 s para frases curtas, mais para as longas; erro e desfazer ficam mais
  const read = Math.min(7000, 1400 + String(msg).length * 45);
  toastMs = Math.max(read, run ? 6000 : error ? 5000 : 1800);
  if (!held()) toastTimer = setTimeout(() => t.classList.remove('on'), toastMs);
}
// mouse ou foco no aviso: não some (dá tempo de alcançar o Desfazer); ao sair, mais um pouco
let toastMs = 0;
const held = () => { const t = $('#toast'); return t.matches(':hover') || t.contains(document.activeElement); };
const hold = on => {
  clearTimeout(toastTimer);
  if (!on && $('#toast').classList.contains('on')) toastTimer = setTimeout(() => $('#toast').classList.remove('on'), Math.min(toastMs, 2500));
};
$('#toast').addEventListener('pointerenter', () => hold(true));
$('#toast').addEventListener('pointerleave', () => hold(false));
$('#toast').addEventListener('focusin', () => hold(true));
$('#toast').addEventListener('focusout', () => hold(false));
export const fail = (what, e) => toast(`${what}: ${e.message}`, {error: true});

export async function copy(text, msg) {
  try { await navigator.clipboard.writeText(text); }
  catch { const a = document.createElement('textarea'); a.value = text; document.body.appendChild(a); a.select(); document.execCommand('copy'); a.remove(); }
  toast(msg);
}

// danger: botão vermelho só quando a ação apaga algo
export function confirmBox({title, body, ok, extra = '', danger = true}) {
  const d = $('#confirmDlg');
  $('#cTitle').textContent = title; $('#cBody').textContent = body; $('#cExtra').innerHTML = extra;
  const b = $('#cOk'); b.textContent = ok; b.className = 'btn' + (danger ? ' danger' : ' go');
  d.returnValue = '';
  d.showModal();
  // ação que apaga: foco em Cancelar, para um Enter distraído não apagar nada
  (danger ? d.querySelector('button[value=cancel]') : b).focus();
  return new Promise(res => d.addEventListener('close', () => res(d.returnValue === 'ok'), {once: true}));
}

export function askNotify() {
  try { if ('Notification' in window && Notification.permission === 'default') Notification.requestPermission(); } catch {}
}
const APP = document.title;
let BASE_TITLE = APP, unseen = 0;
// título da aba conforme a tela ("vídeo · Mesa de corte"); o contador de avisos fica na frente
export function setTitle(what) {
  BASE_TITLE = what ? `${what} · ${APP}` : APP;
  document.title = unseen ? document.title.replace(/^(\(\d+\) \S+ ).*/, `$1${BASE_TITLE}`) : BASE_TITLE;
}
document.addEventListener('visibilitychange', () => { if (!document.hidden) { unseen = 0; document.title = BASE_TITLE; } });
// act: {label, run} vira botão no aviso e clique na notificação do navegador
export function notify(title, body, ok, act) {
  toast(body ? `${title}: ${body}` : title, {error: !ok, act});
  if (!document.hidden) return;
  unseen++; document.title = `(${unseen}) ${ok ? '✓' : '!'} ${BASE_TITLE}`;
  try { if ('Notification' in window && Notification.permission === 'granted') {
    const n = new Notification(title, {body: body || '', tag: 'mesa-' + title});
    n.onclick = () => { window.focus(); n.close(); act?.run(); };
  } } catch {}
}

// menu suspenso ancorado num botão; fecha com clique fora ou Esc
let openMenu = null;
export function closeMenu() {
  if (!openMenu) return;
  openMenu.el.remove(); openMenu.anchor?.setAttribute('aria-expanded', 'false');
  document.removeEventListener('pointerdown', openMenu.away, true);
  openMenu = null;
}
export function showMenu(anchor, html, onPick, {x, y} = {}) {
  closeMenu();
  const el = document.createElement('div');
  el.className = 'menu'; el.setAttribute('role', 'menu'); el.innerHTML = html;
  el.querySelectorAll('[data-mi]').forEach(b => b.setAttribute('role', 'menuitem'));
  el.querySelectorAll('hr').forEach(h => h.setAttribute('role', 'separator'));
  if (anchor) el.setAttribute('aria-label', anchor.textContent.trim() || anchor.getAttribute('aria-label') || 'Menu');
  document.body.appendChild(el);
  const r = anchor ? anchor.getBoundingClientRect() : {left: x, right: x, bottom: y, top: y};
  const w = el.offsetWidth, h = el.offsetHeight;
  el.style.left = Math.max(8, Math.min(innerWidth - w - 8, (anchor && r.right > innerWidth / 2 ? r.right - w : r.left))) + 'px';
  el.style.top = (r.bottom + 6 + h > innerHeight ? Math.max(8, r.top - h - 6) : r.bottom + 6) + 'px';
  anchor?.setAttribute('aria-expanded', 'true');
  const away = e => { if (!el.contains(e.target) && e.target !== anchor) closeMenu(); };
  document.addEventListener('pointerdown', away, true);
  el.addEventListener('click', e => {
    const b = e.target.closest('[data-mi]'); if (!b || b.disabled) return;
    if (b.tagName === 'A') { setTimeout(closeMenu); return; }  // link: deixa o navegador abrir antes de fechar
    closeMenu(); onPick(b.dataset.mi, b);
  });
  el.addEventListener('keydown', e => {
    if (e.key === 'Escape') { e.stopPropagation(); closeMenu(); anchor?.focus(); return; }
    // setas/Home/End andam entre os itens habilitados (padrão de menu)
    const items = [...el.querySelectorAll('[data-mi]:not(:disabled)')], i = items.indexOf(document.activeElement);
    const to = {ArrowDown: i + 1, ArrowUp: i - 1, Home: 0, End: items.length - 1}[e.key];
    if (to === undefined || !items.length) return;
    e.preventDefault(); e.stopPropagation();
    items[(to + items.length) % items.length].focus();
  });
  openMenu = {el, anchor, away};
  el.querySelector('[data-mi]:not(:disabled)')?.focus();
  return el;
}
export const menuOpen = () => !!openMenu;

// Troca o HTML de algo que é refeito em poll (Descobrir/Seus vídeos a cada 1,5 s durante preparo).
// Mesmo HTML: não mexe (dropdown aberto não fecha). Mudou: devolve o foco ao "mesmo" controle,
// achado pelo card (data-id) e pela posição entre os focáveis dele.
const FOC = 'button,input,select,textarea,a[href]:not([tabindex="-1"])';
const PATCHED = new WeakMap();  // el → {html, first}: outro innerHTML no meio troca o 1º nó e invalida
export function patch(el, html) {
  const p = PATCHED.get(el);
  if (p && p.html === html && p.first === el.firstChild) return;
  const a = document.activeElement, has = a && a !== el && el.contains(a);
  const card = has && a.closest('[data-id]'), id = card && el.contains(card) ? card.dataset.id : null;
  const idx = has ? [...(id ? card : el).querySelectorAll(FOC)].indexOf(a) : -1;
  el.innerHTML = html;
  PATCHED.set(el, {html, first: el.firstChild});
  if (!has) return;
  const scope = id ? [...el.querySelectorAll('[data-id]')].find(x => x.dataset.id === id) : el;
  const f = scope ? [...scope.querySelectorAll(FOC)] : [];
  (f[idx] || f[0])?.focus({preventScroll: true});
}
