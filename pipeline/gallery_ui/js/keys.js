// Atalhos de teclado. O editor de trechos tem os seus (editorKey); diálogos abertos e menus não recebem atalhos.
import {$, menuOpen} from './util.js';
import {S, UI} from './state.js';
import {togglePlay, toggleMute, nudgeVol} from './player.js';
import {move, toggleApprove, togglePublish, deleteClip} from './desk.js';
import {setTab, download, copyTitle, copyDesc} from './sheet.js';
import {openEditor, editorOpen, editorKey} from './editor.js';
import {toggleTasks, tasksOpen} from './tasks.js';
import {goHome} from './nav.js';
import {toggleSafe} from './side.js';
import {toast} from './util.js';

// modo foco: só o player e a barra de revisão (revisar assistindo); lembrado neste navegador
export function toggleFocus(on = !document.body.classList.contains('focus')) {
  document.body.classList.toggle('focus', on);
  try { localStorage.setItem('shorts-focus', on ? '1' : ''); } catch {}
  toast(on ? 'Modo foco: F volta' : 'Modo foco desligado');
}
try { if (localStorage.getItem('shorts-focus')) document.body.classList.add('focus'); } catch {}

document.addEventListener('keydown', e => {
  // Ctrl+Z fora de campo de texto = "Desfazer" do aviso na tela (aprovar, publicar, apagar)
  if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === 'z' && !/INPUT|TEXTAREA|SELECT/.test(e.target.tagName)
      && !editorOpen() && !document.querySelector('dialog[open]')) {
    const u = $('#toastUndo');
    if (!u.hidden && u.dataset.undo && $('#toast').classList.contains('on')) { e.preventDefault(); u.click(); }
    return;
  }
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  if (document.querySelector('dialog[open]') || menuOpen()) return;
  if (editorOpen()) return editorKey(e);
  const tag = e.target.tagName, k = e.key;
  if ((tag === 'INPUT' && !['range', 'checkbox'].includes(e.target.type)) || tag === 'TEXTAREA' || tag === 'SELECT') { if (k === 'Escape') e.target.blur(); return; }
  if (k === 'Escape' && tasksOpen()) { e.preventDefault(); toggleTasks(false); return; }
  if (k === '?') { e.preventDefault(); $('#helpDlg').showModal(); return; }
  if (k === 'g' || k === 'G') { e.preventDefault(); toggleTasks(); return; }
  if (UI.view !== 'desk') return;
  const c = S.cur;
  if (k === 'Escape') { e.preventDefault(); goHome(); return; }
  if (k === '/') { e.preventDefault(); $('#q').hidden = false; $('#q').focus(); $('#q').select(); return; }
  if (e.target.type === 'range' && k.startsWith('Arrow')) return;  // setas ajustam o slider
  if (k === 'j' || k === 'J' || k === 'ArrowUp') { e.preventDefault(); move(-1); return; }
  if (k === 'k' || k === 'K' || k === 'ArrowDown') { e.preventDefault(); move(1); return; }
  if (k === '1' || k === '2') { e.preventDefault(); setTab(['pub', 'edit'][+k - 1]); return; }
  if (k === 'f' || k === 'F') { e.preventDefault(); toggleFocus(); return; }
  if (k === 'm' || k === 'M') { e.preventDefault(); toggleMute(); return; }
  if (k === '-' || k === '+' || k === '=') { e.preventDefault(); nudgeVol(k === '-' ? -0.1 : 0.1); return; }
  if (!c) return;
  // ← → pulam 5 s (o player nativo já faz isso quando tem foco)
  if ((k === 'ArrowLeft' || k === 'ArrowRight') && tag !== 'VIDEO') {
    e.preventDefault();
    const p = $('#player'); if (!p.duration) return;
    p.currentTime = Math.max(0, Math.min(p.duration - 0.05, p.currentTime + (k === 'ArrowLeft' ? -5 : 5))); return;
  }
  if (k === ' ') {
    if (tag === 'VIDEO' || (tag === 'BUTTON' && !e.target.classList.contains('crow')) || tag === 'SUMMARY' || tag === 'A') return;
    e.preventDefault(); togglePlay(); return;
  }
  const map = {t: () => copyTitle(c), d: () => copyDesc(c), b: () => download(c), a: () => toggleApprove(c, true), p: () => togglePublish(c),
    e: () => c.segments && c.segments.length && openEditor(c), z: () => toggleSafe()};
  const fn = map[k.toLowerCase()];
  if (fn) { e.preventDefault(); fn(); return; }
  if (k === 'Delete') { e.preventDefault(); deleteClip(c); }
});
$('#helpBtn').onclick = () => $('#helpDlg').showModal();
