// Vídeos em alta (discover.py): ranking, filtros, temas de busca, login do YouTube, canais bloqueados.
import {$, $$, esc, errBox, nn, fmtN, fmtAge, fmtLen, hhmm, ddmm, stampDate, ytUrl, api, toast, fail, copy, confirmBox, askNotify, notify, store, active, running, patch} from './util.js';
import {D, UI, allThemes, multiTheme, themeName, pickTheme} from './state.js';
import {renderHome, Q720} from './home.js';
import {openSource} from './nav.js';
import {counts} from './desk.js';
import {kickPoll, openLog, openReport} from './tasks.js';

function cookieInfo(ck) {
  if (!ck) return null;
  if (ck.mode === 'browser') return {cls: 'ok', text: `Login: cookies do ${ck.browser}`, long: `O pipeline usa os cookies do ${ck.browser} (YT_COOKIES_BROWSER).`};
  if (ck.mode === 'none') return {cls: ck.last_bot ? 'bad' : '', text: ck.last_bot ? 'YouTube bloqueou: configurar login' : 'Login do YouTube: não configurado',
    long: ck.last_bot ? `O YouTube recusou um download às ${hhmm(ck.last_bot)}. Sem cookies, o jeito é esperar algumas horas ou configurar abaixo.` : 'Sem cookies: funciona até o YouTube pedir login.'};
  if (!ck.logged) return {cls: 'bad', text: 'cookies.txt sem login', long: 'O cookies.txt não tem cookies de sessão do YouTube/Google: exporte de novo com a conta logada.'};
  if (ck.expired) return {cls: 'bad', text: 'Cookies vencidos', long: `Os cookies de login venceram em ${ddmm(ck.expires)}. Exporte de novo.`};
  if (ck.rejected) return {cls: 'bad', text: 'Cookies recusados', long: 'O YouTube recusou mesmo com o cookies.txt atual (sessão encerrada ou trocada pelo navegador). Exporte de novo, numa janela anônima.'};
  return {cls: 'ok', text: `Login OK · vence ${ddmm(ck.expires)}`, long: `cookies.txt com login, válido até ${ddmm(ck.expires)}.`};
}

export async function loadDisc(run) {
  let d;
  try { d = await api('/api/discover' + (run ? '?run=' + encodeURIComponent(run) : (D.data && D.data.stamp && D.keepRun ? '?run=' + encodeURIComponent(D.data.stamp) : ''))); }
  catch (e) { errBox($('#dGrid'), 'Não deu para carregar os vídeos em alta', e, () => loadDisc(run)); return; }
  const finished = D.data && running(D.data.job) && d.job && !running(d.job);
  D.data = d;
  if (finished) {
    D.keepRun = false;
    if (d.job.status === 'ok') { toast('Busca concluída'); return loadDisc(); }
    const err = d.job.status === 'error', key = d.job.key || 'discover';
    toast(d.job.status === 'cancelled' ? 'Busca cancelada' : (d.job.reason ? 'A busca falhou: ' + d.job.reason : 'A busca falhou'),
      {error: err, act: err && key ? {label: 'Ver log', run: () => openLog(key, 'Busca de vídeos em alta')} : null});
  }
  renderDisc();
  notifyHot(d);
  if (UI.view === 'home') renderHome(); else counts();  // meta de produto vem dos nichos
  schedulePoll();
}
function schedulePoll() {
  clearTimeout(D.timer);
  const d = D.data; if (!d) return;
  const all = [...d.items, ...(d.prepared || [])];
  const busy = active(d.job) || all.some(v => active(v.job));
  const waiting = all.some(v => v.job && v.job.status === 'waiting');
  if (busy || waiting) D.timer = setTimeout(() => loadDisc(), busy ? (UI.view === 'home' ? 1500 : 5000) : 10000);
}

function discVisible() {
  const f = D.f;
  return D.data.items.filter(v => (f.showHidden || !v.hidden) && (!f.hideCut || !v.cuts)
    && (!f.theme || (v.themes || []).includes(f.theme))
    && (!f.onlyOk || v.permission === 'sim') && (!f.product || (v.product_hits || []).length));
}

function renderDisc() {
  const d = D.data;
  const sel = $('#dRun');
  sel.hidden = d.runs.length < 2;
  // com o seletor de buscas à vista a data já aparece nele: o texto fica só com a contagem
  $('#dWhen').textContent = !d.stamp ? 'nenhuma busca ainda'
    : `${sel.hidden ? `busca de ${stampDate(d.stamp)} · ` : ''}${d.items.length === 1 ? '1 vídeo' : d.items.length + ' vídeos'}${sel.hidden ? '' : ' na busca de'}`;
  sel.innerHTML = d.runs.map(r => `<option value="${esc(r)}"${r === d.stamp ? ' selected' : ''}>${esc(stampDate(r))}</option>`).join('');
  const bl = d.blocked || [];
  $('#dBlocked').hidden = !bl.length; $('#dBlocked').textContent = `Canais bloqueados (${bl.length})`;
  const ci = cookieInfo(d.health && d.health.cookies), ck = $('#dCk');
  ck.hidden = !ci;
  if (ci) { ck.className = 'ckchip ' + ci.cls; ck.textContent = ci.text; ck.title = ci.long; $('#ckState').textContent = ci.long; }
  renderThemes();
  if (!$('#dDays').dataset.set) { $('#dDays').value = String(d.days || 14); if (!$('#dDays').value) $('#dDays').value = '14'; $('#dDays').dataset.set = 1; }
  const j = d.job, busy = running(j);
  $('#dRunBtn').disabled = busy; $('#dRunBtn').textContent = busy ? 'Buscando…' : 'Buscar agora';
  $('#dCancel').hidden = !busy; $('#dLog').hidden = !j;
  const line = $('#dJob');
  line.textContent = j ? (busy ? (j.lines[0] || 'começando…') : j.status === 'ok' ? '' : j.status === 'cancelled' ? 'busca cancelada'
    : j.bot ? 'o YouTube bloqueou a busca (anti-robô): veja o selo de login' : 'a busca falhou' + (j.reason ? ': ' + j.reason : '')) : '';
  line.classList.toggle('err', !!j && j.status === 'error');
  line.title = line.textContent;
  $$('.chip[data-df]').forEach(b => b.setAttribute('aria-pressed', String(!!D.f[b.dataset.df])));
  const list = discVisible(), grid = $('#dGrid');
  // filtro escondendo parte do ranking: diz quanto e dá para limpar (filtros ficam salvos entre visitas)
  // base = o que apareceria sem filtros (descartados só contam se "Mostrar descartados" estiver ligado)
  const base = d.items.filter(v => D.f.showHidden || !v.hidden).length, fc = $('#dFcount'), hid = base - list.length;
  fc.hidden = hid <= 0 || !list.length;
  fc.innerHTML = `mostrando ${list.length} de ${base} · <button class="linkbtn" data-clearf>limpar filtros</button>`;
  if (!d.items.length) { grid.innerHTML = '<p class="empty-note">Nenhuma busca feita ainda. Clique em <b>Buscar agora</b>: leva uns minutos (procura pelas palavras-chave e canais do nicho escolhido).</p>'; return; }
  if (!list.length) {
    const on = $$('.chip[data-df]').filter(b => D.f[b.dataset.df] && b.dataset.df !== 'showHidden').map(b => b.textContent.trim().toLowerCase());
    if (D.f.theme) on.push('nicho ' + themeName(D.f.theme));
    grid.innerHTML = `<div class="empty-note">Os filtros ligados (${esc(on.join(', '))}) escondem ${d.items.length === 1 ? 'o vídeo' : `os ${d.items.length} vídeos`} desta busca. <button class="btn ghost sm" id="dClearF">Limpar filtros</button></div>`;
    return;
  }
  patch(grid, list.map(v => card(v, d.items.indexOf(v) + 1)).join(''));
}

