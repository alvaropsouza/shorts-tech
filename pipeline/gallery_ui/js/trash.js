// Lixeira: cortes e vídeos apagados, restaurar, esvaziar (definitivo).
import {$, esc, nn, fmtBytes, api, toast, fail} from './util.js';
import {D, srcOf} from './state.js';
import {openSource} from './nav.js';
import {load, trashCount} from './desk.js';
import {loadDisc} from './discover.js';

// focus: índice do Restaurar que ganha o foco ao re-renderizar, ou 'empty' (botão Esvaziar)
export async function openTrash(focus = null) {
  const d = $('#trashDlg');
  const body = $('#trashBody'), act = $('#trashActions');
  const close = '<button class="btn ghost" data-t="close">Fechar</button>';
  // abrindo de novo: não mostra (nem deixa clicar) a lista da última vez enquanto busca a atual
  if (!d.open) {
    $('#trashSum').textContent = '';
    body.innerHTML = '<p class="empty-note">Abrindo a lixeira…</p>';
    act.innerHTML = close;
    d.showModal();
  }
  body.setAttribute('aria-busy', 'true');
  let t;
  try { t = await api('/api/trash'); } catch (e) { body.innerHTML = `<p class="empty-note">Não deu para ler a lixeira: ${esc(e.message)}</p>`; return; }
  finally { body.removeAttribute('aria-busy'); }
  $('#nTrash').textContent = t.items.length || ''; trashCount();
  if (!t.items.length) {
    $('#trashSum').textContent = '';
    body.innerHTML = '<p class="empty-note">A lixeira está vazia. Cortes e vídeos apagados ficam aqui até você esvaziar.</p>';
    act.innerHTML = close;
    if (focus !== null) act.querySelector('[data-t=close]').focus();
    return;
  }
  const when = ms => new Date(ms).toLocaleString('pt-BR', {dateStyle: 'short', timeStyle: 'short'});
  body.innerHTML = `<ul class="titems">${t.items.map(i => `<li><div class="info">
      <b>${esc(i.kind === 'clip' ? `${nn(i.clip)}. ${i.title}` : i.title)}</b>
      <span>${i.kind === 'video' ? `vídeo completo${i.clips ? ` com ${i.clips} ${i.clips === 1 ? 'corte' : 'cortes'}` : ''} (download e legendas)`
        : i.kind === 'source' ? `vídeo de origem com ${i.clips} ${i.clips === 1 ? 'corte' : 'cortes'}` : `corte de ${esc(i.source_title)}`}, ${fmtBytes(i.bytes)}, apagado em ${when(i.deleted_at)}</span></div>
      <button class="btn ghost sm" data-t="restore" data-id="${esc(i.id)}" data-k="${i.kind === 'clip' ? esc(i.source + '/' + i.clip) : ''}" data-kind="${i.kind}">Restaurar</button></li>`).join('')}</ul>`;
  if (D.data) loadDisc();
  act.innerHTML = `${close}<button class="btn danger" data-t="empty" data-files="${t.files}" data-bytes="${t.bytes}">Esvaziar e liberar ${fmtBytes(t.bytes)}</button>`;
  $("#trashSum").textContent = `${t.items.length} ${t.items.length === 1 ? "item" : "itens"} · ${fmtBytes(t.bytes)}`;
  if (focus === 'empty') act.querySelector('[data-t=empty]').focus();
  else if (focus !== null) {
    const rs = body.querySelectorAll('[data-t=restore]');
    rs[Math.min(focus, rs.length - 1)].focus();
  }
}
$('#trashBtn').onclick = () => openTrash();
$('#trashDlg').addEventListener('click', async e => {
  const b = e.target.closest('[data-t]'); if (!b) return;
  const t = b.dataset.t;
  if (t === 'close') $('#trashDlg').close();
  else if (t === 'restore') {
    b.disabled = true;
    const idx = [...$('#trashBody').querySelectorAll('[data-t=restore]')].indexOf(b);
    try {
      const r = await api('/api/restore', {item: b.dataset.id}); await load(b.dataset.k || null);
      const clip = b.dataset.kind === 'clip';
      // "Abrir" leva direto ao corte (ou vídeo) restaurado, que pode estar longe da tela atual
      const act = srcOf(r.source)?.clips.length
        ? {label: 'Abrir', run: () => { $('#trashDlg').close(); openSource(r.source, clip ? r.clip : null); }} : null;
      toast(clip ? 'Corte restaurado' : 'Vídeo restaurado', {act});
    }
    catch (err) { fail('Não deu para restaurar', err); }
    openTrash(idx);
  } else if (t === 'empty') {
    const files = +b.dataset.files, bytes = +b.dataset.bytes;
    $('#trashActions').innerHTML = `<p style="margin:0 auto 0 0;font-size:14px">Apagar de vez ${files} ${files === 1 ? 'arquivo' : 'arquivos'} (${fmtBytes(bytes)})? Não dá para desfazer.</p>
      <button class="btn ghost" data-t="cancelEmpty">Cancelar</button><button class="btn danger" data-t="confirmEmpty">Esvaziar lixeira</button>`;
    $('#trashActions [data-t=cancelEmpty]').focus();
  } else if (t === 'cancelEmpty') openTrash('empty');
  else if (t === 'confirmEmpty') {
    try { const r = await api('/api/trash/empty', {}); toast(`Lixeira esvaziada, ${fmtBytes(r.freed)} liberados`); }
    catch (err) { fail('Não deu para esvaziar a lixeira', err); }
    openTrash(0);
  }
});
