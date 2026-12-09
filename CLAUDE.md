# shorts-tech

Gera Shorts 9:16 prontos a partir de vídeos do YouTube. Claude (via skill `/shorts`) é o editor:
escolhe momentos e escreve títulos; scripts Python locais fazem download, transcrição, enquadramento e render.

- Fluxo completo e critérios de seleção: `.claude/skills/shorts/SKILL.md`
- Python: `.venv/Scripts/python.exe` (Windows, Python 3.14). Deps: `requirements.txt`
- `pipeline/prepare.py <url>` (padrão `--lang pt`, conteúdo brasileiro) → `work/<id>/` (source.mp4, words.json, transcript.txt, signals.md)
- `pipeline/render.py work/<id>` lê `work/<id>/clips.json` → `output/<id>/*.mp4` + `clips.md`
  Ordem de `segments` = ordem da edição (cold open). Pontos de corte conferidos no áudio real
  (`refine_keeps`, `--no-snap` desliga). Câmera: trocas de câmera da fonte achadas quadro a quadro
  (`detect_cuts`, grade de 30 fps, rajadas < 0,4 s = 1 troca ou movimento) viram corte seco no quadro
  exato; amostras de rosto na mesma grade do render (1 a cada 5 quadros + 1 no 1º quadro de cada troca),
  uma tomada curta (< 2 s) tem um modo só (fit ou rosto); ritmo visual: punch-in nos jump cuts mais frequente em 15–40 s e
  trecho sem mudança visual > 4,5 s ganha aproxima/afasta lento (partes de ~6 s; `static_max_s`/`push_ins`); flashes de outra câmera < 0,3 s dentro de um
  trecho são congelados (`flash_plan`). `results.json` → `camera_cuts`. Loudness em 2 passadas (linear), áudio final 48 kHz, WAVs do tmp apagados.
  `results.json` → `qa` (lint: abertura fraca, termina em conectivo, duração, palavras incertas),
  mostrado como aviso na galeria. `--out-dir` p/ testar sem sobrescrever output/.
- **Modo live** (`pipeline/stream.py`; live encerrada ≥ 2 h ou `prepare.py --stream on`): baixa só o áudio
  original (`audio.m4a`, ~60 MB/h; 1080p60 de 7 h = 20 GB) + replay do chat (`chat.txt`, opcional: canal do
  3D TV quase não tem chat no YouTube) → `stream.json` marca o workdir, `candidates.md` = 30 picos (voz alta +
  palavras de reação na fala + chat) com a fala em volta, `layout.json`/`layout.jpg` = janela do jogo (retângulo
  15:11 por votação de bordas longas) + cam (rosto YuNet fora do jogo + bordas da overlay, ex. barra do LivePix).
  Render: `render_live_clip` baixa só o trecho do corte em HD (`work/<id>/parts/<ini>_<fim>.mp4`, ffmpeg -ss no
  HLS + áudio local, re-encode 30 fps = sincronia exata), desloca words/segments p/ o tempo do trecho, layout
  `"stream"` (`StreamComposer`: cam 1080×672 em cima, jogo aproximado no personagem embaixo; cam re-detectada
  por corte), `max_gap` 1 s, legenda em y 760; `keeps` voltam no tempo da live. Galeria: editor toca o áudio
  da live; "liberar" apaga `parts/`. Perfil `3d-tv-tibia` (canal do 3D TV, cortes p/ ele).
  `hold` no clips.json (`[[ini, fim]]`, tempo da live/vídeo): dentro, `build_keeps` não corta silêncio
  (morte/drop/reação muda); editor de trechos tem "manter pausas" por trecho (`/api/trim` → `hold`).
  Volume da trilha na aba Editar (`/api/music/volume`, por corte ou todos; ≤ -60 = sem música, tira o
  crédito); padrão de live `stream.MUSIC_LUFS` -30 (podcast -24).