/* ---------- nicho: um por busca; palavras-chave = buscas no YouTube do tema ---------- */
// nichos prontos: viram tema (discover.json) no 1º clique
// keywords = filtro de assunto (palavra inteira, sem acento/caixa, no título/tags/descrição); profile = perfil do /shorts
const PRESETS = [
  {name: 'Tecnologia', product_goal: 30, filter: 'tech', queries: ['inteligência artificial podcast', 'mercado de tecnologia', 'celular lançamento review', 'curiosidades tecnologia', 'podcast tecnologia']},
  {name: 'Curiosidades', product_goal: 15, queries: ['curiosidades podcast', 'fatos curiosos', 'você sabia curiosidades', 'mistérios não resolvidos', 'curiosidades do mundo'],
    keywords: ['curiosidade', 'curiosidades', 'curioso', 'curiosos', 'misterio', 'misterios', 'voce sabia', 'fatos', 'estranho', 'bizarro', 'inexplicavel', 'segredo', 'segredos', 'enigma'],
    hashtags: '#curiosidades #vocesabia #fatos',
    profile: 'Público: geral, 18–45, quer ser surpreendido em poucos segundos.\nTom: "você sabia?", fato concreto logo na 1ª frase, sem enrolação.\nVira corte: fato surpreendente com explicação curta, mistério com reviravolta, número absurdo, história pouco conhecida.\nEvitar: teoria da conspiração apresentada como fato, desinformação sobre saúde, trecho que depende de imagem que não aparece.\nProdutos: livros, kits e objetos citados (só quando aparecem na conversa).'},
  {name: 'Política', product_goal: 0, queries: ['política brasileira análise', 'debate político podcast', 'entrevista político', 'notícias política hoje'],
    keywords: ['politica', 'politico', 'politicos', 'governo', 'presidente', 'congresso', 'senado', 'camara', 'deputado', 'deputados', 'senador', 'eleicao', 'eleicoes', 'stf', 'ministro', 'lula', 'bolsonaro', 'esquerda', 'direita'],
    hashtags: '#politica #brasil #noticias',
    profile: 'Público: adultos que acompanham notícia, de todos os lados.\nTom: fala forte e clara com contexto suficiente para entender sozinha; título descreve o que foi dito, sem tomar partido.\nVira corte: argumento bem formulado, embate direto em debate, revelação de bastidor, explicação simples de tema complexo (orçamento, lei, eleição).\nEvitar: frase tirada de contexto que muda o sentido, ataque pessoal sem argumento, acusação sem prova, desinformação.\nProdutos: quase nunca; livros só quando citados.'},
  {name: 'Esportes', product_goal: 25, queries: ['futebol podcast', 'resenha futebol', 'entrevista jogador', 'bastidores do futebol', 'mesa redonda futebol'],
    keywords: ['futebol', 'gol', 'gols', 'jogador', 'jogadores', 'time', 'clube', 'campeonato', 'brasileirao', 'libertadores', 'copa', 'selecao', 'tecnico', 'treinador', 'esporte', 'esportes', 'nba', 'ufc', 'f1', 'flamengo', 'corinthians', 'palmeiras', 'sao paulo'],
    hashtags: '#futebol #esporte #resenha',
    profile: 'Público: torcedores de 16–45, gostam de resenha e bastidor.\nTom: resenha, opinião forte, história contada por quem viveu.\nVira corte: história de vestiário, polêmica de arbitragem, previsão ousada, ex-jogador contando bastidor, comparação de craques.\nEvitar: depender de imagem de jogo (direitos de transmissão), xingamento a torcida, trecho que precisa ver o lance.\nProdutos: chuteiras, camisas, suplementos, equipamentos citados.'},
  {name: 'Ciência', product_goal: 15, queries: ['ciência podcast', 'astronomia universo', 'descobertas científicas', 'espaço nasa'],
    keywords: ['ciencia', 'cientifico', 'cientifica', 'cientistas', 'universo', 'espaco', 'astronomia', 'nasa', 'planeta', 'planetas', 'estrela', 'galaxia', 'buraco negro', 'fisica', 'biologia', 'evolucao', 'descoberta', 'pesquisa'],
    hashtags: '#ciencia #universo #astronomia',
    profile: 'Público: curiosos de 16–50 sem formação científica.\nTom: deslumbramento com rigor; números e escalas concretas; analogias do dia a dia.\nVira corte: descoberta recente explicada simples, escala absurda do universo, mito científico desmentido, pergunta que todo mundo já fez.\nEvitar: jargão sem explicação, afirmação exagerada sem base, trecho que depende de gráfico.\nProdutos: telescópios, livros de divulgação, kits de experimento (quando citados).'},
  {name: 'Finanças', product_goal: 15, queries: ['educação financeira podcast', 'como investir', 'renda extra', 'economia brasileira'],
    keywords: ['dinheiro', 'financas', 'financeira', 'financeiro', 'investir', 'investimento', 'investimentos', 'renda', 'salario', 'divida', 'dividas', 'economia', 'bolsa', 'acoes', 'tesouro', 'poupanca', 'aposentadoria', 'empreender', 'negocio'],
    hashtags: '#financas #dinheiro #educacaofinanceira',
    profile: 'Público: adultos 22–45 que querem organizar o dinheiro, sem jargão de mercado.\nTom: direto, números concretos em R$, nada de promessa de ficar rico.\nVira corte: erro comum com dinheiro, dica prática aplicável hoje, conta simples que assusta, história de quem quebrou ou virou o jogo.\nEvitar: recomendação de ativo específico, promessa de ganho, pirâmide/apostas, política partidária.\nProdutos: livros de finanças, planners, calculadoras (quando citados).'},
  {name: 'Saúde', product_goal: 30, queries: ['saúde podcast médico', 'nutrição emagrecimento', 'treino academia dicas', 'saúde mental podcast'],
    keywords: ['saude', 'medico', 'medica', 'doenca', 'nutricao', 'nutricionista', 'dieta', 'emagrecer', 'emagrecimento', 'treino', 'academia', 'musculacao', 'sono', 'ansiedade', 'depressao', 'saude mental', 'exercicio', 'alimentacao'],
    hashtags: '#saude #bemestar #dicasdesaude',
    profile: 'Público: adultos 20–55 querendo hábitos melhores.\nTom: especialista falando simples, prático, sem terrorismo.\nVira corte: mito desmentido por profissional, hábito simples com efeito concreto, sinal de alerta que pouca gente conhece, erro comum no treino ou na dieta.\nEvitar: promessa de cura, dose de remédio, recomendação fora do que o profissional disse, conselho perigoso tirado de contexto.\nProdutos: balanças, garrafas, acessórios de treino, livros (quando citados).'},
  {name: 'Histórias e crimes', product_goal: 5, queries: ['true crime podcast', 'casos reais', 'histórias inacreditáveis', 'história do brasil'],
    keywords: ['caso', 'casos', 'crime', 'crimes', 'true crime', 'assassinato', 'misterio', 'investigacao', 'policia', 'historia', 'historias', 'real', 'reais', 'sobrevivente', 'golpe', 'desaparecimento'],
    hashtags: '#truecrime #historiasreais #casosreais',
    profile: 'Público: adultos 18–45 que gostam de história bem contada.\nTom: narrativa com suspense; gancho de mistério na 1ª frase, revelação no fim.\nVira corte: virada do caso, detalhe macabro ou inacreditável, depoimento de quem viveu, história curta com começo-meio-fim.\nEvitar: expor vítimas de forma sensacionalista, detalhes gráficos de violência, acusar quem não foi condenado.\nProdutos: livros sobre o caso (quando citados).'},
  {name: 'Humor', product_goal: 5, queries: ['podcast humor', 'stand up comedy', 'entrevista engraçada'],
    keywords: ['humor', 'comedia', 'comediante', 'stand up', 'engracado', 'engracada', 'risada', 'piada', 'piadas', 'zoeira', 'resenha'],
    hashtags: '#humor #comedia #standup',
    profile: 'Público: geral, 16–40.\nTom: deixar a piada respirar; corte termina logo depois da risada, sem explicar.\nVira corte: piada com setup e punchline completos, história engraçada vivida, reação espontânea, improviso.\nEvitar: piada que depende de contexto anterior, humor que humilha grupos, trecho onde o riso é só da plateia sem a piada.\nProdutos: raramente; ingressos/livros quando citados.'},
  {name: 'Games', product_goal: 35, queries: ['games podcast', 'lançamento jogos', 'história dos games'],
    keywords: ['game', 'games', 'jogo', 'jogos', 'videogame', 'playstation', 'ps5', 'xbox', 'nintendo', 'switch', 'gamer', 'steam', 'console', 'gta', 'minecraft'],
    hashtags: '#games #gamer #videogame',
    profile: 'Público: jogadores de 14–35, casuais e fãs.\nTom: empolgado e opinativo, comparações, nostalgia.\nVira corte: bastidor de desenvolvimento, opinião polêmica sobre jogo famoso, curiosidade de jogo antigo, notícia de lançamento.\nEvitar: depender de gameplay na tela, spoiler sem aviso.\nProdutos: consoles, controles, headsets, jogos citados.'},
];
const normName = x => String(x || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim();
const curTheme = () => allThemes().find(t => t.id === (D.sel || [])[0]);
// manda o tema inteiro de volta (theme_save regrava nome/buscas/filtro/perfil/hashtags)
const themeBody = (t, over = {}) => ({id: t.id, name: t.name, queries: t.queries, keywords: t.keywords || [],
  tech_filter: t.filter === 'tech', profile: t.profile || '', hashtags: (t.hashtags || []).join(' '), product_goal: t.product_goal ?? null, ...over});

function renderThemes() {
  const d = D.data, ts = d.themes || [], busy = running(d.job), ids = ts.map(t => t.id);
  if (!D.sel) { const saved = store.get('shorts-niche', null); D.sel = saved ? [saved] : ts.filter(t => t.on).map(t => t.id).slice(0, 1); }
  D.sel = D.sel.filter(id => ids.includes(id)).slice(0, 1);
  if (!D.sel.length && ts.length) D.sel = [ts[0].id];
  const have = new Set(ts.map(t => normName(t.name)));
  const extra = PRESETS.filter(p => !have.has(normName(p.name)));
  const t = curTheme(), dis = busy ? ' disabled' : '';
  patch($('#dThemes'), `<select class="sel" id="dNiche" aria-label="Nicho da busca" title="Nicho da busca"${dis}>`
    + ts.map(x => `<option value="th:${esc(x.id)}"${t && x.id === t.id ? ' selected' : ''}>${esc(x.name)}</option>`).join('')
    + (extra.length ? '<optgroup label="Outros nichos">' + extra.map(p => `<option value="pre:${esc(p.name)}">${esc(p.name)}</option>`).join('') + '</optgroup>' : '')
    + '<option value="new">+ Criar nicho…</option></select>'
    + (t ? `<button class="kwbtn" id="dKwBtn" aria-expanded="${!!D.kwOpen}" aria-controls="dKw"${t.only_channels ? ' title="Desligadas: este nicho busca só nos seus canais"' : ''}>${t.queries.length} palavras-chave${t.only_channels ? ' (desligadas)' : ''}</button>`
      + `<button class="kwbtn" id="dChBtn" aria-expanded="${!!D.chOpen}" aria-controls="dCh" title="Canais que você escolheu: os vídeos recentes deles entram em toda busca deste nicho">${t.channels.length ? t.channels.length + (t.channels.length > 1 ? ' canais' : ' canal') : 'escolher canais'}${t.only_channels ? ' (só eles)' : ''}</button>` : ''));
  renderChans(t, d, dis);
  const kw = $('#dKw');
  kw.hidden = !t || !D.kwOpen;
  // vídeos do ranking que cada busca trouxe (só se a última busca incluiu este nicho)
  // qstats (discover.py novo): achou → básico → filtro → ranking; buscas antigas: conta pelo "via" dos cards
  let hits = null, qs = d.qstats || {};
  if (t && d.items.some(v => (v.themes || []).includes(t.id))) {
    hits = {};
    if (Object.keys(qs).length) for (const q of t.queries) hits[q] = qs[q] ? qs[q].ranked : 0;
    else for (const v of d.items) if ((v.via || '').startsWith('busca: ')) { const q = v.via.slice(7); hits[q] = (hits[q] || 0) + 1; }
  }
  const kwTitle = q => {
    const st = qs[q];
    if (st) return `Última busca: achou ${st.found} · ${st.eligible} recentes/longos/com views · filtro de assunto tirou ${st.eligible - st.on_topic} · ${st.ranked} no ranking`
      + (st.eligible >= 2 && st.eligible - st.on_topic >= st.eligible / 2 ? '\nO filtro barrou metade ou mais: a busca puxa outro assunto, ou faltam palavras no filtro (ajustes avançados).' : '');
    if (!hits) return 'Ainda não buscou com esta palavra-chave';
    return hits[q] ? `${hits[q]} ${hits[q] > 1 ? 'vídeos' : 'vídeo'} no ranking da última busca vieram daqui` : 'Nenhum vídeo do ranking da última busca veio daqui: candidata a sair';
  };
  const filtHeavy = q => { const st = qs[q]; return st && st.eligible >= 2 && st.eligible - st.on_topic >= st.eligible / 2; };
  kw.classList.toggle('off', !!(t && t.only_channels));
  if (t && D.kwOpen) kw.innerHTML = `<span class="lbl">${t.only_channels ? '<b>Desligadas:</b> este nicho está em "só meus canais" (troque em canais). ' : ''}Cada palavra-chave vira uma busca no YouTube. Tire ou some termos para afunilar o nicho <b>${esc(t.name)}</b>.${hits ? ' O número = vídeos que ela pôs no ranking da última busca'
      + (t.queries.some(q => !hits[q]) ? '; apagada = não trouxe nenhum (candidata a sair)' : '')
      + (t.queries.some(filtHeavy) ? '; ⚠ = o filtro de assunto barrou metade ou mais do que ela achou' : '') + '.' : ''}</span>`
    + t.queries.map((q, i) => `<span class="kw${hits && !hits[q] ? ' zero' : ''}${filtHeavy(q) ? ' filt' : ''}" title="${esc(kwTitle(q))}">${esc(q)}${hits ? `<i>${hits[q] || 0}${filtHeavy(q) ? ' ⚠' : ''}</i>` : ''}<button data-kwdel="${i}" title="Tirar" aria-label="Tirar ${esc(q)}"${dis}>×</button></span>`).join('')
    + `<input id="dKwIn" placeholder="+ adicionar (Enter)" maxlength="80"${dis}>`
    + '<button class="linkbtn" id="dThEdit">ajustes avançados</button>'
    + (() => { const sg = suggest(t, d.items); return sg.length ? `<div class="kwsug"><span class="lbl">Sugestões dos títulos em alta:</span>${sg.map(x => `<button data-kwadd="${esc(x)}" title="Adicionar como palavra-chave">+ ${esc(x)}</button>`).join('')}</div>` : ''; })();
  renderAuto();
  const inRun = [...new Set(d.items.flatMap(v => v.themes || []))];  // filtro de resultado: só se a busca tem mais de um tema
  const tf = $('#dTf');
  if (D.f.theme && !inRun.includes(D.f.theme)) D.f.theme = '';
  tf.hidden = inRun.length < 2;
  patch(tf, '<option value="">Todos os nichos</option>' + inRun.map(id => `<option value="${esc(id)}"${id === D.f.theme ? ' selected' : ''}>${esc(themeName(id))}</option>`).join(''));
}
// canais escolhidos a dedo: uploads recentes entram em toda busca do nicho; "só meus canais" desliga as buscas
function renderChans(t, d, dis) {
  const box = $('#dCh');
  box.hidden = !t || !D.chOpen;
  if (!t || !D.chOpen) return;
  const n = {};  // vídeos no ranking da última busca vindos de cada canal
  for (const v of d.items) if ((v.themes || []).includes(t.id)) n[normName(v.channel)] = (n[normName(v.channel)] || 0) + 1;
  const ran = d.items.some(v => (v.themes || []).includes(t.id));
  box.innerHTML = `<span class="lbl">Os vídeos recentes dos canais abaixo entram em toda busca do nicho <b>${esc(t.name)}</b> (o filtro de assunto do nicho continua valendo; o de formato não).${ran ? ' O número = vídeos do canal no ranking da última busca.' : ''}</span>`
    + `<div class="chrow"><span class="chmode" role="group" aria-label="De onde vêm os vídeos">`
    + `<button data-chmode="0" aria-pressed="${!t.only_channels}"${dis}>Buscas + meus canais</button>`
    + `<button data-chmode="1" aria-pressed="${!!t.only_channels}"${dis}>Só meus canais</button></span></div>`
    + (t.channels.length ? t.channels.map(c => `<span class="kw" title="${ran ? (n[normName(c)] || 0) + ' no ranking da última busca' : ''}">${esc(c)}${ran ? `<i>${n[normName(c)] || 0}</i>` : ''}<button data-chdel="${esc(c)}" title="Tirar do nicho" aria-label="Tirar ${esc(c)}"${dis}>×</button></span>`).join('')
      : '<span class="meta-sub">Nenhum canal ainda.</span>')
    + `<input class="wide" id="dChIn" placeholder="+ link do canal (youtube.com/@nome) e Enter" maxlength="200"${dis}>`;
}
async function addChannel(url, t, inp) {
  if (inp) inp.disabled = true;
  try {
    const r = await api('/api/channels/add', {url, theme: t.id});
    D.data.themes = r.themes; D.data.channels = r.channels;
    toast(`${r.name} entrou nos canais de ${t.name}`, {undo: () => api('/api/channels/remove', {name: r.name, theme: t.id}).then(x => { D.data.themes = x.themes; renderThemes(); toast(`${r.name} saiu`); }).catch(err => fail('Não deu', err))});
    renderThemes(); renderHome(); renderDisc(); return true;
  } catch (err) { fail('Não deu para adicionar o canal', err); if (inp) inp.disabled = false; return false; }
}
$('#dCh').addEventListener('click', async e => {
  const t = curTheme(); if (!t) return;
  const m = e.target.closest('[data-chmode]');
  if (m) {
    const only = m.dataset.chmode === '1';
    if (only === !!t.only_channels) return;
    if (only && !t.channels.length) return toast('Adicione pelo menos um canal antes');
    return saveTheme(themeBody(t, {only_channels: only}), only ? `${t.name}: agora busca só nos seus canais` : `${t.name}: buscas + seus canais`);
  }
  const del = e.target.closest('[data-chdel]'); if (!del) return;
  const name = del.dataset.chdel;
  if (t.only_channels && t.channels.length === 1) return toast('É o último canal: volte para "Buscas + meus canais" antes de tirar');
  try {
    const r = await api('/api/channels/remove', {name, theme: t.id});
    D.data.themes = r.themes; renderThemes(); renderHome();
    toast(`${name} saiu dos canais de ${t.name}`);
  } catch (err) { fail('Não deu', err); }
});
$('#dCh').addEventListener('keydown', async e => {
  if (e.target.id !== 'dChIn' || e.key !== 'Enter') return;
  const url = e.target.value.trim(), t = curTheme(); if (!url || !t) return;
  toast('Procurando o canal no YouTube…');
  if (await addChannel(url, t, e.target)) $('#dChIn').focus();
});

function pickNiche(id) {
  D.sel = [id]; store.set('shorts-niche', id); renderThemes();
  api('/api/themes/select', {id}).catch(() => {});  // vira o padrão do discover.py e da busca diária
}

// sugestões: pares de palavras que se repetem nos títulos em alta do nicho (≥ 2 vídeos), fora das buscas atuais
const STOP = new Set('a o as os um uma uns umas de da do das dos e é em no na nos nas por pra para com sem que se ao à aos às ou mas mais menos muito muita como quando onde quem qual porque por que isso isto esse essa este esta ele ela eles elas eu você voce vc nós nos meu minha seu sua já ja não nao sim tem ter foi ser são sao está esta vai vão vao até ate sobre entre todo toda todos tudo nada aqui ali lá la só so então entao pode podcast ep episódio episodio parte live ao vivo cortes corte react'.split(' '));
function suggest(t, items) {
  const have = normName(t.queries.join(' ')), chans = new Set(items.map(v => normName(v.channel)));
  const n = new Map();
  for (const v of items) {
    if (!(v.themes || []).includes(t.id)) continue;
    const w = (v.title || '').toLowerCase().replace(/[^\p{L}\s-]/gu, ' ').split(/\s+/).filter(x => x.length > 1);
    const seen = new Set();
    for (let i = 0; i + 1 < w.length; i++) {
      if (STOP.has(w[i]) || STOP.has(w[i + 1]) || w[i].length < 3 || w[i + 1].length < 3) continue;
      const bg = w[i] + ' ' + w[i + 1], nb = normName(bg);
      if (seen.has(nb) || have.includes(nb) || [...chans].some(c => c.includes(nb))) continue;
      seen.add(nb); n.set(bg, (n.get(bg) || 0) + 1);
    }
  }
  return [...n].filter(([, c]) => c >= 2).sort((a, b) => b[1] - a[1]).slice(0, 6).map(([bg]) => bg);
}

// busca diária (discover.json → "auto"): a galeria roda sozinha uma vez por dia
function renderAuto() {
  const a = (D.data && D.data.auto) || {on: false, hour: 8}, h = $('#dAutoH');
  $('#dAuto').checked = !!a.on; h.hidden = !a.on;
  if (!h.options.length) h.innerHTML = Array.from({length: 24}, (_, i) => `<option value="${i}">às ${i}h</option>`).join('');
  h.value = String(a.hour);
}
async function saveAuto(body) {
  try { D.data.auto = (await api('/api/discover/auto', body)).auto; renderAuto(); toast(D.data.auto.on ? `Busca diária ligada: todo dia a partir das ${D.data.auto.hour}h` : 'Busca diária desligada'); }
  catch (e) { fail('Não deu para salvar', e); renderAuto(); }
}
$('#dAuto').onchange = e => { if (e.target.checked) askNotify(); saveAuto({on: e.target.checked}); };
$('#dAutoH').onchange = e => saveAuto({hour: +e.target.value});

// busca nova (manual ou diária) com vídeo bem acima do normal do canal: avisa uma vez
function notifyHot(d) {
  const last = d.runs[0], seen = store.get('shorts-disc-seen', null);
  if (!last || last === seen || d.stamp !== last) return;
  store.set('shorts-disc-seen', last);
  if (!seen) return;  // primeira vez nesta máquina: só marca
  const hot = d.items.filter(v => (v.outlier || 0) >= 10 && !v.cuts && !v.hidden);
  if (hot.length) notify(`${hot.length} ${hot.length > 1 ? 'vídeos bombando' : 'vídeo bombando'} no Descobrir`, hot.slice(0, 2).map(v => `${v.title.slice(0, 50)} (${Math.round(v.outlier)}×)`).join(' · '), true);
}
async function saveTheme(body, msg) {
  try {
    const r = await api('/api/themes/save', body);
    D.data.themes = r.themes; if (msg) toast(msg);
    renderThemes(); renderHome(); return r;
  } catch (err) { fail('Não deu para salvar', err); }
}
$('#dThemes').addEventListener('change', async e => {
  if (e.target.id !== 'dNiche') return;
  const v = e.target.value;
  if (v.startsWith('th:')) return pickNiche(v.slice(3));
  if (v === 'new') { renderThemes(); openThemes(); return showThemeForm(null); }
  const p = PRESETS.find(x => x.name === v.slice(4));
  const r = p && await saveTheme({name: p.name, queries: p.queries, keywords: p.keywords || [], tech_filter: p.filter === 'tech', profile: p.profile || '', hashtags: p.hashtags || '', product_goal: p.product_goal}, `Nicho ${p.name} criado com ${p.queries.length} palavras-chave`);
  if (r) { D.kwOpen = true; pickNiche(r.id); } else renderThemes();
});
$('#dThemes').addEventListener('click', e => {
  if (e.target.closest('#dChBtn')) { D.chOpen = !D.chOpen; renderThemes(); if (D.chOpen) $('#dChIn').focus(); return; }
  if (!e.target.closest('#dKwBtn')) return;
  D.kwOpen = !D.kwOpen; renderThemes();
  if (D.kwOpen) $('#dKwIn').focus();
});
$('#dKw').addEventListener('click', async e => {
  if (e.target.closest('#dThEdit')) { openThemes(); return showThemeForm(curTheme()); }
  const add = e.target.closest('[data-kwadd]');
  if (add && curTheme()) return saveTheme(themeBody(curTheme(), {queries: [...curTheme().queries, add.dataset.kwadd]}), `"${add.dataset.kwadd}" virou palavra-chave`);
  const del = e.target.closest('[data-kwdel]'), t = curTheme(); if (!del || !t) return;
  if (t.queries.length === 1) return toast('Deixe pelo menos uma palavra-chave');
  const i = +del.dataset.kwdel, q = t.queries[i];
  if (await saveTheme(themeBody(t, {queries: t.queries.filter((_, j) => j !== i)})))
    toast(`"${q}" saiu das palavras-chave`, {undo: () => { const tt = curTheme(); if (!tt || tt.queries.includes(q)) return;
      const qs = [...tt.queries]; qs.splice(Math.min(i, qs.length), 0, q); saveTheme(themeBody(tt, {queries: qs}), `"${q}" voltou`); }});
});
$('#dKw').addEventListener('keydown', async e => {
  if (e.target.id !== 'dKwIn' || e.key !== 'Enter') return;
  const q = e.target.value.trim(), t = curTheme(); if (!q || !t) return;
  if (t.queries.some(x => normName(x) === normName(q))) { e.target.value = ''; return toast('Essa já está na lista'); }
  await saveTheme(themeBody(t, {queries: [...t.queries, q]}));
  $('#dKwIn').focus();
});
const saveF = () => store.set('shorts-disc-f', D.f);
$('#dTf').onchange = e => { D.f.theme = e.target.value; saveF(); renderDisc(); };

/* ---------- temas ---------- */
const TH = {edit: null};
function openThemes() { showThemeList(); if (!$('#themeDlg').open) $('#themeDlg').showModal(); }
function showThemeList() {
  const ts = allThemes();
  $('#thTitle').textContent = 'Nichos'; $('#thList').hidden = false; $('#thForm').hidden = true;
  $('#thItems').innerHTML = ts.map(t => `<li><div class="info"><b>${esc(t.name)}</b><span>${t.queries.length} buscas · ${t.keywords.length ? 'filtro: ' + esc(t.keywords.slice(0, 4).join(', ')) + (t.keywords.length > 4 ? '…' : '') : t.filter === 'tech' ? 'filtro embutido de tecnologia' : 'sem filtro'}${t.channels.length ? ' · ' + t.channels.length + ' canais' : ''} · ${t.profile ? 'com perfil' : 'perfil padrão'}</span></div>
    <button class="btn ghost sm" data-te="${esc(t.id)}">Editar</button>${ts.length > 1 ? `<button class="linkbtn" data-td="${esc(t.id)}">apagar</button>` : ''}</li>`).join('');
}
function showThemeForm(t) {
  TH.edit = t ? t.id : null;
  $('#thTitle').textContent = t ? 'Editar nicho' : 'Novo nicho';
  $('#thList').hidden = true; $('#thForm').hidden = false;
  $('#thName').value = t ? t.name : '';
  $('#thQ').value = t ? t.queries.join('\n') : '';
  $('#thK').value = t ? t.keywords.join(', ') : '';
  $('#thTech').checked = !!(t && t.filter === 'tech');
  $('#thP').value = (t && t.profile) || '';
  $('#thH').value = ((t && t.hashtags) || []).join(' ');
  $('#thG').value = t && t.product_goal != null ? t.product_goal : '';
  const own = new Set(t ? t.channels : []), chs = (D.data && D.data.channels) || [];
  $('#thCh').innerHTML = chs.length ? chs.map(n => `<label><input type="checkbox" value="${esc(n)}"${own.has(n) ? ' checked' : ''}> ${esc(n)}</label>`).join('')
    : '<span class="meta-sub">Nenhum canal com endereço em discover.json.</span>';
  $('#thName').focus();
  TH.snap = formSnap();
}
// mudanças não salvas no nicho: Esc/Voltar perguntam antes de jogar fora
const formSnap = () => [...$('#thForm').querySelectorAll('input,textarea')].map(i => i.type === 'checkbox' ? i.checked : i.value).join('\u0001');
const formDirty = () => !$('#thForm').hidden && TH.snap != null && formSnap() !== TH.snap;
async function leaveForm(then) {
  if (formDirty() && !(await confirmBox({title: 'Descartar as mudanças do nicho?', body: 'O que foi alterado neste formulário não foi salvo.', ok: 'Descartar'}))) return;
  TH.snap = null; then();
}
$('#thNew').onclick = () => showThemeForm(null);
$('#thBack').onclick = () => leaveForm(showThemeList);
// Esc com mudança não salva: o Chrome nem sempre deixa cancelar o fechamento (sem interação recente).
// Então deixa fechar e, se ficou algo por salvar, reabre na hora e pergunta (os campos continuam preenchidos).
$('#themeDlg').addEventListener('cancel', e => { if (formDirty() && e.cancelable) { e.preventDefault(); leaveForm(() => $('#themeDlg').close()); } });
$('#themeDlg').addEventListener('close', () => {
  if (!formDirty()) return;
  setTimeout(() => { $('#themeDlg').showModal(); leaveForm(() => $('#themeDlg').close()); });
});
$('#thItems').addEventListener('click', async e => {
  const ed = e.target.closest('[data-te]'), del = e.target.closest('[data-td]'), ts = allThemes();
  if (ed) return showThemeForm(ts.find(t => t.id === ed.dataset.te));
  if (del) {
    const t = ts.find(x => x.id === del.dataset.td);
    $('#themeDlg').close();
    const ok = await confirmBox({title: `Apagar o tema ${t.name}?`, body: 'As buscas deste tema saem do discover.json. Buscas já feitas continuam na lista.', ok: 'Apagar'});
    if (ok) { try { D.data.themes = (await api('/api/themes/delete', {id: t.id})).themes; toast('Tema apagado'); renderThemes(); renderHome(); } catch (err) { fail('Não deu para apagar', err); } }
    openThemes();
  }
});
$('#thForm').onsubmit = async e => {
  e.preventDefault();
  const body = {id: TH.edit, name: $('#thName').value.trim(),
    queries: $('#thQ').value.split('\n').map(x => x.trim()).filter(Boolean),
    keywords: $('#thK').value.split(',').map(x => x.trim()).filter(Boolean),
    tech_filter: $('#thTech').checked, profile: $('#thP').value, hashtags: $('#thH').value,
    product_goal: $('#thG').value === '' ? null : +$('#thG').value,
    channels: [...$('#thCh').querySelectorAll('input:checked')].map(i => i.value)};
  try {
    const r = await api('/api/themes/save', body);
    D.data.themes = r.themes; TH.snap = null;
    toast(TH.edit ? 'Nicho salvo' : 'Nicho criado');
    renderHome(); if (TH.edit) { renderThemes(); showThemeList(); } else { pickNiche(r.id); $('#themeDlg').close(); }
  } catch (err) { fail('Não deu para salvar', err); }
};

/* ---------- estado de preparo/geração no card ---------- */
const steps3 = (names, cur) => `<div class="steps3">${names.map((n, i) => `<span class="${i < cur ? 'done' : i === cur ? 'on' : ''}">${i < cur ? '✓ ' : ''}${n}</span>`).join('<span>›</span>')}</div>`;
function shortsState(v, j) {
  if (j.status === 'queued') return '<div class="vstate">Na fila para gerar cortes (espera a GPU)…</div>';
  if (j.status === 'running') {
    const pr = j.progress || {};
    return `<div class="vstate"><div class="ph"><span>${esc(pr.label || 'Claude começando…')}</span><span>${j.started ? 'há ' + fmtLen(Date.now() / 1000 - j.started) : ''}</span></div>
      <div class="prog indet"><i></i></div>${steps3(pr.steps || [], pr.stage || 0)}</div>`;
  }
  if (j.status === 'waiting') return `<div class="vstate err">Limite de uso do Claude atingido. Gera sozinho às ${hhmm(j.retry_at)}. <button class="linkbtn" data-va="retry" data-m="retry">tentar agora</button></div>`;
  if (j.status === 'error') return '<div class="vstate err">A geração de cortes falhou. <button class="linkbtn" data-va="log" data-m="log">ver log</button></div>';
  if (j.status === 'cancelled') return '<div class="vstate">Geração de cortes cancelada</div>';
  if (j.status === 'ok' && !v.cuts) return '<div class="vstate">O Claude terminou sem cortes bons neste vídeo. <button class="linkbtn" data-va="report" data-m="report">ver por quê</button></div>';
  return null;
}
export function vstate(v) {
  const j = v.job;
  if (j && j.kind === 'shorts') { const s = shortsState(v, j); if (s) return s; }
  if (j && j.status === 'queued') return '<div class="vstate">Na fila para preparar…</div>';
  if (j && j.status === 'waiting') return `<div class="vstate err">Bloqueado pelo YouTube. Nova tentativa às ${hhmm(j.retry_at)} (${j.attempt + 1}/${j.max_tries}). <button class="linkbtn" data-va="retry">tentar agora</button> · <button class="linkbtn" data-va="ckhelp">configurar login</button></div>`;
  if (j && j.status === 'running') {
    const pr = j.progress;
    if (!pr) return `<div class="vstate">${esc(j.lines[0] || 'Preparando…')}<div class="prog indet"><i></i></div></div>`;
    const cur = pr.phase === 'transcribe' || pr.phase === 'model' ? 1 : 0;
    return `<div class="vstate"><div class="ph"><span>${esc(pr.label)}${pr.phase === 'merge' || pr.phase === 'model' ? '…' : ` <b>${pr.pct}%</b>`}</span><span>${pr.left ? `faltam ${esc(pr.left)}` : ''}</span></div>
      <div class="prog"><i style="width:${pr.overall}%"></i></div>${steps3(['baixar', 'transcrever', 'cortar no /shorts'], cur)}</div>`;
  }
  if (v.cuts) return `<div class="vstate ok">${v.cuts} ${v.cuts > 1 ? 'cortes feitos' : 'corte feito'}</div>`;
  if (v.prepared) return '<div class="vstate ok">Baixado e transcrito: pronto para cortar</div>';
  if (j && j.status === 'error' && j.bot) return '<div class="vstate err">O YouTube pediu login (checagem anti-robô). <button class="linkbtn" data-va="ckhelp">como resolver</button> · <button class="linkbtn" data-va="log">log</button></div>';
  if (j && j.status === 'error') return '<div class="vstate err">O preparo falhou. <button class="linkbtn" data-va="log">ver log</button></div>';
  if (j && j.status === 'cancelled') return '<div class="vstate">Preparo cancelado</div>';
  if (v.started) return '<div class="vstate">Download começado (incompleto)</div>';
  return '';
}

function card(v, rank) {
  const out = v.outlier || 0, prep = running(v.job), perm = v.permission || '?';
  const p3 = ['sim', '?', 'nao'].map(p => `<button data-va="perm" data-p="${p}" aria-pressed="${perm === p}" title="${p === 'sim' ? 'Canal autoriza cortes' : p === 'nao' ? 'Canal não autoriza cortes' : 'Permissão não confirmada'}">${p === 'nao' ? 'não' : p}</button>`).join('');
  return `<article class="vcard${v.hidden || perm === 'nao' ? ' dim' : ''}" data-id="${esc(v.id)}">
    <a class="vthumb" href="${esc(v.url || ytUrl(v.id))}" target="_blank" rel="noopener" tabindex="-1">
      <img src="https://i.ytimg.com/vi/${encodeURIComponent(v.id)}/mqdefault.jpg" alt="" loading="lazy">
      <span class="rk">${nn(rank)}</span><span class="du">${fmtLen(v.duration)}</span>
      ${out >= 3 ? `<span class="hot">${Math.round(out)}× o normal</span>` : ''}
    </a>
    <div class="vbody">
      <a class="t" href="${esc(v.url || ytUrl(v.id))}" target="_blank" rel="noopener" title="${esc(v.title)}">${esc(v.title)}</a>
      <div class="ch"><span>${esc(v.channel)} · ${fmtAge(v.age_days || 0)}</span><span class="permw"><small>autoriza cortes?</small><span class="perm3" role="group" aria-label="O canal autoriza cortes?">${p3}</span></span></div>
      <div class="stats">
        <div><b>${fmtN(v.views)}</b><span>views</span></div>
        ${v.vel_measured ? `<div title="Views por dia medidas desde a busca anterior (média desde a publicação: ${fmtN(v.heat)}/dia)"><b>${fmtN(v.vel)}</b><span>/dia agora</span></div>`
          : `<div title="Média desde a publicação; o ritmo de agora aparece a partir da próxima busca"><b>${fmtN(v.heat)}</b><span>/dia</span></div>`}
        <div class="${out >= 3 ? 'up' : ''}" title="Views deste vídeo comparadas com um vídeo típico do canal (corrigido pela idade)"><b>${out ? (out >= 10 ? Math.round(out) : out.toLocaleString('pt-BR', {maximumFractionDigits: 1})) + '×' : '–'}</b><span>vs. normal do canal</span></div>
      </div>
      <div class="tags">${multiTheme() ? (v.vtheme ? `<span class="tag theme" title="Cortes deste vídeo seguem o perfil deste tema">para: ${esc(themeName(v.vtheme))}</span>`
        : (v.themes || []).map(t => `<span class="tag theme">${esc(themeName(t))}</span>`).join('')) : ''}${v.trend != null && v.trend >= 1 ? '<span class="tag up" title="Ganhando views mais rápido agora do que na média: ainda subindo">subindo</span>' : v.trend != null && v.trend <= 0.25 ? '<span class="tag via" title="Ritmo de agora bem abaixo da média: o pico já passou">esfriando</span>' : ''}${v.wave ? `<span class="tag up" title="Assunto aparecendo em ${v.wave.channels} canais ao mesmo tempo: está em onda">onda: ${esc(v.wave.term)} · ${v.wave.channels} canais</span>` : ''}${(v.from_cuts || []).length ? `<span class="tag up" title="Canais de cortes já estão tirando views deste episódio (demanda provada): ${esc(v.from_cuts.map(c => `${c.channel}: ${fmtN(c.views)} views`).join(' · '))}">${v.from_cuts.length > 1 ? v.from_cuts.length + ' cortes' : 'corte'} já rodando</span>` : ''}${v.dev ? '<span class="tag via" title="Voltado para quem programa: perde posição no ranking">público dev</span>' : ''}${(v.product_hits || []).slice(0, 4).map(h => `<span class="tag">produto: ${esc(h)}</span>`).join('')}${v.via ? `<span class="tag via">${esc(v.via)}</span>` : ''}</div>
      ${vstate(v)}
      <div class="vacts">
        ${prep ? `<button class="btn ghost sm" data-va="cancel">${v.job.kind === 'shorts' ? 'Cancelar geração' : 'Cancelar preparo'}</button><button class="linkbtn" data-va="log">ver log</button>`
          : v.cuts ? '<button class="btn ghost" data-va="see">Ver cortes</button>'
          : v.prepared ? '<button class="btn" data-va="gen" title="O Claude lê a transcrição, escolhe os melhores momentos e renderiza (uns 10–20 min)">Gerar cortes</button>'
          : `<button class="btn" data-va="prepcut" title="Baixa, transcreve e o Claude escolhe e renderiza os cortes sozinho">Preparar e cortar</button><button class="btn ghost" data-va="prep" title="Só baixa e transcreve (qualidade: caixa 720p lá em cima)">Só preparar</button>`}
      </div>
      <div class="vmore">${prep ? '' : '<button class="linkbtn" data-va="cmd" title="Copia o comando para colar no Claude Code">Copiar /shorts</button>'}
        <button class="linkbtn" data-va="hide">${v.hidden ? 'Restaurar' : 'Descartar'}</button>
        ${(curTheme() && !curTheme().channels.some(c => normName(c) === normName(v.channel))) ? `<button class="linkbtn" data-va="addch" title="Os próximos vídeos de ${esc(v.channel)} entram em toda busca do nicho ${esc(curTheme().name)}">+ meus canais</button>` : ''}
        <button class="linkbtn" data-va="block" title="Nunca mais mostrar vídeos de ${esc(v.channel)} no Descobrir">Bloquear canal</button></div>
    </div>
  </article>`;
}

$('#dGrid').addEventListener('click', async e => {
  const b = e.target.closest('[data-va]'); if (!b) return;
  const id = b.closest('.vcard').dataset.id, v = D.data.items.find(x => x.id === id); if (!v) return;
  const a = b.dataset.va;
  try {
    if (a === 'prep' || a === 'prepcut' || a === 'gen') {
      if (v.permission === 'nao' && !(await confirmBox({title: 'Canal não autoriza cortes', body: `${v.channel} está marcado como "não autoriza". Continuar mesmo assim?`, ok: 'Continuar'}))) return;
      askNotify();
      const theme = pickTheme(v);
      if (a === 'gen') { await api('/api/shorts/run', {id, theme}); toast('O Claude está escolhendo os cortes. Aviso quando acabar.'); }
      else {
        await api('/api/prepare', {id, title: v.title, max_height: Q720() ? 720 : null, then_shorts: a === 'prepcut', theme});
        toast(a === 'prepcut' ? 'Preparando; depois o Claude gera os cortes' : `Preparo${Q720() ? ' em 720p' : ''} iniciado`);
      }
      kickPoll();
    } else if (a === 'cancel') { if (v.job) await api('/api/jobs/cancel', {key: v.job.key}); }
    else if (a === 'report') return openReport(id, v.title);
    else if (a === 'cmd') return copy('/shorts ' + ytUrl(id), 'Comando copiado: cole no Claude Code');
    else if (a === 'hide') {
      const was = !!v.hidden;
      await api('/api/discover/hide', {id, hidden: !was});
      toast(was ? 'Vídeo restaurado' : 'Vídeo descartado', was ? {} : {undo: () => api('/api/discover/hide', {id, hidden: false}).then(() => { toast('Vídeo restaurado'); loadDisc(); }).catch(err => fail('Não deu para restaurar', err))});
    }
    else if (a === 'perm') { await api('/api/permission', {channel: v.channel, permission: b.dataset.p, url: v.channel_url}); toast(`Permissão de ${v.channel}: ${b.dataset.p === 'nao' ? 'não' : b.dataset.p}`); }
    else if (a === 'log') return openLog(v.job ? v.job.key : 'prepare:' + id, v.title);
    else if (a === 'ckhelp') return $('#ckDlg').showModal();
    else if (a === 'block') {
      const n = D.data.items.filter(x => x.channel === v.channel).length;
      if (!(await confirmBox({title: `Bloquear ${v.channel}?`, body: `${n} ${n > 1 ? 'vídeos somem' : 'vídeo some'} desta lista e as próximas buscas ignoram o canal. Dá para desbloquear em "Canais bloqueados".`, ok: 'Bloquear canal'}))) return;
      await api('/api/block', {channel: v.channel, url: v.channel_url, channel_id: v.channel_id}); toast(`${v.channel} bloqueado`);
    }
    else if (a === 'addch') { const t = curTheme(); if (t && v.channel_url) await addChannel(v.channel_url, t); else toast('Canal sem endereço nesta busca'); }
    else if (a === 'retry') { await api('/api/jobs/retry', {key: v.job ? v.job.key : 'prepare:' + id}); toast('Tentando de novo'); }
    else if (a === 'see') return openSource(id);
  } catch (err) { return fail('Não deu', err); }
  loadDisc();
});
$$('.chip[data-df]').forEach(b => b.onclick = () => { D.f[b.dataset.df] = !D.f[b.dataset.df]; saveF(); renderDisc(); });
const clearF = () => { D.f = {hideCut: false, onlyOk: false, product: false, showHidden: false, theme: ''}; saveF(); renderDisc(); };
$('#dGrid').addEventListener('click', e => { if (e.target.closest('#dClearF')) clearF(); });
$('#dFcount').addEventListener('click', e => { if (e.target.closest('[data-clearf]')) clearF(); });
$('#dRun').onchange = e => { D.keepRun = e.target.value !== D.data.runs[0]; loadDisc(e.target.value); };
$('#dRunBtn').onclick = async () => {
  try { await api('/api/discover/run', {days: +$('#dDays').value, themes: D.sel}); D.keepRun = false; toast('Buscando vídeos em alta: leva uns minutos'); }
  catch (e) { return fail('Não deu para buscar', e); }
  loadDisc(); kickPoll();
};
$('#dCancel').onclick = async () => { try { await api('/api/jobs/cancel', {key: 'discover'}); } catch (e) { fail('Não deu para cancelar', e); } loadDisc(); };
$('#dLog').onclick = () => openLog('discover', 'Busca de vídeos em alta');
$('#dCk').onclick = () => $('#ckDlg').showModal();
function renderBlocked() {
  const bl = (D.data && D.data.blocked) || [];
  $('#blList').innerHTML = bl.length ? bl.map(n => `<li><div class="info"><b>${esc(n)}</b></div><button class="btn ghost sm" data-unblock="${esc(n)}">Desbloquear</button></li>`).join('')
    : '<li><div class="info"><span>Nenhum canal bloqueado.</span></div></li>';
}
$('#dBlocked').onclick = () => { renderBlocked(); $('#blDlg').showModal(); };
$('#blList').addEventListener('click', async e => {
  const b = e.target.closest('[data-unblock]'); if (!b) return;
  try { await api('/api/block', {channel: b.dataset.unblock, blocked: false}); toast(`${b.dataset.unblock} desbloqueado`); }
  catch (err) { return fail('Não deu para desbloquear', err); }
  await loadDisc(); renderBlocked();
});
