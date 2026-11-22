// Painel do corte: cabeçalho (avisos, permissão) + abas Publicar / Editar / Detalhes.
import {$, $$, esc, nn, fmtTs, fmtDur, fmtBytes, api, toast, fail, copy, store, active} from './util.js';
import {S, TITLE_MAX, STATE_LABEL, warnings, musicName, isDone, setDone, goalOf} from './state.js';
import {player} from './player.js';
import {paintRow, counts, setStatus, rerenderOne, publishNext} from './desk.js';
import {openEditor} from './editor.js';
import {openLog, kickPoll} from './tasks.js';

const shopee = q => 'https://shopee.com.br/search?keyword=' + encodeURIComponent(q);
const ml = q => 'https://lista.mercadolivre.com.br/' + encodeURIComponent(q.trim().replace(/\s+/g, '-'));
const TABS = ['pub', 'edit', 'info'];

export function setTab(t) {
  if (!TABS.includes(t)) return;
  S.tab = t; store.set('shorts-tab', t);
  $$('.panel .ptabs button').forEach(b => b.setAttribute('aria-selected', String(b.dataset.tab === t)));
  renderBody(true);
}
$$('.panel .ptabs button').forEach(b => b.onclick = () => setTab(b.dataset.tab));

function permNote(s) {
  const p = String(s.permission || '?').toLowerCase(), ch = esc(s.channel || 'canal');
  if (['sim', 'ok', 'yes'].includes(p)) return '';
  if (['nao', 'não', 'no'].includes(p)) return `<p class="note bad">${ch} não autoriza cortes. Não publique.</p>`;
  return `<p class="note warn">Permissão de ${ch} não confirmada. Confirme antes de publicar.
    <span class="permact">O canal autoriza cortes? <button class="linkbtn" data-a="perm" data-p="sim">sim, autoriza</button> · <button class="linkbtn" data-a="perm" data-p="nao">não autoriza</button></span></p>`;
}

export function renderPanel() {
  const c = S.cur;
  $$('.panel .ptabs button').forEach(b => b.setAttribute('aria-selected', String(b.dataset.tab === S.tab)));
  if (!c) { $('#phead').innerHTML = ''; $('#pbody').innerHTML = '<p class="empty-note">Escolha um corte na lista.</p>'; $('#infoDot').hidden = true; return; }
  const s = c.source, w = warnings(c), r = c.render;
  $('#phead').innerHTML = `
    <div class="k"><span class="num">CORTE ${nn(c.id)} DE ${s.clips.length}</span><span class="pill ${c.status}">${STATE_LABEL[c.status]}</span><span>${fmtDur(c.duration)}</span>${c.score != null ? `<span>· score ${esc(c.score)}</span>` : ''}</div>
    <h2>${esc(c.title)}</h2>
    ${permNote(s)}
    ${r && r.status === 'error' ? '<p class="note bad">A última renderização falhou. <button class="linkbtn" data-a="rlog">ver log</button> · <button class="linkbtn" data-a="rretry">tentar de novo</button></p>' : ''}
    ${w.length ? `<div class="note warn"><b>${w.length > 1 ? w.length + ' avisos' : 'Aviso'}</b><ul>${w.map(x => `<li>${esc(x)}</li>`).join('')}</ul></div>` : ''}`;
  $('#infoDot').hidden = true;
  renderBody();
}

// digitando num campo: não recria o HTML (perderia o cursor); redesenha ao sair do campo
function renderBody(force = false) {
  const body = $('#pbody'), c = S.cur, ae = document.activeElement;
  if (!force && ae && body.contains(ae) && ae.dataset.e && S.bodyFor === c) { S.bodyDirty = true; return; }
  S.bodyFor = c; S.bodyDirty = false;
  if (!c) return;
  body.innerHTML = S.tab === 'edit' ? editTab(c) : S.tab === 'info' ? infoTab(c) : pubTab(c);
}

