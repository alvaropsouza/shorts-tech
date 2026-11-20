// Ponto de entrada da galeria. Cada módulo liga seus próprios eventos ao ser importado; aqui só a partida.
import './keys.js';
import './trash.js';
import {load} from './desk.js';
import {route} from './nav.js';
import {pollVersion} from './tasks.js';

load().then(() => route(false));
pollVersion();
