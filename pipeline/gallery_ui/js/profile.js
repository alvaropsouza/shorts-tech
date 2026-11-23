// Perfis: um por canal seu. Chip no topo troca o perfil ativo ("logado"); tudo na galeria segue ele
// (vídeos e cortes, Descobrir, canais, bloqueios, busca diária, perfil de corte do /shorts).
import {$, esc, api, toast, fail, confirmBox, showMenu} from './util.js';
import {S, D, P, setProfiles, curProf} from './state.js';
import {load} from './desk.js';
import {loadDisc} from './discover.js';
import {goHome} from './nav.js';

// modelos de perfil: preenchem o formulário de perfil novo
// keywords = filtro de assunto (palavra inteira, sem acento/caixa, no título/tags/descrição); profile = perfil do /shorts
export const PRESETS = [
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

// foto do canal (quando o link do canal foi informado) ou iniciais numa cor fixa por perfil
function hue(s) { let h = 0; for (const ch of String(s)) h = (h * 31 + ch.codePointAt(0)) % 360; return h; }
export function avatar(p, cls = 'av') {
  if (!p) return `<span class="${cls} none" aria-hidden="true">+</span>`;
  if (p.avatar) return `<img class="${cls}" src="${esc(p.avatar)}" alt="" referrerpolicy="no-referrer">`;
  const ini = p.name.split(/\s+/).filter(Boolean).slice(0, 2).map(w => w[0]).join('').toUpperCase();
  return `<span class="${cls}" style="--h:${hue(p.id)}" aria-hidden="true">${esc(ini)}</span>`;
}
export function renderProf() {
  const p = curProf(), b = $('#profBtn');
  b.innerHTML = p ? `${avatar(p)}<span class="pn">${esc(p.name)}</span><span class="caret" aria-hidden="true">▾</span>`
    : `${avatar(null)}<span class="pn">Criar perfil</span>`;
  b.setAttribute('aria-label', p ? `Perfil ativo: ${p.name}. Trocar ou editar` : 'Criar o primeiro perfil');
  document.title = document.title;  // título da aba já conta pendências (setTitle)
}
export async function loadProfiles() {
  try { setProfiles(await api('/api/profiles')); } catch (e) { return fail('Não deu para ler os perfis', e); }
  renderProf();
  if (!P.list.length) openProfForm(null, true);
}
// trocar de perfil = recarregar tudo com o filtro novo do servidor
async function reloadAll(msg) {
  D.data = null; D.keepRun = false; S.src = null;
  renderProf(); goHome();
  await load(); await loadDisc();
  if (msg) toast(msg);
}
export async function switchTo(id) {
  if (id === P.active) return;
  try { setProfiles(await api('/api/profiles/select', {id})); } catch (e) { return fail('Não deu para trocar de perfil', e); }
  reloadAll(`Perfil: ${curProf().name}`);
}
// salvar parte do perfil (só as chaves mandadas mudam no servidor)
export async function saveProf(body, msg) {
  try {
    const r = await api('/api/profiles/save', body);
    setProfiles(r); renderProf(); if (msg) toast(msg);
    return r;
  } catch (err) { fail('Não deu para salvar', err); return null; }
}

$('#profBtn').onclick = e => {
  if (!P.list.length) return openProfForm(null, true);
  const cur = curProf(), others = P.list.filter(p => p.id !== P.active);
  showMenu(e.currentTarget, `
    <div class="menuhead">${avatar(cur)}<span><b>${esc(cur.name)}</b><small>${cur.yt_name ? esc(cur.yt_name) : 'perfil ativo'}</small></span></div>
    ${others.length ? '<hr>' + others.map(p => `<button data-mi="sw:${esc(p.id)}" class="profitem">${avatar(p)}<span>${esc(p.name)}</span></button>`).join('') : ''}
    <hr>
    <button data-mi="edit">Editar perfil<small>busca, perfil de corte, hashtags</small></button>
    <button data-mi="new">+ Novo perfil<small>outro canal seu</small></button>
    <button data-mi="all">Gerenciar perfis</button>`, a => {
    if (a.startsWith('sw:')) switchTo(a.slice(3));
    else if (a === 'edit') openProfForm(curProf());
    else if (a === 'new') openProfForm(null);
    else if (a === 'all') { showList(); $('#themeDlg').showModal(); }
  });
};

/* ---------- lista e formulário (diálogo #themeDlg) ---------- */
const TH = {edit: null, snap: null};
function showList() {
  $('#thTitle').textContent = 'Perfis'; $('#thList').hidden = false; $('#thForm').hidden = true;
  $('#thItems').innerHTML = P.list.map(p => `<li><div class="info profrow">${avatar(p)}<span><b>${esc(p.name)}</b>${p.id === P.active ? ' <small class="tag">ativo</small>' : ''}<span>${p.only_channels ? 'só os canais escolhidos' : p.queries.length + ' palavras-chave'} · ${p.channels.length} canais · ${p.profile ? 'com perfil de corte' : 'perfil padrão'}</span></span></div>
    ${p.id !== P.active ? `<button class="btn ghost sm" data-ts="${esc(p.id)}">Usar</button>` : ''}<button class="btn ghost sm" data-te="${esc(p.id)}">Editar</button><button class="linkbtn" data-td="${esc(p.id)}">apagar</button></li>`).join('');
}
export function openProfForm(p, welcome = false) {
  TH.edit = p ? p.id : null;
  $('#thTitle').textContent = welcome ? 'Bem-vindo! Crie o perfil do seu canal' : p ? 'Editar perfil' : 'Novo perfil';
  $('#thIntro').hidden = !welcome;
  $('#thBack').hidden = welcome;
  $('#thList').hidden = true; $('#thForm').hidden = false;
  $('#thName').value = p ? p.name : '';
  $('#thYt').value = (p && p.yt_url) || '';
  $('#thTpl').hidden = $('#thTplL').hidden = !!p;
  $('#thTpl').innerHTML = '<option value="">Em branco</option>' + PRESETS.map((x, i) => `<option value="${i}">${esc(x.name)}</option>`).join('');
  fillSearch(p || {});
  if (!$('#themeDlg').open) $('#themeDlg').showModal();
  $('#thName').focus();
  TH.snap = formSnap();
}
function fillSearch(t) {
  $('#thQ').value = (t.queries || []).join('\n');
  $('#thK').value = (t.keywords || []).join(', ');
  $('#thTech').checked = t.filter === 'tech';
  $('#thP').value = t.profile || '';
  $('#thH').value = Array.isArray(t.hashtags) ? t.hashtags.join(' ') : (t.hashtags || '');
  $('#thG').value = t.product_goal != null ? t.product_goal : '';
  if (t.id || !TH.edit) {  // modelo (preset) escolhido num perfil existente não apaga as cores dele
    $('#thC').value = t.cover_colors || '';
    const pal = (t.cover_palette || []).map(c => c.name).join(', ');
    $('#thCHint').textContent = pal ? `(vazio = cores da foto do canal: ${pal})` : '(vazio = cores tiradas da foto do canal, se tiver link)';
  }
}
$('#thTpl').onchange = e => {
  const x = PRESETS[+e.target.value];
  fillSearch(x || {});
  if (x && !$('#thName').value.trim()) $('#thName').value = x.name;
};
// mudanças não salvas: Esc/Voltar perguntam antes de jogar fora
const formSnap = () => [...$('#thForm').querySelectorAll('input,textarea,select')].map(i => i.type === 'checkbox' ? i.checked : i.value).join('\u0001');
const formDirty = () => !$('#thForm').hidden && TH.snap != null && formSnap() !== TH.snap;
async function leaveForm(then) {
  if (formDirty() && !(await confirmBox({title: 'Descartar as mudanças do perfil?', body: 'O que foi alterado neste formulário não foi salvo.', ok: 'Descartar'}))) return;
  TH.snap = null; then();
}
$('#thNew').onclick = () => openProfForm(null);
$('#thBack').onclick = () => leaveForm(showList);
// Esc com mudança não salva: o Chrome nem sempre deixa cancelar o fechamento (sem interação recente).
// Então deixa fechar e, se ficou algo por salvar, reabre na hora e pergunta (os campos continuam preenchidos).
$('#themeDlg').addEventListener('cancel', e => { if (formDirty() && e.cancelable) { e.preventDefault(); leaveForm(() => $('#themeDlg').close()); } });
$('#themeDlg').addEventListener('close', () => {
  if (!formDirty()) return;
  setTimeout(() => { $('#themeDlg').showModal(); leaveForm(() => $('#themeDlg').close()); });
});
$('#thItems').addEventListener('click', async e => {
  const ed = e.target.closest('[data-te]'), del = e.target.closest('[data-td]'), sw = e.target.closest('[data-ts]');
  if (sw) { $('#themeDlg').close(); return switchTo(sw.dataset.ts); }
  if (ed) return openProfForm(P.list.find(p => p.id === ed.dataset.te));
  if (!del) return;
  const p = P.list.find(x => x.id === del.dataset.td), dest = P.list.find(x => x.id !== p.id);
  $('#themeDlg').close();
  const ok = await confirmBox({title: `Apagar o perfil ${p.name}?`,
    body: (dest ? `Os vídeos e cortes dele passam para o perfil ${dest.name}.` : 'Os vídeos e cortes dele ficam sem perfil.')
      + ' A busca, os canais e os bloqueios dele somem (buscas já feitas continuam no disco).', ok: 'Apagar perfil'});
  if (!ok) return;
  const wasActive = p.id === P.active;
  try { const r = await api('/api/profiles/delete', {id: p.id, move_to: dest ? dest.id : null}); setProfiles(r); }
  catch (err) { return fail('Não deu para apagar', err); }
  if (!P.list.length) { renderProf(); return openProfForm(null, true); }
  await reloadAll(`Perfil ${p.name} apagado` + (wasActive ? ` · agora em ${curProf().name}` : ''));
  showList(); $('#themeDlg').showModal();
});
$('#thForm').onsubmit = async e => {
  e.preventDefault();
  const isNew = !TH.edit;
  const body = {id: TH.edit, name: $('#thName').value.trim(), yt_url: $('#thYt').value.trim(),
    queries: $('#thQ').value.split('\n').map(x => x.trim()).filter(Boolean),
    keywords: $('#thK').value.split(',').map(x => x.trim()).filter(Boolean),
    tech_filter: $('#thTech').checked, profile: $('#thP').value, hashtags: $('#thH').value,
    product_goal: $('#thG').value === '' ? null : +$('#thG').value, cover_colors: $('#thC').value.trim()};
  $('#thSave').disabled = true;
  const r = await saveProf(body);
  $('#thSave').disabled = false;
  if (!r) return;
  TH.snap = null; $('#themeDlg').close();
  if (isNew) return reloadAll(`Perfil ${body.name} criado` + (r.adopted ? ` · ${r.adopted} vídeos que já existiam entraram nele` : ''));
  toast('Perfil salvo'); loadDisc();
};