- **Instalador p/ streamer** (`instalar/`): `instalar/clonar.bat` (mandado avulso; repo privado → conta GitHub dele
  precisa de acesso) instala Git, clona em `Documentos\mesa-de-corte` e chama `instalar.bat`; `discover.json` não é
  versionado (cada instalação tem o seu). Alternativa sem git: `instalar/pacote.ps1` gera `dist/mesa-de-corte-<data>.zip` (arquivos
  do git sem discover.json/docs/.vscode) → ele extrai e roda `instalar.bat` (winget: Git, FFmpeg, Deno, Python
  3.14; Claude Code oficial; venv sem `nvidia-*` se não há NVIDIA; baixa Whisper/YuNet/fonte; `discover.json` de
  `instalar/perfil-3dtv.json`; atalho "Clipes 3D TV" → `iniciar.bat`/`iniciar.ps1`: git pull se for clone, pip
  se requirements mudou, `claude auth status`/login, sobe a galeria). `-SemAtalho -Auto` p/ testar.
  `discover.json` → `"streamer": true` = modo streamer: sem "Vídeos em alta", seção "Lives do canal"
  (`/api/lives`: aba /streams do `yt_url` do perfil, cache 10 min, "Cortar esta live" = prepare + /shorts).
- Rodados fora da galeria (terminal, /shorts num chat): `common.track_run` grava `work/.runs/<pid>.json|.log`;
  galeria mostra como tarefa "· pelo terminal" (gaveta, card, progresso; cancelar mata o pid). Jobs da
  galeria têm `SHORTS_GALLERY_JOB=1` e não gravam marcador. Card da tela inicial recarrega quando aparece
  tarefa nova de prepare/shorts (antes só se já sabia de algo rodando).
- `pipeline/frames.py <workdir|video> <tempos...>` → contact sheet JPG para inspeção visual
- `pipeline/thumbs.py output/<id>|--all` → 3 melhores quadros de capa por corte (`capas/`, `thumbs.json`);
  roda sozinho no fim do render (`--no-thumbs` desliga). Detector de mãos (o mais lento) só nos finalistas.
  Capa com IA (fora): `/shorts` escreve `cover` {text, scene, style manchete|faixas} no clips.json; galeria
  (Publicar → Capa) edita, monta o prompt p/ o ChatGPT (`coverPrompt` em sheet.js, estilo das refs em
  `inspiration/shorts/thumbnails/`) + baixa foto do rosto; imagem volta colada/arrastada →
  `output/<id>/capas_ia/<NN>_iaK.png` (`/api/cover/upload|meta|delete`). Shorts aceitam capa própria
  desde jul/2026 (YouTube Studio no computador, canais YPP)