/* ---------- Publicar ---------- */
// capa feita no ChatGPT: a galeria monta o prompt (texto + cena + estilo das referências) e recebe a imagem de volta
const COVER_STYLES = {
  manchete: {label: 'Manchete', hint: 'texto no topo, pessoa embaixo',
    person: 'Recorte a pessoa e coloque-a na metade de baixo, centralizada, do peito para cima, olhando para a câmera ou com expressão forte (surpresa, mão no queixo). Luz de contorno brilhante atrás dela para destacar do fundo.',
    text: 'no terço de cima da imagem, em 2 ou 3 linhas centralizadas, letras muito grossas e condensadas (estilo Anton/Impact), caixa alta; as palavras principais em amarelo e as outras em branco, contorno preto grosso e sombra forte.'},
  faixas: {label: 'Faixas', hint: 'pessoa em cima, cena embaixo',
    person: 'Use a pessoa no terço de cima, como no enquadramento da foto (peito para cima, cenário de podcast desfocado atrás). A cena ilustrada ocupa toda a metade de baixo.',
    text: 'no meio da imagem, entre a pessoa e a cena, em 2 faixas retangulares levemente inclinadas, uma rosa-magenta e outra azul-ciano, com letras pretas muito grossas em caixa alta.'},
};
const coverOf = c => {
  const cv = c.cover || {};
  const fbText = c.title.replace(/[#|].*$/, '').split(/\s+/).slice(0, 6).join(' ');
  return {text: cv.text || fbText.toUpperCase(), scene: cv.scene || '', style: COVER_STYLES[cv.style] ? cv.style : 'manchete', auto: !cv.text};
};
export function coverPrompt(c) {
  const cv = coverOf(c), st = COVER_STYLES[cv.style];
  const scene = cv.scene || `uma cena que mostre de forma visual e dramática o assunto deste vídeo: "${c.title}". ${(c.description || '').split(/[.!?\n]/)[0]}`;
  return `Crie uma capa vertical 9:16 (1080×1920 px) para um YouTube Short, no estilo das capas de podcasts brasileiros que viralizam.

PESSOA: use a foto anexada. Mantenha o rosto, o cabelo, os óculos e a roupa exatamente iguais (não mude a identidade nem a idade). ${st.person}

CENA DE FUNDO: ${scene}. Ilustração digital hiper-realista e cinematográfica, cores muito saturadas, contraste alto, iluminação dramática, muitos detalhes.

TEXTO: escreva exatamente "${cv.text}" (português do Brasil, sem erros de ortografia, sem trocar nem acrescentar palavras), ${st.text}

REGRAS: nenhum outro texto, logo ou marca d'água; deixe livres os 15% de baixo e a faixa estreita da direita (botões do app); o assunto tem que ser entendido em 1 segundo numa tela de celular pequena.`;
}
function coverBox(c) {
  const cv = coverOf(c), mine = c.covers || [], face = (c.thumbs || [])[0];
  const base = esc(c.file.replace(/\.mp4$/i, ''));
  return `<div class="cvbox">
    <div class="cvhead"><b>Capa com IA</b><small>feita no ChatGPT</small><span class="spacer"></span><button class="linkbtn" data-a="cvsuggest" title="O Claude lê a fala do corte e escreve texto, cena e estilo de novo (uns 30 s)">${cv.auto ? 'Sugerir com o Claude' : 'Sugerir de novo'}</button></div>
    <label class="f" for="cvText">Texto da capa <small class="savenote" data-n="cover-text">${cv.auto ? 'sugerido pelo título: encurte' : '2–5 palavras'}</small></label>
    <input class="field" id="cvText" data-e="cover-text" value="${esc(cv.text)}" maxlength="80">
    <label class="f" for="cvScene">Cena de fundo <small class="savenote" data-n="cover-scene">${cv.scene ? '' : 'vazio = o ChatGPT imagina pelo título'}</small></label>
    <textarea class="field" id="cvScene" data-e="cover-scene" rows="3" placeholder="ex.: a Terra vista do espaço com um asteroide em chamas vindo em direção a ela, raios e cidades em guerra embaixo">${esc(cv.scene)}</textarea>
    <div class="cvstyle" role="group" aria-label="Estilo da capa">${Object.entries(COVER_STYLES).map(([k, v]) => `<button data-a="cvstyle" data-k="${k}" aria-pressed="${k === cv.style}" title="${esc(v.hint)}">${v.label}<small>${esc(v.hint)}</small></button>`).join('')}</div>
    <ol class="cvsteps">
      <li><button class="btn" data-a="cvprompt">Copiar prompt</button>${face ? ` <a class="btn ghost" href="${face.url}" download="${base}_rosto.jpg" data-a="cvface">Baixar foto do rosto</a>` : ''}</li>
      <li>No <a href="https://chatgpt.com/" target="_blank" rel="noopener">ChatGPT ↗</a>, anexe a foto e cole o prompt.</li>
      <li>Copie a imagem pronta e cole aqui:</li>
    </ol>
    <label class="cvdrop" id="cvDrop" tabindex="0">Colar (Ctrl+V), arrastar ou <u>escolher arquivo</u><input type="file" id="cvFile" accept="image/png,image/jpeg,image/webp" hidden></label>
    ${mine.length ? `<div class="capas">${mine.map((m, i) => `<div class="capa">
        <a class="pic" href="${m.url}" target="_blank" rel="noopener" aria-label="Ver capa ${i + 1}"><img src="${m.url}" alt="" loading="lazy"></a>
        <span class="row"><a class="linkbtn" href="${m.url}" download="${base}_capa_ia${i + 1}.${m.file.split('.').pop()}" data-a="capadl">Baixar</a><button class="linkbtn" data-a="cvdel" data-f="${esc(m.file)}">apagar</button></span>
      </div>`).join('')}</div>
      <p class="hint">No computador: YouTube Studio → Conteúdo → Shorts → lápis → Capa → Enviar arquivo.</p>` : ''}
  </div>`;
}
async function coverSend(c, file) {
  if (!file || !/^image\/(png|jpe?g|webp)$/.test(file.type)) return toast('Use uma imagem PNG, JPG ou WEBP', {error: true});
  const data = await new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = no; r.readAsDataURL(file); });
  try {
    const r = await api('/api/cover/upload', {source: c.source.id, clip: c.id, data});
    c.covers = r.covers; done(c, 'capa'); renderBody(true); toast('Capa salva');
  } catch (e) { fail('Não deu para salvar a capa', e); }
}
function capas(c) {
  return coverBox(c) + '<div class="cvhead"><b>Quadros do vídeo</b><small>foto do rosto para o ChatGPT</small></div>' + frames(c);
}
function frames(c) {
  const th = c.thumbs || [];
  if (!th.length) return c.source.thumbs_busy
    ? '<div class="vstate">Escolhendo os melhores quadros… (uns 30 s por corte)<div class="prog indet"><i></i></div></div>'
    : '<p class="hint">Sem capas ainda.</p><div class="btns"><button class="btn ghost sm" data-a="genthumbs">Gerar capas</button></div>';
  return `<div class="capas">${th.map((t, i) => `<div class="capa">
      <button class="pic" data-a="capaseek" data-i="${i}" aria-label="Ver o quadro em ${fmtDur(t.t)} no player"><img src="${t.url}" alt="" loading="lazy"></button>
      <span class="ts">${fmtTs(t.t)}<small>${esc(t.why || 'no corte')}</small></span>
      <span class="row"><button class="linkbtn" data-a="capats" data-i="${i}" title="Copiar o tempo">Copiar</button><a class="linkbtn" href="${t.url}" download="${esc(c.file.replace(/\.mp4$/i, ''))}_capa${i + 1}.jpg" data-a="capadl">Baixar</a></span>
    </div>`).join('')}</div>
    <p class="hint">Sem capa própria: no app, em <b>Capa</b>, arraste até esse tempo.</p>
    ${c.source.thumbs_busy ? '<p class="hint">Gerando capas…</p>' : '<button class="linkbtn" data-a="redothumbs">Refazer capas deste corte</button>'}`;
}

