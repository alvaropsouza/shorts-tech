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
- `pipeline/discover.py` (config `discover.json`) → `work/discover/<data>.md|json`: ranking de
  vídeos-fonte em alta (heat = views/dia, outlier vs mediana do canal). Skill `/trends` interpreta.

Notas de ambiente:
- ffmpeg 8: usar `-/filter_complex <arquivo>` (não existe mais `-filter_complex_script`).
- PyAV 19 quebra `faster_whisper.decode_audio`; usamos `common.load_audio` (ffmpeg) no lugar.
- GPU GTX 1660 Super: Whisper em CUDA int8_float16 (DLLs via pip nvidia-*), NVENC para encode.
- yt-dlp precisa de Deno + `yt-dlp[default]` para resolver o desafio JS do YouTube.
- Download: vídeo HD via HLS/m3u8 (https grande dá 403/estrangula) + áudio da faixa
  *original* via https (HLS só traz faixas dubladas automáticas), muxados sem recodificar.
  Fallback: formato combinado. `--max-height 720` p/ internet lenta. Cliente `mweb` não serve (SABR).
- HuggingFace: `HF_HUB_DISABLE_XET=1` (xet travava em 0 bytes no Windows).
