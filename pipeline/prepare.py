"""Step 1: download a YouTube video, transcribe it with word timestamps and
extract engagement signals so Claude can choose the best moments.

Usage:
    python pipeline/prepare.py <youtube_url> [--lang pt] [--model large-v3-turbo]

Outputs in work/<video_id>/:
    source.mp4        the video (<=1080p)
    info.json         trimmed yt-dlp metadata (title, chapters, heatmap...)
    words.json        every word with start/end/probability
    transcript.txt    sentence lines "[start-end] text" for Claude to read
    signals.md        Most Replayed peaks, loudness peaks, chapters

Long lives (was_live and >= 2 h, or --stream): only the audio is downloaded (audio.m4a) + the
chat replay; stream.json marks the workdir, candidates.md lists the peaks and layout.json/.jpg
the screen layout. render.py fetches each clip's stretch in HD on demand (see stream.py).
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (BOT_CHECK, BOT_HELP, WORK, cpu_threads, fmt_ts, load_audio, load_json, save_json,  # noqa: E402
                    setup_cuda_dlls, track_run, ydl_auth)
import stream  # noqa: E402

# hf_xet stalled at 0 bytes on this Windows box; plain HTTP download works.
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

KEEP_INFO = ["id", "title", "channel", "uploader", "duration", "view_count", "like_count",
             "upload_date", "description", "chapters", "heatmap", "tags", "categories",
             "width", "height", "fps", "language", "webpage_url", "live_status", "was_live"]
STREAM_MIN_S = 2 * 3600  # a finished live this long is prepared in stream mode


# ---------------------------------------------------------------- download
def _progress_hook():
    """Readable one-line progress (works in logs/pipes): at most every ~3 s and only when the
    percentage moved, so slow connections still show life without flooding the log."""
    last: dict[str, tuple[int, float]] = {}

    def hook(d):
        name = Path(d.get("filename") or "?").name
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            if d.get("fragment_count"):  # HLS: fragments are the reliable measure
                pct = int(d.get("fragment_index", 0) * 100 / d["fragment_count"])
            elif total:
                pct = int(d.get("downloaded_bytes", 0) * 100 / total)
            else:
                return
            total = total or 0
            prev_pct, prev_t = last.get(name, (-1, 0.0))
            now = time.time()
            if pct > prev_pct and (now - prev_t >= 3 or pct // 10 > prev_pct // 10):
                last[name] = (pct, now)
                speed = (d.get("speed") or 0) / 1e6
                eta = d.get("eta")
                size = f"{total / 1e6:.0f} MB" if total else "tamanho ainda desconhecido"
                left = f"{int(eta) // 60}:{int(eta) % 60:02d}" if eta is not None else "?"
                print(f"[download] {name}: {pct:3d}% de {size} · {speed:.1f} MB/s · faltam {left}",
                      flush=True)
        elif d["status"] == "finished":
            print(f"[download] {name}: concluído", flush=True)

    return hook


def download(url: str, max_height: int = 1080, stream_mode: str = "auto") -> Path:
    import yt_dlp

    with yt_dlp.YoutubeDL({"quiet": True, "skip_download": True, "noplaylist": True, **ydl_auth()}) as ydl:
        info = ydl.extract_info(url, download=False)
    if info.get("live_status") in ("is_live", "is_upcoming", "post_live"):
        sys.exit("[download] ERRO: a live ainda está no ar (ou sendo processada pelo YouTube). "
                 "Espere ela terminar e o replay ficar disponível.")
    vid = info["id"]
    wd = WORK / vid
    wd.mkdir(parents=True, exist_ok=True)
    save_json(wd / "info.json", {k: info.get(k) for k in KEEP_INFO})
    track_run("prepare", vid, info.get("title") or vid)

    dur = info.get("duration") or 0
    live = info.get("live_status") == "was_live" or info.get("was_live")
    if stream_mode == "on" or (stream_mode == "auto" and live and dur >= STREAM_MIN_S
                               and not (wd / "source.mp4").exists()):
        return _download_stream(url, info, wd, max_height)

    src = wd / "source.mp4"
    if src.exists() and src.stat().st_size > 0:
        print(f"[download] já existe: {src}")
        return wd

    print(f"[download] {info.get('title')} ({fmt_ts(info.get('duration') or 0)})")
    try:
        _download_hls_hd(url, wd, src, max_height)
    except Exception as e:  # noqa: BLE001 - any failure → legacy single-format path
        print(f"[download] HLS HD falhou ({e!r}); tentando formato combinado.", flush=True)
        _download_legacy(url, wd, src, max_height)
        for leftover in ("video_hd.mp4", "audio.m4a", "audio_hls.mp4"):
            (wd / leftover).unlink(missing_ok=True)
    _report_resolution(src)
    return wd


def _download_stream(url: str, info: dict, wd: Path, max_height: int) -> Path:
    """Live mode: only the original audio now; video comes per clip at render time."""
    import yt_dlp

    cfg = {**stream.load_cfg(wd), "url": info.get("webpage_url") or url, "duration": info.get("duration"),
           "max_height": max_height}
    save_json(wd / stream.STREAM_FILE, cfg)
    print(f"[download] {info.get('title')} ({fmt_ts(info.get('duration') or 0)}) — live longa: "
          f"baixando só o áudio; o vídeo em HD vem depois, só dos trechos escolhidos", flush=True)
    if stream.audio_file(wd) is None:
        afmt = ("ba[format_note*=original][ext=m4a]/ba[ext=m4a][language!*=dubbed]/ba[ext=m4a]/"
                "ba[protocol^=http]/ba")
        try:
            with yt_dlp.YoutubeDL(_ydl_opts(afmt, wd / "audio.%(ext)s")) as ydl:
                ydl.download([url])
        except Exception as e:  # noqa: BLE001
            print(f"[download] áudio https falhou ({e!r}); tentando o áudio do HLS.", flush=True)
            with yt_dlp.YoutubeDL(_ydl_opts("ba[protocol^=m3u8]/ba", wd / "audio.%(ext)s")) as ydl:
                ydl.download([url])
    if stream.audio_file(wd) is None:
        raise RuntimeError("áudio da live não baixou")
    print("[download] pronto: áudio da live", flush=True)
    return wd


def _ydl_opts(fmt: str, outtmpl: Path) -> dict:
    return {
        "format": fmt,
        "outtmpl": str(outtmpl),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "overwrites": True,
        # HLS: many fragments in parallel. https: chunked range requests.
        # Both avoid the 403/throttling YouTube applies to big single streams.
        "concurrent_fragment_downloads": 8,
        "http_chunk_size": 10 * 1024 * 1024,
        "retries": 10,
        "fragment_retries": 10,
        "progress_hooks": [_progress_hook()],
        **ydl_auth(),
    }


def _download_hls_hd(url: str, wd: Path, src: Path, max_height: int) -> None:
    """HD video from the HLS (m3u8) ladder + ORIGINAL-language audio via https,
    muxed without re-encoding. HLS audio on YouTube is often only the auto-dubbed
    tracks, so audio is fetched separately and filtered to the original track."""
    import subprocess

    import yt_dlp

    h = max_height
    vfmt = (f"bv*[height<={h}][protocol^=m3u8][vcodec^=avc1]/"
            f"bv*[height<={h}][protocol^=m3u8]")
    afmt = ("ba[format_note*=original][ext=m4a]/ba[format_note*=original]/"
            "ba[ext=m4a][language!*=dubbed]/ba[ext=m4a]/ba")
    vpath, apath = wd / "video_hd.mp4", wd / "audio.m4a"

    if vpath.exists() and vpath.stat().st_size > 0:  # resume after a failed audio step
        print(f"[download] vídeo HD já baixado: {vpath.name}", flush=True)
    else:
        print(f"[download] vídeo HD via HLS (≤{h}p)...", flush=True)
        with yt_dlp.YoutubeDL(_ydl_opts(vfmt, vpath)) as ydl:
            ydl.download([url])
    if not vpath.exists():
        raise RuntimeError("vídeo HLS não baixou")

    def audio_file() -> Path | None:
        return next((p for p in wd.glob("audio*.*")
                     if p.suffix not in (".part", ".ytdl") and p.stat().st_size > 0), None)

    if audio_file() is None:
        print("[download] áudio original via https...", flush=True)
        try:
            with yt_dlp.YoutubeDL(_ydl_opts(afmt, apath.with_suffix(".%(ext)s"))) as ydl:
                ydl.download([url])
        except Exception as e:  # noqa: BLE001
            # https can 403 (e.g. JS challenge unsolved). Smallest muxed HLS format
            # carries the default (= original) audio track; take the audio from it.
            print(f"[download] áudio https falhou ({e!r}); usando áudio do HLS combinado.",
                  flush=True)
            with yt_dlp.YoutubeDL(_ydl_opts("w[protocol^=m3u8][acodec!=none]",
                                            wd / "audio_hls.%(ext)s")) as ydl:
                ydl.download([url])
    afile = audio_file()
    if afile is None:
        raise RuntimeError("áudio não baixou")

    print("[download] juntando vídeo + áudio...", flush=True)
    tmp = wd / "source.tmp.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(vpath), "-i", str(afile),
                    "-map", "0:v:0", "-map", "1:a:0", "-c", "copy", "-shortest",
                    "-movflags", "+faststart", str(tmp)], check=True)
    tmp.replace(src)
    vpath.unlink(missing_ok=True)
    afile.unlink(missing_ok=True)


def _download_legacy(url: str, wd: Path, src: Path, max_height: int) -> None:
    """Fallback: yt-dlp picks the best combined/merged format it can get."""
    import yt_dlp

    h = max_height
    opts = _ydl_opts(f"bv*[height<={h}][vcodec^=avc1]+ba[ext=m4a]/bv*[height<={h}]+ba/"
                     f"b[height<={h}]/b", wd / "source.%(ext)s")
    opts["merge_output_format"] = "mp4"
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([url])
    if not src.exists():  # merged into another container
        cand = [c for c in sorted(wd.glob("source.*"))
                if c.suffix not in (".json", ".part", ".ytdl")]
        if not cand:
            sys.exit("Download falhou.")
        cand[0].rename(src)


def _report_resolution(src: Path) -> None:
    import subprocess

    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                          "-show_entries", "stream=height", "-of", "csv=p=0", str(src)],
                         capture_output=True, text=True).stdout.strip()
    height = int(out) if out.isdigit() else 0
    print(f"[download] pronto: {height}p", flush=True)
    if height and height < 720:
        print(f"[download] AVISO: só {height}p disponível — o Short vai ficar com "
              f"baixa nitidez.", flush=True)


# ---------------------------------------------------------------- transcribe
# Steers Whisper toward natural PT-BR punctuation/casing (helps sentence cuts).
PROMPTS = {
    "pt": "Olá, pessoal! Tudo bem? Então, hoje a gente vai conversar sobre isso. "
          "Cara, sério, eu acho que é muito importante, né? Vamos lá.",
}


def transcribe(wd: Path, lang: str | None, model_name: str) -> list[dict]:
    out = wd / "words.json"
    if out.exists():
        print("[transcribe] já existe words.json")
        return load_json(out)["words"]

    setup_cuda_dlls()
    from faster_whisper import WhisperModel

    def _run(device: str, compute: str):
        print(f"[transcribe] modelo={model_name} device={device} compute={compute}")
        model = WhisperModel(model_name, device=device, compute_type=compute,
                             cpu_threads=cpu_threads())
        segments, info = model.transcribe(
            load_audio(stream.media(wd)), language=lang, word_timestamps=True,
            vad_filter=True, vad_parameters={"min_silence_duration_ms": 400},
            beam_size=5, condition_on_previous_text=False,
            initial_prompt=PROMPTS.get(lang or "", None),
        )
        words = []
        t0 = time.time()
        next_report = 0.0
        for seg in segments:
            for w in seg.words or []:
                txt = w.word.strip()
                if txt:
                    words.append({"w": txt, "s": round(w.start, 3), "e": round(w.end, 3),
                                  "p": round(w.probability, 3)})
            # One line per ~minute of audio: readable in logs/`tail`, unlike \r.
            if seg.end >= next_report:
                pct = 100 * seg.end / max(info.duration, 1)
                print(f"[transcribe] {fmt_ts(seg.end)} / {fmt_ts(info.duration)}"
                      f" ({pct:.0f}%, {time.time() - t0:.0f}s)", flush=True)
                next_report = seg.end + 60
        print(f"[transcribe] concluído em {time.time() - t0:.0f}s", flush=True)
        return words, info.language

    try:
        words, detected = _run("cuda", "int8_float16")
    except Exception as e:  # missing CUDA libs, OOM, no GPU...
        print(f"[transcribe] GPU falhou ({e!r}); usando CPU (mais lento).")
        words, detected = _run("cpu", "int8")

    save_json(out, {"language": detected, "model": model_name, "words": words})
    return words


# ---------------------------------------------------------------- transcript text
def write_transcript(wd: Path, words: list[dict]) -> None:
    lines, cur = [], []

    def flush():
        if cur:
            text = " ".join(w["w"] for w in cur)
            lines.append(f"[{cur[0]['s']:.1f}-{cur[-1]['e']:.1f}] {text}")
            cur.clear()

    for i, w in enumerate(words):
        if cur and (w["s"] - cur[-1]["e"] > 1.2):
            flush()
        cur.append(w)
        ends_sentence = re.search(r"[.?!…]$", w["w"]) is not None
        if (ends_sentence and len(cur) >= 4) or len(cur) >= 28:
            flush()
    flush()
    header = ("# Transcrição (tempos em segundos do vídeo original)\n"
              "# Formato: [inicio-fim] texto\n\n")
    (wd / "transcript.txt").write_text(header + "\n".join(lines), encoding="utf-8")


# ---------------------------------------------------------------- signals
def audio_energy(wd: Path, hop: float = 0.5) -> np.ndarray:
    audio = load_audio(stream.media(wd))
    n = int(16000 * hop)
    frames = len(audio) // n
    if frames == 0:
        return np.zeros(0)
    a = audio[: frames * n].reshape(frames, n)
    rms = np.sqrt((a.astype(np.float32) ** 2).mean(axis=1) + 1e-10)
    return 20 * np.log10(rms + 1e-9)


def top_windows(values: np.ndarray, hop: float, win: float, k: int) -> list[tuple[float, float]]:
    """Return k non-overlapping windows (start_s, score) with highest mean."""
    w = max(1, int(win / hop))
    if len(values) < w:
        return []
    kernel = np.ones(w) / w
    sm = np.convolve(values, kernel, mode="valid")
    order = np.argsort(sm)[::-1]
    picked: list[int] = []
    for idx in order:
        if all(abs(idx - p) >= w for p in picked):
            picked.append(int(idx))
        if len(picked) >= k:
            break
    return sorted((p * hop, float(sm[p])) for p in picked)


def write_signals(wd: Path, words: list[dict], chat: list[dict] | None = None) -> None:
    info = load_json(wd / "info.json")
    dur = info.get("duration") or (words[-1]["e"] if words else 0)
    md = [f"# Sinais de engajamento — {info.get('title')}",
          f"- Canal: {info.get('channel') or info.get('uploader')}",
          f"- Duração: {fmt_ts(dur)}  |  Views: {info.get('view_count')}  |  Likes: {info.get('like_count')}",
          f"- Resolução: {info.get('width')}x{info.get('height')}",
          f"- Palavras transcritas: {len(words)}", ""]

    heat = info.get("heatmap") or []
    md.append("## YouTube \"Mais repetidos\" (heatmap real da audiência)")
    if heat:
        vals = sorted(heat, key=lambda h: h["value"], reverse=True)
        md.append("Trechos que o público MAIS reassistiu (valor 0-1). Sinal forte de interesse:")
        merged: list[list[float]] = []
        for h in sorted(vals[:15], key=lambda h: h["start_time"]):
            if merged and h["start_time"] - merged[-1][1] < 2:
                merged[-1][1] = h["end_time"]
                merged[-1][2] = max(merged[-1][2], h["value"])
            else:
                merged.append([h["start_time"], h["end_time"], h["value"]])
        for s, e, v in sorted(merged, key=lambda m: -m[2]):
            md.append(f"- {fmt_ts(s)}–{fmt_ts(e)} ({s:.0f}s–{e:.0f}s)  valor {v:.2f}")
    else:
        md.append("Indisponível para este vídeo (pouca audiência ou vídeo novo).")
    md.append("")

    chapters = info.get("chapters") or []
    md.append("## Capítulos")
    md += [f"- {fmt_ts(c['start_time'])} {c.get('title')}" for c in chapters] or ["Sem capítulos."]
    md.append("")

    hop = 0.5
    energy = audio_energy(wd, hop)
    if len(energy):
        z = (energy - np.median(energy)) / (energy.std() + 1e-6)
        md.append("## Picos de energia na voz/áudio (janelas de 10s, z-score)")
        md.append("Falas mais intensas, risadas, exaltação. Bom indício, não garantia:")
        for s, sc in sorted(top_windows(z, hop, 10, 12), key=lambda x: -x[1]):
            md.append(f"- {fmt_ts(s)}–{fmt_ts(s + 10)} ({s:.0f}s)  z={sc:+.2f}")
        md.append("")

    if words:
        # speech rate (words/sec) in 15s windows
        bins = np.zeros(int(dur // 1) + 1)
        for w in words:
            i = int(w["s"])
            if i < len(bins):
                bins[i] += 1
        md.append("## Ritmo de fala mais rápido (palavras/s, janelas de 15s)")
        for s, sc in sorted(top_windows(bins, 1.0, 15, 8), key=lambda x: -x[1]):
            md.append(f"- {fmt_ts(s)}–{fmt_ts(s + 15)} ({s:.0f}s)  {sc:.1f} p/s")
        md.append("")

        if stream.is_stream(wd):
            cands = stream.candidates(words, chat or [], energy, hop, dur)
            stream.write_candidates(wd, words, cands)
            md.append("## Live: momentos candidatos → candidates.md")
            md.append(f"{len(cands)} picos (voz alta + palavras de reação"
                      f"{' + chat' if chat else ''}), cada um com a transcrição em volta. "
                      f"Chat da live: {len(chat or [])} mensagens"
                      f"{' (chat.txt)' if chat else ' (sem replay de chat no YouTube)'}.")
            md.append("")

        marks = [w for w in words if re.search(r"(risos|risada|haha|kkk|\[|\()", w["w"], re.I)]
        if marks:
            md.append("## Marcas de reação na transcrição (risos etc.)")
            md += [f"- {fmt_ts(w['s'])} ({w['s']:.0f}s) {w['w']}" for w in marks[:30]]
            md.append("")

    (wd / "signals.md").write_text("\n".join(md), encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("--lang", default="pt", help="código do idioma (pt, en...); 'auto' detecta")
    ap.add_argument("--model", default="large-v3-turbo")
    ap.add_argument("--max-height", type=int, default=1080,
                    help="resolução máxima do download (720 baixa ~metade)")
    ap.add_argument("--stream", choices=("auto", "on", "off"), default="auto",
                    help="modo live (só áudio + trechos em HD no render). auto = live encerrada ≥ 2 h")
    a = ap.parse_args()
    track_run("prepare", title=a.url)

    try:
        wd = download(a.url, a.max_height, a.stream)
    except Exception as e:  # noqa: BLE001
        if BOT_CHECK in str(e):
            sys.exit(f"[download] ERRO: {BOT_HELP}")
        raise
    chat_job = None
    if stream.is_stream(wd):
        import threading

        url = stream.load_cfg(wd)["url"]
        res: dict = {}
        chat_job = threading.Thread(target=lambda: res.update(chat=stream.download_chat(url, wd),
                                                              layout=_safe_layout(wd)), daemon=True)
        chat_job.start()
    words = transcribe(wd, None if a.lang == "auto" else a.lang, a.model)
    write_transcript(wd, words)
    chat = []
    if chat_job:
        chat_job.join()
        if res.get("chat"):
            chat = stream.parse_chat(res["chat"])
            stream.write_chat_txt(wd, chat)
    write_signals(wd, words, chat)
    print(f"\nPRONTO workdir={wd}")
    print(f"- {wd / 'transcript.txt'}")
    print(f"- {wd / 'signals.md'}")
    if stream.is_stream(wd):
        print(f"- {wd / 'candidates.md'}  (live: momentos candidatos)")
        print(f"- {wd / 'layout.jpg'}  (live: enquadramento detectado)")


def _safe_layout(wd: Path) -> dict:
    if (wd / "layout.json").is_file():
        return {}
    try:
        return stream.cmd_layout(wd, None)
    except Exception as e:  # noqa: BLE001 - render detects it again per clip
        print(f"[layout] [aviso] falhou: {e!r}", flush=True)
        return {}


if __name__ == "__main__":
    main()