function pubTab(c) {
  const len = c.title.length, prods = c.products || [];
  const credit = c.music ? /m[úu]sica:/i.test(c.description) : null;
  const step = (id, n, title, body, done, side = '') => `<li class="step${done ? ' done' : ''}"><span class="n" aria-hidden="true"><span>${n}</span></span><div><h3>${title}${done ? '<span class="sr"> (feito)</span>' : ''}${side}</h3>${body}</div></li>`;
  return `<ol class="steps">
    ${step('dl', 1, 'Baixar o vídeo', `<div class="btns"><button class="btn" data-a="dl">Baixar mp4<kbd>B</kbd></button><span class="hint" style="margin:0">${fmtBytes(c.bytes)}</span></div>`, isDone(c, 'dl'))}
    ${step('title', 2, 'Colar o título', `<div class="readbox title">${esc(c.title)}</div>
      <div class="under"><button class="linkbtn" data-a="gotoedit">editar</button><button class="btn" data-a="title">Copiar título<kbd>T</kbd></button></div>
      ${len > TITLE_MAX ? `<p class="hint bad">O YouTube corta depois de ${TITLE_MAX} caracteres. Encurte na aba Editar.</p>` : ''}`,
      isDone(c, 'title'), `<small class="chars${len > TITLE_MAX ? ' over' : ''}">${len}/${TITLE_MAX}</small>`)}
    ${step('desc', 3, 'Colar a descrição', `<div class="readbox desc${S.descOpen ? ' open' : ''}" data-a="descmore" title="${S.descOpen ? 'Recolher' : 'Ver a descrição inteira'}">${esc(c.description)}${c.hashtags.length ? `<span class="tags">${esc(c.hashtags.join(' '))}</span>` : ''}</div>
      <div class="under"><span class="btns"><button class="linkbtn" data-a="descmore">${S.descOpen ? 'recolher' : 'ver tudo'}</button><button class="linkbtn" data-a="gotoedit">editar</button></span><span class="btns"><button class="btn ghost" data-a="tags">Só hashtags</button><button class="btn" data-a="desc">Copiar descrição<kbd>D</kbd></button></span></div>
      ${credit === false ? `<p class="hint bad">Falta o crédito da música “${esc(musicName(c.music))}” (licença CC BY). Cole na descrição pela aba Editar.</p>` : credit ? '<p class="hint good">Crédito da música incluído.</p>' : ''}`, isDone(c, 'desc'))}
    ${step('capa', 4, 'Escolher a capa', capas(c), isDone(c, 'capa'))}
    ${step('prod', 5, 'Marcar produtos', prods.length ? prods.map((p, i) => `<div class="prod"><b>${esc(p.name)}</b>${p.why ? `<div class="w">${esc(p.why)}</div>` : ''}
        <div class="btns"><a class="btn ghost sm" href="${shopee(p.search || p.name)}" target="_blank" rel="noopener" data-a="prodlink">Shopee ↗</a><a class="btn ghost sm" href="${ml(p.search || p.name)}" target="_blank" rel="noopener" data-a="prodlink">Mercado Livre ↗</a><button class="linkbtn" data-a="term" data-i="${i}">Copiar termo</button></div></div>`).join('')
      : c.kind === 'produto' ? `<p class="hint bad">Corte de produto sem produto listado. Adicione em work/${esc(c.source.id)}/clips.json (products).</p>`
      : '<p class="hint">Corte de conteúdo, sem produtos para marcar.</p>', (!prods.length && c.kind !== 'produto') || isDone(c, 'prod'))}
    ${step('pub', 6, 'Marcar publicado', c.status === 'publicado'
      ? '<div class="btns"><span class="pill publicado">Publicado</span><button class="btn quiet sm" data-a="unpub">Voltar para aprovado</button></div>'
      : '<button class="btn go" data-a="pub">Marcar publicado<kbd>P</kbd></button>', c.status === 'publicado')}
  </ol>`;
}