- `pipeline/gallery.py` → galeria "mesa de corte" em http://localhost:8765. UI em `pipeline/gallery_ui/`
  (`index.html` só marcação + `css/` + `js/` em módulos ES, sem build, servidos em `/ui/`; `main.js` entra,
  `state.js` estado, `desk.js` mesa, `sheet.js` painel, `editor.js` trechos, `tasks.js` tarefas, `home.js`/
  `discover.js` tela inicial, `nav.js` rotas, `keys.js` atalhos, `side.js` laterais do player; `window.__mesa` p/ depurar). Mesa: lista de
  cortes | player | painel com abas Publicar/Editar (detalhes do corte no fim de Editar; avisos = selo "N avisos" que abre a lista; F = modo foco, só player); card do "em alta": números numa linha, permissão só se pendente/negada, ações extras no ⋯; editor: controles do trecho só no selecionado/hover; ao lado do player: transcrição do corte sincronizada
  (`/api/clipwords`, exata via `keeps` no results.json, senão aproximada) e checagem (QA, primeiros 3 s, final,
  ritmo); zona segura do app do Shorts por cima do vídeo (Z); barra de revisão numa linha só (↑/↓, "Aprovar e próximo" (A), Ajustar trechos, ícones zona segura/apagar; volume = o do player, sincronizado; atalhos só no tooltip e no `?`; filtros zerados somem; busca só com > 8 cortes ou `/`; capa e quadros em blocos recolhíveis; passo produtos só em corte de produto); publicar (P) também pula p/ o próximo pronto;
  aprovar/publicar/apagar/descartar/tirar palavra-chave têm Desfazer no aviso (Ctrl+Z); ←/→ = ±5 s; seguir tocando
  ao trocar de corte; clicar palavra da transcrição ou gancho/final da checagem toca dali;
  "⋯ Vídeo" → Gerar cortes de novo (`/api/shorts/regen`): output/<id> → lixeira (tipo source, com o
  clips.json; Restaurar devolve e guarda o novo em `clips.regen.json`), clips.json → `clips.prev.json`,
  roda o /shorts de novo (opção "momentos diferentes": o prompt manda ler clips.prev.json e não repetir);
  filtros/busca no topo da lista de cortes; tema claro/escuro (botão ◐: automático → escuro → claro; tokens em `base.css`); ações do vídeo no menu "⋯ Vídeo" (renderizar
  todos de novo, liberar source.mp4, excluir); gaveta "Tarefas" (G) com progresso/log/cancelar/tentar de novo;
  estados revisar/aprovado/publicado → `output/<id>/status.json` (migra `published.json`),
  atalhos (`?`), apagar corte/vídeo → `output/.lixeira/` com restaurar; `work/<id>` só é
  apagado se marcado (definitivo)
  Tela inicial = "Seus vídeos" (fontes com cortes) + "Vídeos em alta" (lado a lado a partir de 1700 px; tile "em disco" soma a lixeira); a mesa de corte abre por vídeo
  (`#v/<id>`, Esc/← Vídeos volta). "Excluir vídeo" leva output/<id> + work/<id> juntos para a lixeira
  (restaurável; espaço só sai ao esvaziar). **Perfis** (um por canal do usuário; `discover.json` → `profiles` + `active`;
  `common.load_discover_cfg/profiles/active_profile`; `profile.js`): chip no topo troca o perfil ativo ("logado") e
  recarrega tudo; menu: trocar, editar, novo, gerenciar (`/api/profiles`, `/save`, `/select`, `/delete` move os
  vídeos p/ outro perfil). Sem perfil = boas-vindas "crie seu perfil" (modelos = `PRESETS` em profile.js; link do
  canal traz nome/foto via yt-dlp). Dono do vídeo = `work/<id>/theme.json` (id do perfil + snapshot p/ o /shorts);
  `collect`/`prepared_sources` mostram só o perfil ativo (sem dono = aparece em todos; 1º perfil criado adota
  todos); preparo/geração novos entram no ativo; "⋯ Vídeo" → mover para outro perfil (`/api/video/profile`).
  Config antiga (`themes`/nichos) migra 1× começando do zero: backup `discover.themes-backup.json`,
  rankings velhos em `work/discover/_antigo/`. Por perfil: busca, canais, bloqueios, descartados, busca diária,
  texto de corte/hashtags/meta de produto; globais: dias/views/duração/formato/idioma e permissão do canal-fonte.
  "Bloquear canal" → `profiles[].blocked` (some do ranking do perfil). Descobrir: ranking do discover.py do perfil ativo, roda discover/prepare em segundo plano (jobs em memória,
  1 prepare por vez; job `discover:<perfil>`), descartar (`work/discover/<perfil>/hidden.json`), permissão por canal grava em
  `discover.json` → `channels` (registro global nome/url/permission)
  Preparo: botão 1080p ou 720p, progresso real lido do log (fase/%/faltam), pendentes salvos em
  `work/.jobs.json` e retomados ao reiniciar a galeria (mata prepare.py órfão; yt-dlp continua o .part).
  Gerar cortes pela galeria: job `shorts` roda `claude -p "/shorts <url>"` (stream-json, `--permission-mode
  dontAsk`, só Read/Write/Edit/Glob/Grep/Skill + Bash do `.venv/Scripts/python.exe`); log humanizado,
  relatório em `work/<id>/shorts_report.md`. "Preparar e cortar" encadeia prepare → shorts. Campo de link
  na tela inicial aceita qualquer URL do YouTube. Fila `gpu` = shorts + render (um por vez).
  Modo eco (padrão; env `SHORTS_ECO=0` desliga): tarefas em prioridade baixa (BELOW_NORMAL, filhos herdam),
  `SHORTS_THREADS` = metade dos núcleos (ffmpeg `-threads`, cv2, Whisper CPU, OMP) e preparo/capas/gpu
  nunca rodam juntos. `common.load_audio` lê em fluxo (antes segurava o áudio 2× na memória).
  Editor de trechos (tecla E, tela cheia): linha do tempo, transcrição clicável (ouvir/começar/terminar/novo
  trecho), reordenar e tirar trechos, prévia da edição na ordem, começo/fim palavra a palavra, ouve no
  source.mp4 (`/source/<id>`), grava clips.json (backup `.bak`) e roda `render.py --only N`; corte volta a
  "revisar". Título/descrição/hashtags na aba Editar → `POST /api/meta` (clips.json). No editor, aba "Legenda": edita
  palavras em words.json (backup `.bak`, opção "no vídeo todo"), incertas (p<0,5) destacadas. Aba "Trilha":
  escolhe música (catálogo + `assets/music/meus/` enviadas pela galeria, `/api/music`, `/api/music/upload`,
  `/music/<arq>`), ouvir, volume (`music_lufs` -40..-16, padrão -24) e a prévia da edição toca a trilha por
  cima (volume aproximado); salvar troca a linha "Música: ..." da descrição pelo crédito da faixa nova
  (faixa sua = sem crédito, sem aviso).
  Job shorts que bate no limite de uso do Claude (429, `resetsAt` no stream) fica "waiting" e roda
  de novo sozinho após o reset (persistido em `.jobs.json`); erro não vira `shorts_report.md`. Jobs shorts/render escrevem log em arquivo e são
  re-acompanhados após reinício. Avisos: toast + notificação do navegador + contador no título da aba.
  Auto-reinício: watcher de gallery.py/common.py; com código novo e nenhuma tarefa rodando, testa
  `--selftest` e reinicia sozinho (log em `work/.gallery.log`; `--no-reload` desliga); UI mostra banner.
