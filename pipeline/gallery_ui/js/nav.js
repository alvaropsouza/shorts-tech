// Navegação: tela inicial (#) ↔ mesa de um vídeo (#v/<id>). O editor de trechos é uma camada por cima da mesa.
import {$, toast, setTitle} from './util.js';
import {S, UI, srcOf} from './state.js';
import {player} from './player.js';
import {renderClips, counts, select} from './desk.js';
import {renderHome} from './home.js';
import {loadDisc} from './discover.js';
import {editorOpen, closeEditor} from './editor.js';

export function setView(v) {
  UI.view = v === 'desk' ? 'desk' : 'home';
  document.body.dataset.view = UI.view;
  if (UI.view === 'home') { player.pause(); S.src = null; renderHome(); loadDisc(); }
}
export function goHome(push = true) {
  if (editorOpen()) closeEditor(false);
  if (push && location.hash !== '#' && location.hash !== '') history.pushState(null, '', '#');
  setView('home');
}
export function openSource(id, clipId, push = true) {
  const s = srcOf(id);
  if (!s || !s.clips.length) { toast('Esse vídeo ainda não tem cortes'); return goHome(push); }
  const same = S.src === id && UI.view === 'desk';
  S.src = id;
  if (!same) { S.filter = ''; S.q = ''; $('#q').value = ''; }
  if (push && location.hash !== '#v/' + encodeURIComponent(id)) history.pushState(null, '', '#v/' + encodeURIComponent(id));
  setView('desk');
  $('#srcName').textContent = s.title; $('#srcName').title = s.title;
  setTitle(s.title.length > 40 ? s.title.slice(0, 38).trim() + '…' : s.title);
  counts(); renderClips();
  const c = (clipId != null && s.clips.find(x => x.id === clipId)) || s.clips.find(x => x.status === 'revisar')
    || s.clips.find(x => x.status === 'aprovado') || s.clips[0];
  select(c);
}
export function route(push = false) {
  const m = /^#v\/(.+)$/.exec(location.hash);
  if (m && S.data.length) openSource(decodeURIComponent(m[1]), null, push); else setView('home');
}
window.addEventListener('popstate', () => { if (editorOpen()) closeEditor(false); route(false); });
$('#backBtn').onclick = () => goHome();
$('#homeLink').onclick = e => { e.preventDefault(); goHome(); };