/* ---------- Editar ---------- */
function editTab(c) {
  const len = c.title.length;
  return `<div class="form">
    <label class="f" for="fTitle">Título <small class="chars${len > TITLE_MAX ? ' over' : ''}" id="tChars">${len}/${TITLE_MAX}</small></label>
    <input class="field title" id="fTitle" data-e="title" value="${esc(c.title)}" maxlength="200">
    <label class="f" for="fDesc">Descrição <small class="savenote" data-n="description">salva sozinho</small></label>
    <textarea class="field" id="fDesc" data-e="description">${esc(c.description)}</textarea>
    <label class="f" for="fTags">Hashtags <small>separadas por espaço</small></label>
    <textarea class="field tagsf" id="fTags" data-e="hashtags" rows="2" placeholder="#shorts #tema">${esc(c.hashtags.join(' '))}</textarea>
    <label class="f">Tipo do corte <small>conta na meta de ~${goalOf(c.source)}% produto do perfil</small></label>
    <div class="seg2" role="group" aria-label="Tipo do corte">
      <button data-a="kind" data-k="conteudo" aria-pressed="${c.kind !== 'produto'}">Conteúdo</button><button data-a="kind" data-k="produto" aria-pressed="${c.kind === 'produto'}">Produto</button>
    </div>
    <p class="savenote" data-n="title" style="margin-top:12px"></p>
    <div class="callout"><p><b>Trechos e legenda</b>Mover começo e fim, reordenar, tirar trechos, corrigir palavras da legenda.</p>
      <button class="btn ghost" data-a="trim"${active(c.render) || !(c.segments || []).length ? ' disabled' : ''}>Abrir editor<kbd>E</kbd></button></div>
  </div>`;
}