- `pipeline/discover.py [--profile <id>]` (padrão: perfil ativo; `--list-profiles`) → `work/discover/<perfil>/<data>.md|json`: ranking de
  vídeos-fonte em alta. Nota = velocidade *atual* (`vel`: Δviews/dia entre buscas, histórico em
  `work/discover/history.json` (compartilhado entre perfis), semeado dos rankings salvos; sem leitura anterior ≈ heat/2) + outlier corrigido
  pela idade (views ÷ mediana do canal × √(idade/14 d); mediana pula os 3 uploads mais novos, exige ≥ 5) ou,
  sem base, views ÷ inscritos. `trend` = vel ÷ heat (card: "subindo" ≥ 1, "esfriando" ≤ 0,25). Canais de
  cortes (nome com corte/clip/trechos) saem (`skip_cuts_channels`), máx. `per_channel` (2) por canal.
  Cortes em alta da busca (até 10, ≥ metade de `min_views`) → episódio original (link "completo" na
  descrição; senão vídeo longo do canal-base com palavra do título em comum) entra no ranking (até 60 d)
  com bônus e `from_cuts` (card: "corte já rodando"). Onda: termo de título (par de palavras ou palavra
  ≥ 5 letras; sem stopwords/palavras das buscas do perfil, nem em > 40% dos vídeos) em ≥ 2 canais → bônus
  e `wave` (card: "onda: apagão · 4 canais").
  Skill `/trends` interpreta.
  Foco = podcast: `discover.json` → `"format": "podcast"` (busca ganha "podcast" se a palavra-chave não
  cita o formato; vídeo de busca só entra se título/canal/tags/descrição parecem podcast: podcast, *cast,
  ep./#nº, entrevista, convidado...; canal escolhido não passa pelo filtro) + `min_duration` 1200 (20 min).
  Busca do perfil: `queries`, filtro de assunto (`keywords`, sem acento/caixa; ou `"filter": "tech"` = regex
  embutida; vazio = sem filtro), `dev_penalty`, `channels` (canais escolhidos: uploads recentes entram na busca),
  `only_channels` ("Só meus canais": pula as buscas), `blocked`. Galeria: "N palavras-chave" e "N canais" ao lado
  de "Buscar agora" (painéis recolhíveis; palavra-chave mostra quantos vídeos pôs no ranking e ⚠ se o filtro barrou
  ≥ metade; sugestões de pares de palavras dos títulos em alta); colar link/@ do canal (`/api/channels/add` resolve
  nome via yt-dlp; tira bloqueio) ou "+ meus canais" no card; "ajustes avançados" abre o form do perfil.
  discover.py consulta o YouTube sem login primeiro (sessão marcada responde "Vídeo indisponível") e só usa
  cookies se pedir login; busca/canal/vídeo que falha é pulado (`[aviso]`), não derruba a busca; última linha
  `ERRO: <motivo>` → `reason` no job (gaveta/Descobrir; "Tentar de novo" refaz a busca). Cache de detalhes 3 h
  e mediana de canal 24 h em `work/discover/cache.json`. `common.ydl_auth` entrega cópia do cookies.txt por
  thread (yt-dlp regrava o cookiefile ao fechar; o original nunca é escrito).
  discover.py grava `work/discover/<perfil>/stats/<data>.json` (por busca: found/eligible/on_topic/ranked) + tabela
  "Buscas" no .md. `product_goal` do perfil (% de cortes produto; padrão 30) → meta do card "publicados" e
  `theme.json` p/ o /shorts. Busca diária por perfil: `profiles[].auto` = `{"on", "hour"}`, thread da galeria
  roda 1×/dia cada perfil ligado (um por vez); busca nova com vídeo ≥ 10× o canal → notificação.
  Texto de corte do perfil (`profile` livre + `hashtags`) vai no `work/<id>/theme.json` (regravado a cada
  geração) → `/shorts` segue ele no lugar da seção "Canal" padrão (tech).

Notas de ambiente:
- ffmpeg 8: usar `-/filter_complex <arquivo>` (não existe mais `-filter_complex_script`).
- PyAV 19 quebra `faster_whisper.decode_audio`; usamos `common.load_audio` (ffmpeg) no lugar.
- GPU GTX 1660 Super: Whisper em CUDA int8_float16 (DLLs via pip nvidia-*), NVENC para encode.
- yt-dlp precisa de Deno + `yt-dlp[default]` para resolver o desafio JS do YouTube.
- Download: vídeo HD via HLS/m3u8 (https grande dá 403/estrangula) + áudio da faixa
  *original* via https (HLS só traz faixas dubladas automáticas), muxados sem recodificar.
  Fallback: formato combinado. `--max-height 720` p/ internet lenta. Cliente `mweb` não serve (SABR).
- Anti-robô do YouTube ("Sign in to confirm you're not a bot", bloqueio por IP após muitas requisições):
  `cookies.txt` (Netscape) na raiz, gitignored, ou env `YT_COOKIES_BROWSER=firefox` → `common.ydl_auth()`
  usado por prepare/discover. Chrome no Windows não exporta cookies pro yt-dlp de forma confiável.
  Galeria: selo de login no Descobrir (`common.cookies_status`), preparo bloqueado tenta de novo
  sozinho (20 min, 60 min; na hora se surgir cookies.txt novo); discover.py usa 3 workers + pausa e
  desiste após 3 recusas.
- HuggingFace: `HF_HUB_DISABLE_XET=1` (xet travava em 0 bytes no Windows).
