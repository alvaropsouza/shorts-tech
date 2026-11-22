// Ponto de entrada da galeria. Cada módulo liga seus próprios eventos ao ser importado; aqui só a partida.
import './keys.js';
import {$, store, toast} from './util.js';
import './trash.js';
import {load} from './desk.js';
import {route} from './nav.js';
import {loadProfiles} from './profile.js';
import {pollVersion} from './tasks.js';

loadProfiles().then(() => load()).then(() => route(false));
pollVersion();

// tema: automático (segue o sistema) → escuro → claro
const THEMES = {auto: 'automático (segue o sistema)', dark: 'escuro', light: 'claro'};
function applyTheme(t) {
  if (t === 'auto') delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = t;
  $('#themeBtn').title = 'Tema: ' + THEMES[t] + ' (clique para trocar)';
  $('#themeBtn').setAttribute('aria-label', 'Tema da tela: ' + THEMES[t]);
  $('#themeBtn').innerHTML = `<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true">${ICONS[t]}</svg>`;
}
// ícone mostra o modo atual: meio cheio = automático, lua = escuro, sol = claro
const ICONS = {
  auto: '<circle cx="12" cy="12" r="8" fill="none" stroke="currentColor" stroke-width="2"/><path d="M12 4a8 8 0 0 1 0 16z" fill="currentColor"/>',
  dark: '<path d="M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z" fill="currentColor"/>',
  light: '<circle cx="12" cy="12" r="4" fill="currentColor"/><g stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 2v2M12 20v2M2 12h2M20 12h2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></g>',
};
let theme = store.get('shorts-theme', 'auto');
if (!THEMES[theme]) theme = 'auto';
applyTheme(theme);
$('#themeBtn').onclick = () => {
  theme = {auto: 'dark', dark: 'light', light: 'auto'}[theme];
  store.set('shorts-theme', theme); applyTheme(theme); toast('Tema ' + THEMES[theme]);
};
