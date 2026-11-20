// Player do corte + volume geral (salvo neste navegador, vale para todo corte e para o editor).
import {$, store, toast} from './util.js';

export const player = $('#player');
export const VOL = {v: 0.8, m: false, ...store.get('shorts-volume', {})};

let syncing = false;
export function applyVol(save = true) {
  VOL.v = Math.max(0, Math.min(1, +VOL.v || 0));
  syncing = true; player.volume = VOL.v; player.muted = VOL.m; syncing = false;
  const pct = Math.round(VOL.v * 100);
  $('#vol').value = pct; $('#volN').textContent = VOL.m ? '0' : pct;
  const box = $('.vol'); box.classList.toggle('muted', VOL.m || pct === 0); box.classList.toggle('low', pct < 50);
  $('#mute').setAttribute('aria-label', VOL.m ? 'Ativar som (M)' : 'Silenciar (M)');
  if (save) store.set('shorts-volume', VOL);
}
export function nudgeVol(d) { VOL.v += d; VOL.m = false; applyVol(); toast(`Volume ${Math.round(VOL.v * 100)}`); }
export function toggleMute() { VOL.m = !VOL.m; if (!VOL.m && VOL.v === 0) VOL.v = 0.5; applyVol(); }
export function stopPlayer() { player.pause(); player.removeAttribute('src'); player.load(); delete player.dataset.key; }
export function togglePlay() { player.paused ? player.play().catch(() => {}) : player.pause(); }

$('#vol').addEventListener('input', e => { VOL.v = e.target.value / 100; VOL.m = VOL.v === 0; applyVol(); });
$('#mute').onclick = toggleMute;
player.addEventListener('volumechange', () => {  // mexeu no controle nativo do player: vira o novo padrão
  if (syncing) return;
  VOL.v = player.volume; VOL.m = player.muted; applyVol();
});
applyVol(false);
