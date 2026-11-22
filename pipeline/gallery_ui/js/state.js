// Estado compartilhado entre as telas. Só dados e consultas puras; quem desenha fica nos módulos de tela.
import {store, esc} from './util.js';

export const TITLE_MAX = 60;
export const STATE_LABEL = {revisar: 'A revisar', aprovado: 'Aprovado', publicado: 'Publicado'};

// S: cortes (GET /api/shorts). data = fontes com .clips; list = todos os cortes com .source
export const S = {data: [], list: [], cur: null, filter: '', q: '', src: null, tab: store.get('shorts-tab', 'pub')};
// D: descobrir (GET /api/discover) + filtros salvos
export const D = {data: null, f: {hideCut: false, onlyOk: false, product: false, showHidden: false, theme: '', ...store.get('shorts-disc-f', {})},
  timer: null, sel: null, keepRun: false};
export const UI = {view: 'home'};

export const keyOf = c => `${c.source.id}/${c.id}`;
export const find = k => S.list.find(c => keyOf(c) === k);
export const srcOf = id => S.data.find(s => s.id === id);
export const musicName = m => String(m || '').replace(/_/g, ' ');
export const fullDesc = c => c.description + (c.hashtags.length ? '\n\n' + c.hashtags.join(' ') : '');
export const oldAudio = s => s.clips.filter(c => c.old_audio).length;

export function warnings(c) {
  const w = [...(c.qa || [])];
  if (c.title.length > TITLE_MAX) w.push(`Título com ${c.title.length} caracteres (o YouTube corta acima de ${TITLE_MAX})`);
  if (c.music && !/m[úu]sica:/i.test(c.description)) w.push('Falta o crédito da música na descrição');
  return w;
}

export function matches(c) {
  if (S.src && c.source.id !== S.src) return false;
  if (S.filter === 'aviso' ? !warnings(c).length : S.filter && c.status !== S.filter) return false;
  if (!S.q) return true;
  return (c.title + ' ' + c.description + ' ' + c.hashtags.join(' ') + ' ' + c.source.title).toLowerCase().includes(S.q);
}
export const visible = () => S.list.filter(matches);

export function setData(data) {
  S.data = data; S.list = [];
  for (const s of data) for (const c of s.clips) { c.source = s; S.list.push(c); }
}

// temas (vêm do /api/discover)
export const allThemes = () => (D.data && D.data.themes) || [];
export const multiTheme = () => allThemes().length > 1;
export const themeName = id => (allThemes().find(t => t.id === id) || {}).name || id;
// tema para o qual o vídeo será cortado: o já escolhido, o filtro ativo, ou o 1º tema que achou o vídeo
export const pickTheme = v => v.vtheme || v.theme || (D.f.theme && (v.themes || []).includes(D.f.theme) ? D.f.theme : (v.themes || [])[0]) || (allThemes()[0] || {}).id;
// mistura produto/conteúdo dos cortes já decididos (aprovados/publicados) contra a meta de cada nicho
// (product_goal; padrão 30). Com poucos cortes a % não diz nada: judged = false (não pinta de vermelho).
export const MIX_MIN = 5;
export const goalOf = s => { const t = allThemes().find(x => x.id === s.theme) || allThemes()[0]; return t && t.product_goal != null ? t.product_goal : 30; };
export function productMix(clips) {
  const go = clips.filter(c => c.status !== 'revisar'), np = go.filter(c => c.kind === 'produto').length;
  if (!go.length) return null;
  const pct = Math.round(np / go.length * 100), goal = Math.round(go.reduce((n, c) => n + goalOf(c.source), 0) / go.length);
  return {n: go.length, np, pct, goal, judged: go.length >= MIX_MIN, off: go.length >= MIX_MIN && Math.abs(pct - goal) > 10};
}
export const themeOpts =sel => allThemes().map(t => `<option value="${esc(t.id)}"${t.id === sel ? ' selected' : ''}>${esc(t.name)}</option>`).join('');

// passos da ficha feitos nesta máquina (conveniência local; o estado oficial fica no servidor)
const DONE = new Set(store.get('shorts-done', []));
export const isDone = (c, step) => DONE.has(keyOf(c) + ':' + step);
export function setDone(c, step) { DONE.add(keyOf(c) + ':' + step); store.set('shorts-done', [...DONE]); }

window.__mesa = {S, D, UI};  // depuração no console
