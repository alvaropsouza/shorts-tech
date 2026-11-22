// Ponto de entrada da galeria. Cada módulo liga seus próprios eventos ao ser importado; aqui só a partida.
import './keys.js';
import {$, store, toast} from './util.js';
import './trash.js';
import {load} from './desk.js';
import {route} from './nav.js';
import {pollVersion} from './tasks.js';

load().then(() => route(false));
pollVersion();

// tema: automático (segue o sistema) → escuro → claro
const THEMES = {auto: 'automático (segue o sistema)', dark: 'escuro', light: 'claro'};
function applyTheme(t) {
  if (t === 'auto') delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = t;
  $('#themeBtn').title = 'Tema: ' + THEMES[t];
}
let theme = store.get('shorts-theme', 'auto');
if (!THEMES[theme]) theme = 'auto';
applyTheme(theme);
$('#themeBtn').onclick = () => {
  theme = {auto: 'dark', dark: 'light', light: 'auto'}[theme];
  store.set('shorts-theme', theme); applyTheme(theme); toast('Tema ' + THEMES[theme]);
};