const timers = {};
function fieldVal(el) {
  const f = el.dataset.e;
  return f === 'hashtags' ? el.value.split(/[\s,]+/).filter(t => t.replace(/#/g, '')).map(t => '#' + t.replace(/^#+/, '')) : el.value;
}
function saveNote(f, text, cls = '') {
  const n = $(`#pbody [data-n="${f === 'hashtags' ? 'description' : f}"]`);
  if (n) { n.textContent = text; n.className = 'savenote ' + cls; }
}
async function saveField(c, el) {
  const f = el.dataset.e, val = fieldVal(el);
  if (f.startsWith('cover-')) {  // texto/cena da capa → clips.json (cover)
    const k = f.slice(6), cur = (c.cover || {})[k] || '';
    if (val.trim() === cur) return;
    saveNote(f, 'salvando…');
    try { const r = await api('/api/cover/meta', {source: c.source.id, clip: c.id, [k]: val}); c.cover = r.cover; saveNote(f, 'salvo', 'ok'); }
    catch (e) { saveNote(f, 'não salvou: ' + e.message, 'bad'); }
    return;
  }
  const before = f === 'hashtags' ? c.hashtags.join(' ') : c[f];
  if ((f === 'hashtags' ? val.join(' ') : val) === before && !el.dataset.unsaved) return;
  if (f === 'title' && !val.trim()) { saveNote(f, 'O título não pode ficar vazio', 'bad'); return; }
  saveNote(f, 'salvando…');
  try {
    const r = await api('/api/meta', {source: c.source.id, clip: c.id, [f]: val});
    c.title = r.title; c.description = r.description; c.hashtags = r.hashtags; delete el.dataset.unsaved;
    saveNote(f, 'salvo', 'ok'); paintRow(c); counts();
    if (S.cur === c) { const h = $('#phead h2'); if (h) h.textContent = c.title; }
  } catch (e) { saveNote(f, 'não salvou: ' + e.message, 'bad'); }
}
$('#pbody').addEventListener('input', e => {
  const el = e.target.closest('[data-e]'), c = S.cur; if (!el || !c) return;
  el.dataset.unsaved = 1;
  if (el.dataset.e === 'title') { const n = el.value.length, ch = $('#tChars'); if (ch) { ch.textContent = `${n}/${TITLE_MAX}`; ch.classList.toggle('over', n > TITLE_MAX); } }
  saveNote(el.dataset.e, 'editando…');
  clearTimeout(timers[el.dataset.e]);
  timers[el.dataset.e] = setTimeout(() => saveField(c, el), 900);
});
$('#pbody').addEventListener('focusout', e => {
  const el = e.target.closest('[data-e]'), c = S.cur; if (!el || !c) return;
  clearTimeout(timers[el.dataset.e]);
  saveField(c, el).then(() => { if (S.bodyDirty && !$('#pbody').contains(document.activeElement)) renderPanel(); });
});
$('#pbody').addEventListener('keydown', e => {
  const el = e.target.closest('input[data-e],textarea[data-e=hashtags]');
  if (el && e.key === 'Enter') { e.preventDefault(); el.blur(); }
});

async function setKind(c, k) {
  const before = c.kind; if (before === k) return;
  c.kind = k; paintRow(c); counts(); renderBody(true);
  try { await api('/api/kind', {source: c.source.id, clip: c.id, kind: k}); toast(k === 'produto' ? 'Marcado como corte de produto' : 'Marcado como corte de conteúdo'); }
  catch (e) { c.kind = before; paintRow(c); counts(); renderBody(true); fail('Não deu para salvar o tipo', e); }
}

/* ---------- Detalhes ---------- */
function infoTab(c) {
  const s = c.source, segs = c.segments || [], tot = segs.reduce((n, [a, b]) => n + (b - a), 0) || 1;
  const perm = String(s.permission || '?').toLowerCase();
  // why vem como "Gancho: … | Meio (~25 s): … | Payoff: …": vira lista, rótulo em negrito
  const parts = String(c.why || '').split(/\s+\|\s+/).filter(Boolean);
  const whyHtml = parts.length > 1 ? `<ul>${parts.map(p => { const m = /^([^:]{1,30}):\s+(.*)$/s.exec(p); return `<li>${m ? `<b>${esc(m[1])}:</b> ${esc(m[2])}` : esc(p)}</li>`; }).join('')}</ul>` : esc(c.why);
  return `${c.why ? `<div class="why"><b>Por que esse corte</b>${parts.length > 1 ? '' : '<br>'}${whyHtml}</div>` : ''}
    <dl class="facts">
      <dt>Duração</dt><dd>${fmtDur(c.duration)}${c.score != null ? ` · score ${esc(c.score)}` : ''}</dd>
      <dt>Tipo</dt><dd>${c.kind === 'produto' ? 'produto' : 'conteúdo'}</dd>
      <dt>Trilha</dt><dd>${c.music ? esc(musicName(c.music)) : 'sem trilha'}</dd>
      <dt>Arquivo</dt><dd>${esc(c.file)} · ${fmtBytes(c.bytes)}</dd>
      <dt>Vídeo</dt><dd><a href="${esc(s.url)}" target="_blank" rel="noopener">${esc(s.title)} ↗</a></dd>
      <dt>Canal</dt><dd>${esc(s.channel || '—')} · permissão ${['sim', 'ok', 'yes'].includes(perm) ? 'confirmada' : ['nao', 'não', 'no'].includes(perm) ? '<b style="color:var(--red)">não autoriza</b>' : 'não confirmada'}</dd>
    </dl>
    ${segs.length ? `<p class="dsec">Montagem: ${segs.length} ${segs.length > 1 ? 'trechos' : 'trecho'} na ordem da edição</p>
      <div class="segbar">${segs.map(([a, b]) => `<i style="flex:${(b - a) / tot}"></i>`).join('')}</div>
      <ul class="seglist">${segs.map(([a, b], i) => `<li><span>${i + 1}.</span><span>${fmtTs(a)} – ${fmtTs(b)}</span><span class="muted">${(b - a).toFixed(1)} s</span></li>`).join('')}</ul>` : ''}
    <p class="dsec">Ações</p>
    <div class="btns"><button class="btn ghost sm" data-a="trim"${active(c.render) || !segs.length ? ' disabled' : ''}>Abrir editor de trechos</button>
      <button class="btn ghost sm" data-a="rerender"${active(c.render) || !s.source_bytes ? ' disabled' : ''} title="${s.source_bytes ? 'Renderiza só este corte com o pipeline atual' : 'O vídeo baixado foi apagado'}">Renderizar de novo</button></div>`;
}

/* ---------- ações do painel ---------- */
export function download(c) {
  const a = $('#dl'); a.href = c.url; a.download = c.file; a.click();
  toast('Download iniciado'); done(c, 'dl');
}
const live = (c, f) => { const el = S.bodyFor === c && $(`#pbody [data-e="${f}"]`); return el ? fieldVal(el) : c[f]; };
export function copyTitle(c) { copy(live(c, 'title'), 'Título copiado'); done(c, 'title'); }
export function copyDesc(c) {
  const d = live(c, 'description'), h = live(c, 'hashtags');
  copy(d + (h.length ? '\n\n' + h.join(' ') : ''), 'Descrição copiada'); done(c, 'desc');
}
function done(c, step) { setDone(c, step); if (S.cur === c && S.tab === 'pub') renderBody(); }

document.querySelector('.panel').addEventListener('click', e => {
  const b = e.target.closest('[data-a]'); const c = S.cur; if (!b || !c) return;
  const a = b.dataset.a;
  if (a === 'dl') download(c);
  else if (a === 'title') copyTitle(c);
  else if (a === 'desc') copyDesc(c);
  else if (a === 'tags') copy(live(c, 'hashtags').join(' '), 'Hashtags copiadas');
  else if (a === 'gotoedit') { setTab('edit'); $('#fTitle')?.focus(); }
  else if (a === 'term') { copy(c.products[+b.dataset.i].search || c.products[+b.dataset.i].name, 'Termo copiado'); done(c, 'prod'); }
  else if (a === 'prodlink') done(c, 'prod');
  else if (a === 'capaseek') { player.currentTime = c.thumbs[+b.dataset.i].t; player.pause(); done(c, 'capa'); }
  else if (a === 'capats') { copy(fmtTs(c.thumbs[+b.dataset.i].t), 'Tempo da capa copiado'); done(c, 'capa'); }
  else if (a === 'capadl') done(c, 'capa');
  else if (a === 'cvprompt') {
    const el = $('#cvText'); if (el && el.value.trim() !== coverOf(c).text) c.cover = {...(c.cover || {}), text: el.value.trim()};
    const sc = $('#cvScene'); if (sc) c.cover = {...(c.cover || {}), scene: sc.value.trim()};
    copy(coverPrompt(c), 'Prompt copiado: cole no ChatGPT junto com a foto do rosto');
  }
  else if (a === 'cvstyle') api('/api/cover/meta', {source: c.source.id, clip: c.id, style: b.dataset.k})
    .then(r => { c.cover = r.cover; renderBody(true); }).catch(e => fail('Não deu', e));
  else if (a === 'cvsuggest') api('/api/cover/suggest', {source: c.source.id, clip: c.id})
    .then(() => { toast('O Claude está escrevendo a capa. Aviso quando acabar.'); kickPoll(); }).catch(e => fail('Não deu', e));
  else if (a === 'cvdel') api('/api/cover/delete', {source: c.source.id, clip: c.id, file: b.dataset.f})
    .then(r => { c.covers = r.covers; renderBody(true); toast('Capa apagada'); }).catch(e => fail('Não deu para apagar', e));
  else if (a === 'genthumbs' || a === 'redothumbs') {
    api('/api/thumbs', {source: c.source.id, clip: a === 'redothumbs' ? c.id : null})
      .then(() => { c.source.thumbs_busy = true; if (a === 'redothumbs') c.thumbs = []; renderBody(); toast('Gerando capas'); watchThumbs(); })
      .catch(e => fail('Não deu para gerar as capas', e));
  }
  else if (a === 'pub') publishNext(c);
  else if (a === 'unpub') setStatus(c, 'aprovado');
  else if (a === 'kind') setKind(c, b.dataset.k);
  else if (a === 'trim') openEditor(c);
  else if (a === 'rerender') rerenderOne(c);
  else if (a === 'rlog') openLog(c.render.key, `Renderização do corte ${nn(c.id)}`);
  else if (a === 'rretry') rerenderOne(c);
  else if (a === 'descmore') { if (!getSelection().toString()) { S.descOpen = !S.descOpen; renderBody(true); } }
  else if (a === 'perm') {
    const ch = c.source.channel, p = b.dataset.p;
    api('/api/permission', {channel: ch, permission: p})
      .then(() => { for (const s of S.data) if (s.channel === ch) s.permission = p; renderPanel(); toast(p === 'sim' ? `${ch}: autoriza cortes` : `${ch}: não autoriza cortes`); })
      .catch(e => fail('Não deu para salvar a permissão', e));
  }
});

// capas sendo geradas: atualiza só capas/estado, sem recarregar a lista (os vídeos piscariam)
let thumbsTimer;
export function watchThumbs() {
  clearTimeout(thumbsTimer);
  if (!S.data.some(s => s.thumbs_busy)) return;
  thumbsTimer = setTimeout(async () => {
    let data;
    try { data = await api('/api/shorts'); } catch { return watchThumbs(); }
    let touched = false;
    for (const ns of data) {
      const s = S.data.find(x => x.id === ns.id); if (!s) continue;
      if (s.thumbs_busy !== ns.thumbs_busy) { s.thumbs_busy = ns.thumbs_busy; touched = true; }
      for (const nc of ns.clips) {
        const c = s.clips.find(x => x.id === nc.id);
        if (c && JSON.stringify(c.thumbs) !== JSON.stringify(nc.thumbs)) { c.thumbs = nc.thumbs; touched = true; paintRow(c); }
      }
    }
    if (touched && S.cur) renderBody();
    if (S.data.some(s => s.thumbs_busy)) watchThumbs();
    else if (touched) toast('Capas prontas');
  }, 2500);
}

// capa do ChatGPT: colar (Ctrl+V), arrastar ou escolher arquivo
$('#pbody').addEventListener('change', e => { if (e.target.id === 'cvFile' && S.cur) coverSend(S.cur, e.target.files[0]); });
$('#pbody').addEventListener('dragover', e => { const d = e.target.closest('#cvDrop'); if (d) { e.preventDefault(); d.classList.add('over'); } });
$('#pbody').addEventListener('dragleave', e => { const d = e.target.closest('#cvDrop'); if (d) d.classList.remove('over'); });
$('#pbody').addEventListener('drop', e => {
  const d = e.target.closest('#cvDrop'); if (!d || !S.cur) return;
  e.preventDefault(); d.classList.remove('over'); coverSend(S.cur, e.dataTransfer.files[0]);
});
document.addEventListener('paste', e => {
  if (!S.cur || !$('#cvDrop') || /INPUT|TEXTAREA/.test(document.activeElement.tagName)) return;
  const f = [...(e.clipboardData || {}).files || []].find(x => x.type.startsWith('image/'));
  if (f) { e.preventDefault(); coverSend(S.cur, f); }
});
