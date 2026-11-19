# shorts-tech

Gera Shorts 9:16 prontos a partir de vídeos do YouTube. Claude (via skill `/shorts`) é o editor:
escolhe momentos e escreve títulos; scripts Python locais fazem download, transcrição, enquadramento e render.

- Fluxo completo e critérios de seleção: `.claude/skills/shorts/SKILL.md`
- Python: `.venv/Scripts/python.exe` (Windows, Python 3.14). Deps: `requirements.txt`
- `pipeline/prepare.py <url>` (padrão `--lang pt`, conteúdo brasileiro) → `work/<id>/` (source.mp4, words.json, transcript.txt, signals.md)
- `pipeline/render.py work/<id>` lê `work/<id>/clips.json` → `output/<id>/*.mp4` + `clips.md`
- `pipeline/frames.py <workdir|video> <tempos...>` → contact sheet JPG para inspeção visual
- `pipeline/thumbs.py output/<id>|--all` → 3 melhores quadros de capa por corte (`capas/`, `thumbs.json`);
  roda sozinho no fim do render (`--no-thumbs` desliga). Shorts não aceitam thumb própria: escolhe o tempo no app
- `pipeline/gallery.py` → galeria "mesa de corte" em http://localhost:8765 (UI em
  `pipeline/gallery_ui/index.html`): fila em tira de filme, ficha de publicação em passos,
  estados revisar/aprovado/publicado → `output/<id>/status.json` (migra `published.json`),
  atalhos (`?`), apagar corte/vídeo → `output/.lixeira/` com restaurar; `work/<id>` só é
  apagado se marcado (definitivo)
  Tela inicial = "Seus vídeos" (fontes com cortes) + "Vídeos em alta"; a mesa de corte abre por vídeo
  (`#v/<id>`, Esc/← Vídeos volta). "Excluir vídeo" leva output/<id> + work/<id> juntos para a lixeira
  (restaurável; espaço só sai ao esvaziar). "Bloquear canal" → `"block": true` no discover.json
  (some do ranking e discover.py ignora). Descobrir: ranking do discover.py, roda discover/prepare em segundo plano (jobs em memória,
  1 prepare por vez), descartar (`work/discover/hidden.json`), permissão por canal grava em
  `discover.json` (canal novo entra com `"monitor": false`, discover.py não varre)
  Preparo: botão 1080p ou 720p, progresso real lido do log (fase/%/faltam), pendentes salvos em
  `work/.jobs.json` e retomados ao reiniciar a galeria (mata prepare.py órfão; yt-dlp continua o .part).
  Gerar cortes pela galeria: job `shorts` roda `claude -p "/shorts <url>"` (stream-json, `--permission-mode
  dontAsk`, só Read/Write/Edit/Glob/Grep/Skill + Bash do `.venv/Scripts/python.exe`); log humanizado,
  relatório em `work/<id>/shorts_report.md`. "Preparar e cortar" encadeia prepare → shorts. Campo de link
  na tela inicial aceita qualquer URL do YouTube. Fila `gpu` = shorts + render (um por vez).
  Ajustar trechos (tecla E): começo/fim palavra a palavra, ouve no source.mp4 (`/source/<id>`), grava
  clips.json (backup `.bak`) e roda `render.py --only N`; corte volta a "revisar". Título/descrição/hashtags
  editáveis na ficha → `POST /api/meta` (clips.json). Jobs shorts/render escrevem log em arquivo e são
  re-acompanhados após reinício. Avisos: toast + notificação do navegador + contador no título da aba.
  Auto-reinício: watcher de gallery.py/common.py; com código novo e nenhuma tarefa rodando, testa
  `--selftest` e reinicia sozinho (log em `work/.gallery.log`; `--no-reload` desliga); UI mostra banner.
- `pipeline/discover.py` (config `discover.json`) → `work/discover/<data>.md|json`: ranking de
  vídeos-fonte em alta (heat = views/dia, outlier vs mediana do canal). Skill `/trends` interpreta.
  Temas (`discover.json` → `"themes"`): cada um com `queries`, filtro de assunto (`keywords`, sem
  acento/caixa; ou `"filter": "tech"` = regex embutida; vazio = sem filtro), `dev_penalty`, `on`.
  Canal monitorado pertence aos temas em `"themes"` (sem = 1º tema). `--theme <id>` (repete) ou
  os com `on`; ranking = top N por tema, cada vídeo traz `themes`. Galeria: chips "Buscar em",
  "editar temas" (cria/edita/apaga, marca canais), filtro por tema no resultado.
  Perfil do canal por tema (`profile` texto livre + `hashtags`): vídeo ligado a um tema em
  `work/<id>/theme.json` (snapshot; regravado a cada geração) → `/shorts` segue o perfil no lugar
  da seção "Canal" padrão (tech). Galeria escolhe tema no link colado, no Descobrir (tema que achou
  o vídeo) e no card "Seus vídeos" (`POST /api/video/theme`).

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
