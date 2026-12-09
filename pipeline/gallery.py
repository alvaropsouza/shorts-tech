"""Local gallery ("mesa de luz") to review and publish rendered Shorts.

Usage:
    python pipeline/gallery.py            # http://localhost:8765 (opens the browser)
    python pipeline/gallery.py --port 9000 --no-open

Reads output/<id>/results.json + work/<id>/clips.json + work/<id>/info.json on every
request, so freshly rendered clips show up on reload. Per-clip state (revisar →
aprovado → publicado) lives in output/<id>/status.json (old published.json is migrated).

Deleting never removes files directly: clips and whole sources go to output/.lixeira/,
from where they can be restored. The only permanent delete is work/<id>/ (optional,
explicit) and "Esvaziar lixeira". Page lives in pipeline/gallery_ui/ (index.html + css/ + js/
ES modules, no build step; served under /ui/).

"Descobrir" tab: shows the latest work/discover/<stamp>.json ranking, runs discover.py and
prepare.py as background jobs (one prepare at a time: GPU), hides videos
(work/discover/hidden.json) and sets per-channel cut permission in discover.json.
Serves only files inside output/ (localhost only).
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import threading
from datetime import datetime
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from collections import deque  # noqa: E402

from common import (AUTO_DEFAULT, COOKIES_FILE, OUTPUT, ROOT, WORK, active_profile,  # noqa: E402
                    cookies_status, load_discover_cfg, profile_dir, profiles, save_discover_cfg, slug,
                    video_theme_id, write_video_theme)
import stream  # noqa: E402

UI = Path(__file__).resolve().parent / "gallery_ui"
TRASH = OUTPUT / ".lixeira"
STATES = ("revisar", "aprovado", "publicado")
KINDS = ("conteudo", "produto")
RANGE_CAP = 2 << 20  # max bytes per range response: keeps file handles short-lived


class ApiError(Exception):
    pass


def _load(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _save(p: Path, data) -> None:
    p.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")


def _size(p: Path) -> int:
    if p.is_file():
        return p.stat().st_size
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.is_dir() else 0


def _move(src: Path, dst: Path) -> None:
    """shutil.move with retries: on Windows a file still being streamed can't be moved."""
    for attempt in range(12):
        try:
            shutil.move(str(src), str(dst))
            return
        except PermissionError:
            if attempt == 11:
                raise ApiError("o arquivo está em uso (feche o vídeo em outros apps e tente de novo)")
            time.sleep(0.25)


def _source_dir(source) -> Path:
    d = (OUTPUT / str(source)).resolve()
    if d.parent != OUTPUT.resolve() or d.name.startswith(".") or not d.is_dir():
        raise ApiError(f"vídeo de origem não encontrado: {source}")
    return d


def _work_dir(source) -> Path:
    d = (WORK / str(source)).resolve()
    if d.parent != WORK.resolve() or d.name in ("discover",) or d.name.startswith("."):
        raise ApiError(f"pasta de trabalho inválida: {source}")
    return d


def load_status(out_dir: Path) -> dict[str, str]:
    p = out_dir / "status.json"
    if p.exists():
        return _load(p, {})
    old = _load(out_dir / "published.json", {})  # v1: {"1": true}
    return {k: "publicado" for k, v in old.items() if v}


def save_status(out_dir: Path, status: dict[str, str]) -> None:
    _save(out_dir / "status.json", status)
    (out_dir / "published.json").unlink(missing_ok=True)


def permissions() -> dict[str, str]:
    cfg = load_discover_cfg()
    return {c.get("name", "").strip().lower(): c.get("permission", "?") for c in cfg.get("channels", [])}


def _thumbs(vid: str, out_dir: Path, items: list) -> list[dict]:
    res = []
    for t in items:
        f = (out_dir / str(t.get("file", ""))).resolve()
        if f.is_file() and out_dir.resolve() in f.parents:
            res.append({"t": t.get("t", 0), "file": f.name, "why": t.get("why", ""),
                        "url": f"/video/{quote(vid)}/capas/{quote(f.name)}?v={int(f.stat().st_mtime)}"})
    return res


_RATE_CACHE: dict[tuple[str, float], int | None] = {}


def _audio_rate(f: Path) -> int | None:
    """Sample rate of the clip's audio (cached per file+mtime): clips rendered before
    2026-11-19 came out at 96 kHz, which some apps resample badly."""
    key = (str(f), f.stat().st_mtime)
    if key not in _RATE_CACHE:
        try:
            out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                                  "stream=sample_rate", "-of", "csv=p=0", str(f)],
                                 capture_output=True, text=True, timeout=10,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
            _RATE_CACHE[key] = int(out) if out.isdigit() else None
        except (OSError, subprocess.SubprocessError):
            _RATE_CACHE[key] = None
    return _RATE_CACHE[key]


def collect() -> list[dict]:
    """Sources with cuts of the active profile (videos without a profile show in every profile)."""
    perm = permissions()
    cfg = load_discover_cfg()
    act, ids = active_id(cfg), {p["id"] for p in profiles(cfg)}
    sources = []
    credits = {t["music"]: t["credit"] for t in music_tracks()}
    dirs = [p for p in OUTPUT.iterdir() if p.is_dir() and not p.name.startswith(".")
            and _owner_visible(p.name, act, ids)]
    for out_dir in sorted(dirs, key=lambda p: p.stat().st_mtime, reverse=True):
        vid = out_dir.name
        results = _load(out_dir / "results.json", {})
        clips = {str(c["id"]): c for c in _load(WORK / vid / "clips.json", {}).get("clips", [])}
        info = _load(WORK / vid / "info.json", {})
        status = load_status(out_dir)
        kinds = _load(out_dir / "kind.json", {})  # override manual feito na galeria
        thumbs = _load(out_dir / "thumbs.json", {})
        covers = _covers(vid, out_dir)
        items = []
        for cid, r in sorted(results.items(), key=lambda kv: int(kv[0])):
            f = out_dir / Path(r.get("file", "")).name
            if not f.exists():
                continue
            c = clips.get(cid, {})
            rj = JOBS.get(f"render:{vid}:{int(cid)}")
            qa = list(r.get("qa") or [])
            rate = _audio_rate(f)
            old_audio = bool(rate and rate > 48000)
            if old_audio:
                qa.append(f"Áudio antigo ({rate // 1000} kHz): renderize de novo para sair em 48 kHz")
            items.append({
                "id": int(cid), "file": f.name,
                "url": f"/video/{quote(vid)}/{quote(f.name)}?v={int(f.stat().st_mtime)}",
                "render": rj.summary() if rj and rj.status in ("queued", "running", "error") else None,
                "segments": c.get("segments") or ([[c["start"], c["end"]]] if "start" in c else []),
                "bytes": f.stat().st_size,
                "duration": r.get("duration"), "title": c.get("title", f.stem),
                "description": c.get("description", ""), "hashtags": c.get("hashtags", []),
                "score": c.get("score"), "kind": kinds.get(cid) or c.get("kind", "conteudo"),
                "why": c.get("why", ""), "products": c.get("products", []),
                "music": c.get("music"), "music_lufs": c.get("music_lufs", music_default(vid)),
                "music_default": music_default(vid), "music_credit": bool(credits.get(c.get("music"))), "status": status.get(cid, "revisar"), "qa": qa, "old_audio": old_audio,
                "thumbs": _thumbs(vid, out_dir, thumbs.get(cid, [])),
                "cover": c.get("cover") or {}, "covers": covers.get(int(cid), []),
                "stats": {k: _num(r.get(k)) for k in ("jump_cuts", "removed_silence_s", "static_max_s", "push_ins")},
            })
        channel = info.get("channel") or info.get("uploader") or ""
        work = WORK / vid
        src = work / "source.mp4"
        sources.append({
            "id": vid, "title": info.get("title") or vid, "channel": channel, "theme": video_theme_id(vid),
            "url": info.get("webpage_url") or f"https://www.youtube.com/watch?v={vid}",
            "permission": perm.get(channel.strip().lower(), "?"),
            "output_bytes": _size(out_dir),
            "work_bytes": _size(work) if work.is_dir() else 0,
            "source_bytes": src.stat().st_size if src.is_file() else _size(work / "parts") if (work / "parts").is_dir() else 0,
            "clips": items,
        })
        missing = [str(i["id"]) for i in items if not i["thumbs"] and not i["render"]]
        auto_thumbs(vid, out_dir, missing)
        j = JOBS.get(f"thumbs:{vid}")
        sources[-1]["thumbs_busy"] = bool((j and j.status in ("queued", "running")) or _thumbs_locked(out_dir))
    return sources


# ---------- lixeira ----------

def _trash_item(item_id) -> Path:
    d = (TRASH / str(item_id)).resolve()
    if d.parent != TRASH.resolve() or not d.is_dir():
        raise ApiError("item não está mais na lixeira")
    return d


def delete(source, clip=None) -> dict:
    out_dir = _source_dir(source)
    info = _load(WORK / out_dir.name / "info.json", {})
    stamp = int(time.time() * 1000)
    TRASH.mkdir(exist_ok=True)
    if clip is None:
        item = TRASH / f"{stamp}_{out_dir.name}_all"
        item.mkdir()
        meta = {"kind": "source", "source": out_dir.name, "title": info.get("title") or out_dir.name,
                "clips": len(_load(out_dir / "results.json", {})), "deleted_at": stamp}
        _move(out_dir, item / "output")
    else:
        cid = str(int(clip))
        results_p = out_dir / "results.json"
        results = _load(results_p, {})
        if cid not in results:
            raise ApiError(f"corte {cid} não existe em {out_dir.name}")
        entry = results[cid]
        f = out_dir / Path(entry.get("file", "")).name
        clips = {str(c["id"]): c for c in _load(WORK / out_dir.name / "clips.json", {}).get("clips", [])}
        item = TRASH / f"{stamp}_{out_dir.name}_{cid}"
        item.mkdir()
        meta = {"kind": "clip", "source": out_dir.name, "clip": int(cid), "entry": entry,
                "file": f.name, "title": clips.get(cid, {}).get("title", f.stem),
                "source_title": info.get("title") or out_dir.name, "deleted_at": stamp}
        if f.exists():
            try:
                _move(f, item / f.name)
            except ApiError:
                item.rmdir()
                raise
        for capa in (out_dir / "capas").glob(f"{int(cid):02d}_*.jpg"):  # capas vão junto
            (item / "capas").mkdir(exist_ok=True)
            _move(capa, item / "capas" / capa.name)
        del results[cid]
        _save(results_p, results)
    _save(item / "meta.json", meta)
    return {"ok": True, "item": item.name}


SRC_RE = __import__("re").compile(r"^[A-Za-z0-9_-]{4,40}$")


def delete_video(vid) -> dict:
    """Everything of one source video goes to the trash together: cuts, covers, clips.md
    (output/<id>) and the download, transcript/captions, signals, clips.json (work/<id>)."""
    vid = str(vid)
    if not SRC_RE.match(vid):
        raise ApiError(f"vídeo inválido: {vid}")
    out_dir, work_dir = OUTPUT / vid, WORK / vid
    keys = [k for k in JOBS if k.split(":")[1:2] == [vid]]  # prepare/shorts/thumbs/render deste vídeo
    if not out_dir.is_dir() and not work_dir.is_dir():
        # só existe a tarefa (preparo cancelado/falho antes de criar a pasta): excluir = esquecer
        if not keys:
            raise ApiError("esse vídeo não existe mais")
        for k in keys:
            j = JOBS.pop(k)
            if j.status in ("queued", "running", "waiting"):
                j.cancel()
        save_jobs()
        return {"ok": True, "item": None, "bytes": 0}
    for key in keys:  # files in use by a running job can't move
        j = JOBS.get(key)
        if j and j.status in ("queued", "running", "waiting"):
            j.cancel()
            if j.proc:
                try:
                    j.proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
    save_jobs()
    info = _load(work_dir / "info.json", {})
    stamp = int(time.time() * 1000)
    TRASH.mkdir(exist_ok=True)
    item = TRASH / f"{stamp}_{vid}_video"
    item.mkdir()
    meta = {"kind": "video", "source": vid, "title": info.get("title") or vid,
            "clips": len(_load(out_dir / "results.json", {})), "deleted_at": stamp,
            "has_output": out_dir.is_dir(), "has_work": work_dir.is_dir()}
    _save(item / "meta.json", meta)
    try:
        if out_dir.is_dir():
            _move(out_dir, item / "output")
        if work_dir.is_dir():
            _move(work_dir, item / "work")
        for key in keys:  # a tarefa antiga manteria o card em "Seus vídeos"
            JOBS.pop(key, None)
        save_jobs()
    except ApiError:
        # roll back what already moved, so nothing ends up half-deleted
        if (item / "output").exists() and not out_dir.exists():
            _move(item / "output", out_dir)
        shutil.rmtree(item, ignore_errors=True)
        raise
    return {"ok": True, "item": item.name, "bytes": _size(item)}


def restore(item_id) -> dict:
    item = _trash_item(item_id)
    meta = _load(item / "meta.json", {})
    src = str(meta.get("source", ""))
    target = (OUTPUT / src).resolve()
    if target.parent != OUTPUT.resolve() or not src or src.startswith("."):
        raise ApiError("item da lixeira corrompido (meta.json)")
    if meta.get("kind") == "video":
        wtarget = WORK / src
        if (item / "output").exists() and target.exists():
            raise ApiError(f"output/{src} já existe (foi renderizado de novo); apague essa versão antes")
        if (item / "work").exists() and wtarget.exists():
            raise ApiError(f"work/{src} já existe (foi baixado de novo); apague essa versão antes")
        if (item / "output").exists():
            _move(item / "output", target)
        if (item / "work").exists():
            _move(item / "work", wtarget)
    elif meta.get("kind") == "source":
        if target.exists():
            raise ApiError(f"output/{src} já existe (foi renderizado de novo); apague essa versão antes")
        _move(item / "output", target)
        if (item / "clips.json").is_file() and (WORK / src).is_dir():  # veio de "gerar cortes de novo"
            cp = WORK / src / "clips.json"
            if cp.is_file():
                shutil.copy2(cp, WORK / src / "clips.regen.json")
            shutil.copy2(item / "clips.json", cp)
    else:
        target.mkdir(exist_ok=True)
        f = item / meta["file"]
        if f.exists():
            if (target / meta["file"]).exists():
                raise ApiError(f"já existe um arquivo {meta['file']} em output/{src}")
            _move(f, target / meta["file"])
        results_p = target / "results.json"
        results = _load(results_p, {})
        results[str(meta["clip"])] = meta["entry"]
        _save(results_p, results)
        if (item / "capas").is_dir():
            (target / "capas").mkdir(exist_ok=True)
            for capa in (item / "capas").iterdir():
                _move(capa, target / "capas" / capa.name)
    shutil.rmtree(item, ignore_errors=True)
    return {"ok": True, "source": src, "clip": meta.get("clip")}


def trash_list() -> dict:
    items = []
    if TRASH.is_dir():
        for d in sorted(TRASH.iterdir(), reverse=True):
            if d.is_dir():
                meta = _load(d / "meta.json", {})
                items.append({**{k: v for k, v in meta.items() if k != "entry"},
                              "id": d.name, "bytes": _size(d),
                              "files": sum(1 for f in d.rglob("*") if f.is_file() and f.name != "meta.json")})
    return {"items": items, "bytes": sum(i["bytes"] for i in items),
            "files": sum(i["files"] for i in items)}


def trash_empty() -> dict:
    t = trash_list()
    if TRASH.is_dir():
        shutil.rmtree(TRASH)
    return {"ok": True, "freed": t["bytes"], "files": t["files"]}


def delete_work(source) -> dict:
    d = _work_dir(source)
    if not d.is_dir():
        return {"ok": True, "freed": 0}
    freed = _size(d)
    shutil.rmtree(d)
    return {"ok": True, "freed": freed}


def set_status(source, clip, value) -> dict:
    if value not in STATES:
        raise ApiError(f"estado inválido: {value}")
    out_dir = _source_dir(source)
    status = load_status(out_dir)
    status[str(int(clip))] = value
    save_status(out_dir, status)
    return {"ok": True}


def set_kind(source, clip, value) -> dict:
    if value not in KINDS:
        raise ApiError(f"tipo inválido: {value}")
    out_dir = _source_dir(source)
    p = out_dir / "kind.json"
    kinds = _load(p, {})
    kinds[str(int(clip))] = value
    _save(p, kinds)
    return {"ok": True}


# ---------- jobs (discover.py / prepare.py em segundo plano) ----------

PY = sys.executable
PIPE = Path(__file__).resolve().parent
DISCOVER_DIR = WORK / "discover"
VID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# Modo eco (padrão; SHORTS_ECO=0 desliga): tarefas em prioridade baixa (o Windows dá a vez para
# o que você está usando; ffmpeg/claude herdam), metade dos núcleos e uma tarefa pesada por vez.
ECO = os.environ.get("SHORTS_ECO", "1") != "0"
ECO_THREADS = max(1, (os.cpu_count() or 4) // 2)
JOB_FLAGS = NO_WINDOW | (getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) if ECO else 0)


class Job:
    def __init__(self, key: str, kind: str, cmd: list[str], title: str = "", *,
                 logfile: Path | None = None, parse=None, on_done=None, meta: dict | None = None):
        self.key, self.kind, self.cmd, self.title = key, kind, cmd, title
        self.group = GROUPS.get(kind, kind)
        self.logfile, self.parse, self.on_done = logfile, parse, on_done
        self.meta = meta or {}
        self.lines: deque[str] = deque(maxlen=400)
        self.status = "queued"
        self.started = self.ended = None
        self.rc = None
        self.proc: subprocess.Popen | None = None
        self.pid: int | None = None
        self.result_ok: bool | None = None  # set by a parser that sees an explicit final verdict
        self.attempt = 0
        self.bot = False
        self.limited = False  # Claude usage limit hit (/shorts): waits for the reset and runs again
        self.limit_reset: float | None = None
        self.retry_at: float | None = None
        self.timer: threading.Timer | None = None
        self.cookies_mtime = _cookies_mtime()

    def start(self) -> None:
        self.attempt += 1
        self.bot, self.retry_at, self.rc, self.ended, self.result_ok = False, None, None, None, None
        self.limited, self.limit_reset = False, None
        self.cookies_mtime = _cookies_mtime()
        if self.attempt > 1:
            self.lines.append(f"— nova tentativa ({self.attempt}/{MAX_TRIES}) —")
        env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8",
               "SHORTS_GALLERY_JOB": "1"}  # common.track_run: the gallery already tracks this one
        if ECO:
            n = str(ECO_THREADS)
            env.update(SHORTS_THREADS=n, OMP_NUM_THREADS=n, OPENBLAS_NUM_THREADS=n, MKL_NUM_THREADS=n)
        if self.logfile:  # output goes to a file: the process survives a gallery restart and can be re-attached
            self.logfile.parent.mkdir(parents=True, exist_ok=True)
            with open(self.logfile, "wb") as fh:
                self.proc = subprocess.Popen(self.cmd, cwd=ROOT, env=env, stdout=fh,
                                             stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                             creationflags=JOB_FLAGS)
            target = self._tail
        else:
            self.proc = subprocess.Popen(self.cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                         creationflags=JOB_FLAGS)
            target = self._read
        self.pid = self.proc.pid
        self.status, self.started = "running", time.time()
        threading.Thread(target=target, daemon=True).start()
        save_jobs()

    def attach(self, pid: int) -> None:
        """Follow a process started by a previous gallery (its output is in self.logfile)."""
        self.pid, self.status, self.started = pid, "running", time.time()
        threading.Thread(target=self._tail, daemon=True).start()

    def _emit(self, raw: bytes) -> None:
        line = raw.decode("utf-8", "replace")
        if not line.strip():
            return
        if self.parse:
            try:
                self.lines.extend(self.parse(self, line))
            except Exception as e:  # a parser bug must not kill the job watcher
                self.lines.append(f"(linha ilegível: {e})")
        else:
            self.lines.append(line)

    def alive(self) -> bool:
        if self.proc:
            return self.proc.poll() is None
        return _pid_alive(self.pid)

    def _read(self) -> None:
        buf = b""
        while chunk := self.proc.stdout.read1(4096) if hasattr(self.proc.stdout, "read1") else self.proc.stdout.read(4096):
            buf += chunk
            *parts, buf = re.split(rb"[\r\n]+", buf)
            for line in parts:
                self._emit(line)
        self._emit(buf)
        self._finish(self.proc.wait())

    def _tail(self) -> None:
        buf = b""
        try:
            fh = open(self.logfile, "rb")
        except OSError:
            fh = None
        while True:
            chunk = fh.read(65536) if fh else b""
            if chunk:
                buf += chunk
                *parts, buf = re.split(rb"[\r\n]+", buf)
                for line in parts:
                    self._emit(line)
                continue
            if not self.alive():
                rest = fh.read() if fh else b""
                for line in re.split(rb"[\r\n]+", buf + rest):
                    self._emit(line)
                break
            time.sleep(0.5)
        if fh:
            fh.close()
        self._finish(self.proc.wait() if self.proc else (0 if self.result_ok else 1))

    def _finish(self, rc: int) -> None:
        if self.result_ok is False and rc == 0:
            rc = 1
        self.rc = rc
        self.ended = time.time()
        recent = list(self.lines)[-40:]
        self.bot = self.rc != 0 and any(BOT_MARK in l or "pediu login" in l for l in recent)
        if self.status != "cancelled":
            self.status = "ok" if self.rc == 0 else "error"
            if self.bot:
                LAST_BOT.update(time=self.ended, cookies_mtime=_cookies_mtime())
                if self.kind == "prepare" and self.attempt < MAX_TRIES:
                    self.wait(RETRY_DELAYS[self.attempt - 1])
            elif self.limited and self.rc != 0 and self.attempt < LIMIT_TRIES:
                # limite de 5 h / semanal do Claude: roda de novo logo depois do reset
                reset = self.limit_reset or (time.time() + 30 * 60)
                self.wait(max(60.0, reset - time.time() + 90), note=False)
                self.lines.append("Limite de uso do Claude atingido. Gera de novo sozinho às "
                                  f"{time.strftime('%H:%M', time.localtime(self.retry_at))}.")
            if self.on_done and self.status in ("ok", "error"):
                try:
                    self.on_done(self)
                except Exception as e:
                    self.lines.append(f"(erro ao finalizar: {e})")
        save_jobs()
        _next_prepare()

    def wait(self, delay: float, note: bool = True) -> None:
        """Blocked by YouTube: try again later by itself (or right away if new cookies show up)."""
        self.status, self.retry_at = "waiting", time.time() + delay
        if note:
            self.lines.append(f"Bloqueado pelo YouTube. Nova tentativa automática em {int(delay // 60)} min "
                              "(ou na hora, se você salvar um cookies.txt novo).")
        self.timer = threading.Timer(delay, self.requeue)
        self.timer.daemon = True
        self.timer.start()

    def requeue(self) -> None:
        if self.timer:
            self.timer.cancel()
            self.timer = None
        if self.status == "waiting":
            self.status, self.retry_at = "queued", None
            save_jobs()
            _next_prepare()

    def cancel(self) -> None:
        if self.timer:
            self.timer.cancel()
            self.timer = None
        if self.status in ("queued", "waiting"):
            self.status, self.ended = "cancelled", time.time()
            save_jobs()
            return
        if self.pid and self.alive():
            self.status = "cancelled"
            if os.name == "nt":  # kill the whole tree (yt-dlp, ffmpeg, claude → python)
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.pid)],
                               capture_output=True, creationflags=NO_WINDOW)
            elif self.proc:
                self.proc.kill()
            else:
                os.kill(int(self.pid), 9)

    def reason(self) -> str | None:
        """Why a failed job failed, in one plain line: the script's own "ERRO: ..." line, or the
        exception at the end of a traceback translated (the last raw line is often just
        `SomeError: failed to load cookies`)."""
        if self.status != "error":
            return None
        lines = list(self.lines)[-60:]
        for l in reversed(lines):
            m = re.search(r"\bERRO:\s*(.+)", l)
            if m:
                return m[1].strip()[:240]
        exc = next((l for l in reversed(lines) if re.match(r"^[\w.]+(Error|Exception)\b", l.strip())), None)
        if exc:
            return _plain_error(exc)
        return None

    def summary(self, tail: int = 1) -> dict:
        prog = None
        if self.status == "running":
            prog = PROGRESS.get(self.kind, lambda _l: None)(self.lines)
        return {"key": self.key, "kind": self.kind, "title": self.title, "status": self.status,
                "started": self.started, "ended": self.ended, "rc": self.rc,
                "lines": list(self.lines)[-tail:], "bot": self.bot, "limited": self.limited,
                "attempt": self.attempt, "max_tries": MAX_TRIES, "retry_at": self.retry_at,
                "vid": self.meta.get("vid"), "clip": self.meta.get("clip"), "progress": prog,
                "then_shorts": bool(self.meta.get("then_shorts")),
                "reason": self.reason()}


def _plain_error(line: str) -> str:
    """Last line of a Python traceback → something a person can act on."""
    s = line.strip()
    if "CookieLoadError" in s or "Netscape format" in s:
        return "cookies.txt ilegível — exporte de novo (formato Netscape)"
    if BOT_MARK in s:
        return "o YouTube pediu login (anti-robô)"
    if re.search(r"getaddrinfo|NameResolution|ConnectionError|ConnectionReset|RemoteDisconnected|"
                 r"Network is unreachable", s, re.I):
        return "sem conexão com a internet"
    if re.search(r"timed? ?out", s, re.I):
        return "demorou demais para responder (timeout)"
    if re.search(r"HTTP Error 429|Too Many Requests", s):
        return "muitas requisições seguidas (429) — espere um pouco"
    if "JSONDecodeError" in s:
        return "arquivo JSON com erro de sintaxe"
    if re.search(r"MemoryError|out of memory", s, re.I):
        return "faltou memória"
    if "No space left" in s or "Errno 28" in s:
        return "disco cheio"
    if "PermissionError" in s:
        return "arquivo em uso ou sem permissão: " + s.split(":", 1)[-1].strip()[:160]
    return s[:240]


DL_RE = re.compile(r"\[download\] (?P<name>[^:]+): +(?P<pct>\d+)% de (?P<size>[^·]+)·[^·]+·\s*(?:faltam|ETA) (?P<left>\S+)")
TR_RE = re.compile(r"\[transcribe\] (?P<a>[\d:.]+) / (?P<b>[\d:.]+)")
# fatia da barra geral de cada fase do prepare.py
PHASES = {"video": (0, 70, "Baixando vídeo"), "audio": (70, 80, "Baixando áudio"),
          "source": (0, 80, "Baixando"), "merge": (80, 82, "Juntando vídeo e áudio"),
          "model": (82, 84, "Carregando o Whisper"), "transcribe": (84, 100, "Transcrevendo")}
# live longa (prepare.py baixa só o áudio): quase todo o tempo é a transcrição
PHASES_LIVE = {**PHASES, "audio": (0, 15, "Baixando áudio da live"), "source": (0, 15, "Baixando áudio da live"),
               "model": (15, 17, "Carregando o Whisper"), "transcribe": (17, 100, "Transcrevendo a live")}


def _secs(ts: str) -> float:
    out = 0.0
    for part in ts.split(":"):
        out = out * 60 + float(part or 0)
    return out


def _left(s: str) -> str:
    if s.endswith("s") and s[:-1].isdigit():  # old format: "860s"
        n = int(s[:-1])
        return f"{n // 60}:{n % 60:02d}"
    return "" if s == "?" else s


def prepare_progress(lines) -> dict | None:
    """Where prepare.py is, from its log: phase, % of the phase, % overall, time left."""
    lines = list(lines)
    table = PHASES_LIVE if any("live longa" in ln for ln in lines[:40]) else PHASES
    for line in reversed(lines):
        if line.startswith("— "):
            return None  # new attempt just started: nothing yet
        m = TR_RE.search(line)
        if m:
            b = _secs(m["b"]) or 1
            pct = min(100, int(_secs(m["a"]) * 100 / b))
            phase = "transcribe"
            left = ""
        elif (m := DL_RE.search(line)):
            name, pct = m["name"].strip(), int(m["pct"])
            phase = "video" if name.startswith("video") else "audio" if name.startswith("audio") else "source"
            left = _left(m["left"])
        elif "juntando vídeo" in line:
            phase, pct, left = "merge", 0, ""
        elif "[transcribe] modelo=" in line:
            phase, pct, left = "model", 0, ""
        elif "[download] pronto" in line:
            phase, pct, left = "model", 0, ""
        else:
            continue
        lo, hi, label = table[phase]
        return {"phase": phase, "label": label, "pct": pct, "left": left,
                "overall": round(lo + (hi - lo) * pct / 100)}
    return None


KEEP_RE = re.compile(r"^\s*(\d+)/(\d+)\s*$")  # render.py: "  12/40" per rendered stretch


def render_progress(lines) -> dict | None:
    for line in reversed(lines):
        if (m := KEEP_RE.match(line)):
            a, b = int(m[1]), int(m[2]) or 1
            return {"label": "Renderizando", "pct": min(100, a * 100 // b), "overall": min(95, a * 90 // b)}
        if "[capas]" in line or "[capa " in line:
            return {"label": "Escolhendo capas", "pct": None, "overall": 96}
        if "analisando rostos" in line:
            return {"label": "Analisando rostos", "pct": None, "overall": 3}
        if "[trecho] baixando" in line:
            return {"label": "Baixando o trecho da live em HD", "pct": None, "overall": 2}
    return {"label": "Começando", "pct": None, "overall": 1}


# etapas do /shorts, na ordem; a primeira linha do log que bate com cada uma avança a etapa
SHORTS_STEPS = (("Baixando", "preparar"), ("Lendo", "ler"), ("Escrevendo clips.json", "escolher"),
                ("Renderizando", "renderizar"), ("Conferindo", "conferir"))


def shorts_progress(lines) -> dict | None:
    stage = 0
    label = ""
    for line in lines:
        for i, (mark, _n) in enumerate(SHORTS_STEPS):
            if line.startswith(mark) or (mark == "Escrevendo clips.json" and "clips.json" in line and line.startswith(("Escrevendo", "Ajustando"))):
                stage = max(stage, i)
        if not line.startswith(("»", "—")):
            label = line
    return {"label": label or "Começando", "stage": stage, "steps": [n for _m, n in SHORTS_STEPS]}


PROGRESS = {"prepare": prepare_progress, "render": render_progress, "shorts": shorts_progress}
GROUPS = {"shorts": "gpu", "render": "gpu"}  # mesma fila: os dois usam a GPU (rostos + NVENC)


JOBS: dict[str, Job] = {}
JOBS_LOCK = threading.Lock()
MAX_TRIES = 3
LIMIT_TRIES = 4  # /shorts: tentativas seguidas barradas pelo limite de uso do Claude
RETRY_DELAYS = (20 * 60, 60 * 60)  # minutes until the 2nd and 3rd tries
BOT_MARK = "Sign in to confirm"
LAST_BOT: dict = {}  # last anti-bot refusal: {time, cookies_mtime}


JOBS_FILE = WORK / ".jobs.json"  # preparos pendentes: sobrevivem a um reinício da galeria


def _pid_is_python(pid) -> bool:
    if not pid:
        return False
    if os.name != "nt":
        try:
            os.kill(int(pid), 0)
            return True
        except OSError:
            return False
    out = subprocess.run(["tasklist", "/FI", f"PID eq {int(pid)}", "/FO", "CSV", "/NH"],
                         capture_output=True, text=True, creationflags=NO_WINDOW).stdout
    return "python" in out.lower()


def _pid_alive(pid) -> bool:
    if not pid:
        return False
    if os.name != "nt":
        try:
            os.kill(int(pid), 0)
            return True
        except OSError:
            return False
    out = subprocess.run(["tasklist", "/FI", f"PID eq {int(pid)}", "/FO", "CSV", "/NH"],
                         capture_output=True, text=True, creationflags=NO_WINDOW).stdout
    return f'"{int(pid)}"' in out


def _jobs_owner() -> int | None:
    """PID of the gallery that owns work/.jobs.json, if that gallery is still alive."""
    d = _load(JOBS_FILE, None)
    owner = d.get("owner") if isinstance(d, dict) else None
    return owner if owner and _pid_is_python(owner) else None


def _owns_jobs() -> bool:
    """Only one gallery manages pending prepares. A second one (another port, a test) must not
    touch them: it would 'resume' — and kill — downloads that are alive in the first one."""
    owner = _jobs_owner()
    return owner is None or owner == os.getpid()


def save_jobs() -> None:
    if not _owns_jobs():
        return
    pend = [{"key": j.key, "kind": j.kind, "cmd": j.cmd, "title": j.title, "status": j.status,
             "attempt": j.attempt, "retry_at": j.retry_at, "meta": j.meta, "limited": j.limited,
             "logfile": str(j.logfile) if j.logfile else None,
             "pid": j.pid if j.status == "running" else None}
            for j in list(JOBS.values()) if j.kind in PERSIST and j.status in ("queued", "running", "waiting")]
    try:
        WORK.mkdir(exist_ok=True)
        if pend:
            _save(JOBS_FILE, {"owner": os.getpid(), "jobs": pend})
        else:
            JOBS_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def _kill_orphan(pid) -> None:
    """A prepare.py left running by a gallery that died would fight the resumed one for the files."""
    if not pid or os.name != "nt":
        return
    if _pid_is_python(pid):
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(int(pid))],
                       capture_output=True, creationflags=NO_WINDOW)


def restore_jobs() -> int:
    if not _owns_jobs():  # another gallery is alive and managing these prepares: hands off
        return 0
    data = _load(JOBS_FILE, [])
    saved = data.get("jobs", []) if isinstance(data, dict) else data  # old format: plain list
    for d in saved:
        kind = d.get("kind") or str(d.get("key", "")).split(":")[0]
        if kind not in PERSIST or not d.get("cmd"):
            continue
        if kind != "prepare":
            _restore_other(kind, d)
            continue
        _kill_orphan(d.get("pid"))
        j = Job(d["key"], "prepare", d["cmd"], d.get("title", ""), meta=d.get("meta"),
                on_done=_after_prepare)
        j.attempt = max(0, int(d.get("attempt") or 1) - 1)  # start() counts the same attempt again
        j.lines.append("— retomado depois de reiniciar a galeria (continua de onde parou) —")
        JOBS[j.key] = j
        if d.get("status") == "waiting" and d.get("retry_at"):
            j.attempt += 1
            j.wait(max(5.0, d["retry_at"] - time.time()), note=False)
    _next_prepare()
    save_jobs()
    return len(saved)


PERSIST = ("prepare", "shorts", "render")


def _restore_other(kind: str, d: dict) -> None:
    """/shorts and render jobs write to a log file: if the process is still alive, follow it
    again; if it died with the old gallery, a render just runs again, a /shorts is marked
    interrupted (re-running it costs a whole Claude session: the user decides)."""
    meta = d.get("meta") or {}
    vid = meta.get("vid")
    if not vid or not SRC_RE.match(str(vid)):
        return
    j = shorts_job(vid, bool(meta.get("avoid"))) if kind == "shorts" else render_job(vid, int(meta.get("clip") or 0))
    j.cmd, j.title = d["cmd"], d.get("title") or j.title
    JOBS[j.key] = j
    if d.get("status") == "running":
        if d.get("pid") and _pid_alive(d["pid"]) and j.logfile and j.logfile.exists():
            j.lines.append("— acompanhando de novo depois de reiniciar a galeria —")
            j.attach(int(d["pid"]))
        elif kind == "render":
            j.lines.append("— a galeria reiniciou no meio: renderizando de novo —")
        else:
            j.status, j.ended, j.rc = "error", time.time(), -1
            j.lines.append("Interrompido: a galeria fechou no meio da geração. Clique em Gerar cortes de novo.")
    elif d.get("status") == "waiting" and d.get("retry_at"):  # esperando o limite do Claude
        j.attempt, j.limited = int(d.get("attempt") or 1), bool(d.get("limited"))
        j.wait(max(5.0, d["retry_at"] - time.time()), note=False)
        j.lines.append("Esperando o limite de uso do Claude: gera de novo sozinho às "
                       f"{time.strftime('%H:%M', time.localtime(j.retry_at))}.")


def _cookies_mtime() -> float:
    try:
        return COOKIES_FILE.stat().st_mtime
    except OSError:
        return 0.0


def _wake_on_new_cookies() -> None:
    """A fresh cookies.txt is the fix for the block: retry waiting jobs immediately."""
    m = _cookies_mtime()
    for j in list(JOBS.values()):
        if j.status == "waiting" and not j.limited and m > j.cookies_mtime:
            j.requeue()


def health() -> dict:
    st = cookies_status()
    # cookies present, but YouTube refused anyway after they were saved → they were rejected
    if LAST_BOT and st.get("mode") == "file" and LAST_BOT.get("cookies_mtime") == st.get("mtime"):
        st["rejected"] = True
    st["last_bot"] = LAST_BOT.get("time")
    return {"cookies": st}


SERIAL = ("prepare", "thumbs", "gpu")  # uma tarefa de cada fila por vez (GPU / CPU pesada)


def _next_prepare() -> None:
    with JOBS_LOCK:
        for group in SERIAL:
            # eco: preparo, capas e GPU não rodam juntos (somados estouravam a memória)
            busy = SERIAL if ECO else (group,)
            if any(j.group in busy and j.status == "running" for j in JOBS.values()):
                continue
            nxt = next((j for j in JOBS.values() if j.group == group and j.status == "queued"), None)
            if nxt:
                nxt.start()


def _add_job(job: Job) -> dict:
    with JOBS_LOCK:
        old = JOBS.get(job.key)
        if old and old.status in ("queued", "running", "waiting"):
            raise ApiError("isso já está na fila")
        JOBS[job.key] = job
        if job.group not in SERIAL:
            job.start()
    save_jobs()
    if job.group in SERIAL:
        _next_prepare()
    return {"ok": True, "job": job.summary()}


# ---------- prepare.py/render.py rodados fora da galeria (terminal, /shorts no chat) ----------
RUNS_DIR = WORK / ".runs"   # common.track_run: <pid>.json (marcador) + <pid>.log (cópia da saída)
EXT_KEEP = 3600             # terminados continuam visíveis por 1 h
_EXT: dict = {"t": 0.0, "jobs": {}}
_EXT_LOCK = threading.Lock()


def _tail_lines(path: Path, n: int = 400) -> list[str]:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - 96 * 1024))
            data = fh.read().decode("utf-8", "replace")
    except OSError:
        return []
    return [ln.rstrip() for ln in re.split(r"[\r\n]+", data) if ln.strip()][-n:]


def external_jobs() -> dict[str, Job]:
    """Runs started by hand show up as jobs (read-only, cancel = kill). Cached ~3 s: tasklist is slow."""
    with _EXT_LOCK:
        now = time.time()
        if now - _EXT["t"] < 3:
            return _EXT["jobs"]
        out: dict[str, Job] = {}
        for f in RUNS_DIR.glob("*.json") if RUNS_DIR.is_dir() else []:
            d = _load(f, None)
            if not isinstance(d, dict) or not d.get("pid"):
                continue
            log = RUNS_DIR / str(d.get("log") or f"{d['pid']}.log")
            alive = not d.get("ended") and _pid_alive(d["pid"])
            ended = d.get("ended") or (log.stat().st_mtime if log.is_file() else f.stat().st_mtime)
            if not alive and now - ended > EXT_KEEP:
                f.unlink(missing_ok=True)
                log.unlink(missing_ok=True)
                continue
            vid = d.get("vid")
            title = d.get("title") or vid or "?"
            j = Job(f"ext:{d['pid']}", d.get("kind") or "prepare", [], f"{title} · pelo terminal",
                    meta={"vid": vid, "external": True})
            j.lines.extend(_tail_lines(log))
            j.started, j.pid = d.get("started"), d["pid"]
            if alive:
                j.status = "running"
            else:
                ok = any("PRONTO" in ln for ln in list(j.lines)[-40:])
                j.status, j.rc, j.ended = ("ok" if ok else "error"), (0 if ok else 1), ended
            out[j.key] = j
        _EXT.update(t=now, jobs=out)
        return out


def _all_jobs() -> list[Job]:
    return [*JOBS.values(), *external_jobs().values()]


def jobs_list() -> dict:
    return {"jobs": [j.summary(tail=1) for j in sorted(_all_jobs(), key=lambda j: j.started or 9e18, reverse=True)]}


def job_log(key: str) -> dict:
    j = JOBS.get(key) or external_jobs().get(key)
    if not j:
        raise ApiError("tarefa não encontrada")
    return j.summary(tail=400)


def job_retry(key: str) -> dict:
    j = JOBS.get(key)
    if j and j.kind == "discover" and j.status in ("error", "cancelled"):
        return _add_job(Job(j.key, j.kind, j.cmd, j.title))  # mesma busca, mesmos temas
    if not j or j.status != "waiting":
        raise ApiError("essa tarefa não está esperando nova tentativa")
    j.requeue()
    return {"ok": True}


def job_cancel(key: str) -> dict:
    ext = external_jobs().get(key)
    if ext and ext.status == "running":
        _kill_orphan(ext.pid)
        _EXT["t"] = 0.0
        return {"ok": True}
    j = JOBS.get(key)
    if not j:
        raise ApiError("tarefa não encontrada")
    j.cancel()
    _next_prepare()
    return {"ok": True}


def _thumbs_locked(out_dir: Path) -> bool:
    """thumbs.py running for this folder (e.g. at the end of render.py)?"""
    lock = out_dir / ".thumbs.lock"
    if not lock.exists():
        return False
    if time.time() - lock.stat().st_mtime > 30 * 60:  # stale: process died without cleaning up
        return False
    try:
        pid = int(lock.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return True
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                             capture_output=True, text=True, creationflags=NO_WINDOW).stdout
        return "python" in out.lower()
    return True


def thumbs_run(source, clip=None) -> dict:
    out_dir = _source_dir(source)
    if _thumbs_locked(out_dir):
        raise ApiError("as capas deste vídeo já estão sendo geradas")
    cmd = [PY, str(PIPE / "thumbs.py"), str(out_dir)]
    if clip is not None:
        cmd += ["--only", str(int(clip))]
    return _add_job(Job(f"thumbs:{out_dir.name}", "thumbs", cmd, "Gerando capas"))


def auto_thumbs(vid: str, out_dir: Path, missing: list[str]) -> None:
    """Clips without covers get them generated in the background, once."""
    if not missing or _thumbs_locked(out_dir):
        return
    j = JOBS.get(f"thumbs:{vid}")
    if j and (j.status in ("queued", "running") or (j.ended and time.time() - j.ended < 10 * 60)):
        return  # already doing it, or just tried (don't loop on a clip that fails)
    try:
        thumbs_run(vid, int(missing[0]) if len(missing) == 1 else None)
    except ApiError:
        pass


def discover_run(days=None, pid=None, title="Buscar vídeos em alta") -> dict:
    """Search of one profile (default: the active one) → work/discover/<profile>/."""
    cfg = _channels_cfg()
    p = _profile(cfg, pid)
    cmd = [PY, str(PIPE / "discover.py"), "--profile", p["id"]]
    if days:
        cmd += ["--days", str(int(days))]
    if title == "Buscar vídeos em alta":
        title += f": {p['name']}"
    return _add_job(Job(f"discover:{p['id']}", "discover", cmd, title))


URL_ID_RE = re.compile(r"(?:[?&]v=|youtu\.be/|/shorts/|/live/|/embed/|/v/)([A-Za-z0-9_-]{11})")


def parse_vid(s) -> str:
    """Video id from a pasted YouTube link (watch, youtu.be, shorts, live, embed) or a bare id."""
    s = str(s or "").strip()
    if VID_RE.match(s):
        return s
    m = URL_ID_RE.search(s)
    if not m:
        raise ApiError("não reconheci um link do YouTube (ex.: https://www.youtube.com/watch?v=…)")
    return m[1]


def _after_prepare(job: Job) -> None:
    """Prepare with "e gerar cortes": hand the video straight to /shorts."""
    if job.status == "ok" and job.meta.get("then_shorts"):
        vid = job.meta.get("vid") or job.key.split(":", 1)[1]
        try:
            shorts_run(vid)
            job.lines.append("Pronto. Gerando os cortes com o Claude…")
        except ApiError as e:
            job.lines.append(f"Não deu para gerar os cortes: {e}")


def set_video_profile(vid, pid=None) -> dict:
    """Which profile (= channel of yours) this video belongs to (default: the active one);
    /shorts follows that profile's text and the video shows only in its lists."""
    vid = parse_vid(vid)
    p = active_profile(_channels_cfg(), pid or None)
    if p is None:
        if pid:
            raise ApiError(f"perfil desconhecido: {pid}")
        return {"ok": True}
    write_video_theme(vid, p)
    return {"ok": True, "profile": p["id"]}


def prepare_run(vid=None, title="", max_height=None, url=None, then_shorts=False) -> dict:
    vid = parse_vid(url if url else vid)
    if not video_theme_id(vid) or not (WORK / vid / "words.json").exists():
        set_video_profile(vid)  # vídeo novo entra no perfil ativo
    if (WORK / vid / "words.json").exists():  # already prepared: nothing to download
        if then_shorts:
            return shorts_run(vid)
        raise ApiError("esse vídeo já está baixado e transcrito")
    cmd = [PY, str(PIPE / "prepare.py"), f"https://www.youtube.com/watch?v={vid}"]
    if max_height:
        cmd += ["--max-height", str(int(max_height))]
    return _add_job(Job(f"prepare:{vid}", "prepare", cmd, str(title or "")[:120] or vid,
                        meta={"vid": vid, "then_shorts": bool(then_shorts)}, on_done=_after_prepare))


# ---------- gerar cortes: Claude Code em modo headless roda a skill /shorts ----------

SHORTS_TOOLS = ",".join([
    "Read", "Write", "Edit", "Glob", "Grep", "Skill", "TodoWrite",
    "Bash(.venv/Scripts/python.exe:*)", "Bash(.venv/Scripts/python.exe *)",
    "Bash(./.venv/Scripts/python.exe *)", "Bash(.venv\\Scripts\\python.exe *)",
])
SHORTS_NOTE = (
    "Você está rodando sem usuário, chamado pela galeria (mesa de corte). Não faça perguntas: "
    "decida sozinho e vá até o fim do fluxo da skill /shorts (preparar se faltar, ler, escolher, "
    "escrever work/<id>/clips.json, renderizar, controle de qualidade). Chame o Python sempre pela "
    "ferramenta Bash exatamente como `.venv/Scripts/python.exe pipeline/<script>.py ...`, a partir "
    "da raiz, sem cd, sem pipes e sem redirecionamentos (outros comandos são negados). Nunca rode "
    "nada em segundo plano (run_in_background): a sessão encerra antes de terminar. Renderize um "
    "corte por vez, em primeiro plano, com `render.py work/<id> --only N` e timeout 600000 (todos "
    "de uma vez passam do limite de 10 min do Bash). Não abra a "
    "galeria e não mexa em output/<id>/status.json. No fim, responda só com o resumo do passo 8 "
    "em PT-BR normal (frases completas)."
)


def _short_cmd(cmd: str) -> str:
    for mark, label in (("prepare.py", "Baixando e transcrevendo"), ("render.py", "Renderizando cortes"),
                        ("frames.py", "Conferindo quadros"), ("thumbs.py", "Escolhendo capas")):
        if mark in cmd:
            m = re.search(r"--only\s+([\d,]+)", cmd)
            return label + (f" ({m[1]})" if m and mark == "render.py" else "")
    return "Comando: " + cmd.strip().splitlines()[0][:110]


def _tool_line(name: str, inp: dict) -> list[str]:
    fname = Path(str(inp.get("file_path") or inp.get("path") or "")).name
    if name in ("Bash", "PowerShell"):
        return [_short_cmd(str(inp.get("command", "")))]
    if name == "Read":
        return [f"Lendo {fname}"]
    if name == "Write":
        return [f"Escrevendo {fname}"]
    if name == "Edit":
        return [f"Ajustando {fname}"]
    if name == "Skill":
        return [f"Abrindo a skill /{inp.get('skill', '')}"]
    if name in ("TodoWrite",):
        return []
    return [f"{name}"]


def shorts_parse(job: Job, line: str) -> list[str]:
    """claude --output-format stream-json → readable log lines."""
    try:
        ev = json.loads(line)
    except ValueError:
        return [line]
    t, out = ev.get("type"), []
    if ev.get("error") == "rate_limit" or ev.get("api_error_status") == 429:
        job.limited = True
        info = (ev.get("api_error_params") or {}).get("rate_limit_info") or {}
        if info.get("resetsAt"):
            job.limit_reset = float(info["resetsAt"])
    if t == "system" and ev.get("subtype") == "init":
        out.append(f"Claude iniciado ({ev.get('model', '')})")
        vid = job.meta.get("vid")
        if vid:  # relatório velho não pode passar por resultado desta rodada
            (WORK / vid / "shorts_report.md").unlink(missing_ok=True)
    elif t == "assistant":
        for b in (ev.get("message") or {}).get("content") or []:
            if b.get("type") == "text" and str(b.get("text", "")).strip():
                out.append("» " + str(b["text"]).strip().splitlines()[0][:220])
            elif b.get("type") == "tool_use":
                out += _tool_line(str(b.get("name")), b.get("input") or {})
    elif t == "user":
        for b in (ev.get("message") or {}).get("content") or []:
            if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("is_error"):
                txt = b.get("content")
                txt = txt if isinstance(txt, str) else json.dumps(txt, ensure_ascii=False)
                out.append("  ! " + txt.strip().splitlines()[0][:200] if txt.strip() else "  ! erro")
    elif t == "result":
        job.result_ok = ev.get("subtype") == "success" and not ev.get("is_error")
        report = str(ev.get("result") or "").strip()
        cost = ev.get("total_cost_usd")
        out.append("— resumo do Claude —" + (f" (custo estimado US$ {cost:.2f})" if cost else ""))
        out += report.splitlines() or ["(sem resumo)"]
        vid = job.meta.get("vid")
        if vid and report and job.result_ok:  # erro (limite, falha de API) não vira relatório
            try:
                (WORK / vid / "shorts_report.md").write_text(report + "\n", encoding="utf-8")
            except OSError:
                pass
    return out


def shorts_job(vid: str, avoid: bool = False) -> Job:
    claude = shutil.which("claude") or shutil.which("claude.exe") or "claude"
    prompt = f"/shorts https://www.youtube.com/watch?v={vid}"
    note = SHORTS_NOTE
    if avoid and (WORK / vid / "clips.prev.json").is_file():
        note += (f" Esta é uma nova geração: o usuário descartou os cortes anteriores (estão em "
                 f"work/{vid}/clips.prev.json). Leia esse arquivo e escolha momentos diferentes; não "
                 "repita trechos que já viraram corte, a não ser que um deles seja claramente o melhor "
                 "do vídeo e você o monte de outro jeito.")
    tid = video_theme_id(vid)
    t = active_profile(_channels_cfg(), tid) if tid else None
    if t:  # texto atual do perfil (pode ter sido editado depois do preparo)
        write_video_theme(vid, t)
        prompt += f" (perfil: {t['name']}; perfil do canal em work/{vid}/theme.json)"
    cmd = [claude, "-p", prompt,
           "--output-format", "stream-json", "--verbose",
           "--permission-mode", "dontAsk", "--allowedTools", SHORTS_TOOLS,
           "--append-system-prompt", note]
    title = _load(WORK / vid / "info.json", {}).get("title") or vid
    return Job(f"shorts:{vid}", "shorts", cmd, f"Gerando cortes: {title}"[:120],
               logfile=WORK / vid / "shorts.jsonl", parse=shorts_parse, meta={"vid": vid, "avoid": avoid})


def shorts_run(vid) -> dict:
    vid = parse_vid(vid)
    if not video_theme_id(vid):
        set_video_profile(vid)
    if not (shutil.which("claude") or shutil.which("claude.exe")):
        raise ApiError("não achei o Claude Code (comando claude) no PATH desta máquina")
    if _load(OUTPUT / vid / "results.json", {}):
        raise ApiError("esse vídeo já tem cortes; abra a mesa de corte para ajustar")
    return _add_job(shorts_job(vid))


def shorts_regen(vid, avoid=True) -> dict:
    """Nova seleção de cortes: output/<id> inteiro vai para a lixeira (restaurável, com o clips.json
    junto), work/<id>/clips.json vira clips.prev.json e o /shorts roda de novo."""
    vid = parse_vid(vid)
    out_dir = _source_dir(vid)
    if not (shutil.which("claude") or shutil.which("claude.exe")):
        raise ApiError("não achei o Claude Code (comando claude) no PATH desta máquina")
    if not stream.has_media(WORK / vid):
        raise ApiError("o vídeo baixado (work/<id>/source.mp4) não existe mais: prepare de novo antes")
    busy = [j for k, j in JOBS.items() if j.status in ("queued", "running", "waiting")
            and (k == f"shorts:{vid}" or k.startswith(f"render:{vid}:") or k == f"thumbs:{vid}")]
    if busy:
        raise ApiError("esse vídeo tem tarefa rodando (render, capas ou cortes): espere ou cancele antes")
    clips_p = WORK / vid / "clips.json"
    with CLIPS_LOCK:
        res = delete(vid)  # output/<id> → lixeira (tipo "source": Restaurar devolve os cortes)
        item = TRASH / res["item"]
        if clips_p.is_file():
            shutil.copy2(clips_p, item / "clips.json")
            os.replace(clips_p, WORK / vid / "clips.prev.json")
    j = _add_job(shorts_job(vid, bool(avoid)))
    return {**j, "item": res["item"]}


# ---------- ajustar corte: editar clips.json e renderizar só esse corte ----------

CLIPS_LOCK = threading.Lock()


def _clips_file(vid: str) -> Path:
    if not SRC_RE.match(str(vid)):
        raise ApiError(f"vídeo inválido: {vid}")
    p = WORK / str(vid) / "clips.json"
    if not p.exists():
        raise ApiError("este vídeo não tem work/<id>/clips.json (foi apagado?)")
    return p


def _clip_entry(data: dict, clip) -> dict:
    cid = int(clip)
    for c in data.get("clips", []):
        if int(c.get("id", -1)) == cid:
            return c
    raise ApiError(f"corte {cid} não está no clips.json")


def _save_clips(p: Path, data: dict) -> None:
    """Pretty JSON with number lists on one line (segments stay readable), backup first."""
    txt = json.dumps(data, ensure_ascii=False, indent=2)
    txt = re.sub(r"\[\s+(-?[\d.]+),\s+(-?[\d.]+)\s+\]", r"[\1, \2]", txt)
    json.loads(txt)
    shutil.copy2(p, p.with_suffix(".json.bak"))
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(txt + "\n", encoding="utf-8")
    os.replace(tmp, p)


def set_meta(source, clip, title=None, description=None, hashtags=None) -> dict:
    with CLIPS_LOCK:
        p = _clips_file(source)
        data = _load(p, None)
        if not isinstance(data, dict):
            raise ApiError("clips.json ilegível")
        c = _clip_entry(data, clip)
        if title is not None:
            t = " ".join(str(title).split())
            if not t:
                raise ApiError("o título não pode ficar vazio")
            c["title"] = t[:200]
        if description is not None:
            c["description"] = str(description).strip()
        if hashtags is not None:
            tags = hashtags if isinstance(hashtags, list) else re.split(r"[\s,]+", str(hashtags))
            c["hashtags"] = [("#" + t.lstrip("#")) for t in (str(x).strip() for x in tags) if t.strip("#")]
        _save_clips(p, data)
    return {"ok": True, "title": c.get("title"), "description": c.get("description", ""),
            "hashtags": c.get("hashtags", [])}


# ---------- capa feita fora (ChatGPT): prompt montado na galeria, imagem volta para output/<id>/capas_ia ----------

COVER_RE = re.compile(r"^(\d{2,3})_ia(\d+)\.(png|jpg|webp)$")
COVER_STYLES = ("manchete", "faixas")


def _covers(vid: str, out_dir: Path) -> dict[int, list[dict]]:
    d = out_dir / "capas_ia"
    res: dict[int, list[dict]] = {}
    if not d.is_dir():
        return res
    for f in sorted(d.iterdir(), key=lambda f: f.stat().st_mtime):
        m = COVER_RE.match(f.name)
        if m:
            res.setdefault(int(m[1]), []).append(
                {"file": f.name, "url": f"/video/{quote(vid)}/capas_ia/{quote(f.name)}?v={int(f.stat().st_mtime)}"})
    return res


def set_cover_meta(source, clip, text=None, scene=None, style=None) -> dict:
    """Texto, cena e estilo da capa (clips.json → cover), editáveis antes de copiar o prompt."""
    with CLIPS_LOCK:
        p = _clips_file(source)
        data = _load(p, None)
        if not isinstance(data, dict):
            raise ApiError("clips.json ilegível")
        c = _clip_entry(data, clip)
        cov = dict(c.get("cover") or {})
        if text is not None:
            cov["text"] = " ".join(str(text).split())[:80]
        if scene is not None:
            cov["scene"] = str(scene).strip()[:800]
        if style is not None:
            if style not in COVER_STYLES:
                raise ApiError(f"estilo inválido: {style}")
            cov["style"] = style
        c["cover"] = cov
        _save_clips(p, data)
    return {"ok": True, "cover": cov}


def cover_upload(source, clip, data) -> dict:
    """Imagem gerada no ChatGPT (data URL) → output/<id>/capas_ia/<NN>_iaK.<ext>."""
    import base64
    out_dir = _source_dir(source)
    cid = int(clip)
    m = re.match(r"^data:image/(png|jpe?g|webp);base64,(.+)$", str(data or ""), re.S)
    if not m:
        raise ApiError("mande uma imagem PNG, JPG ou WEBP")
    raw = base64.b64decode(m[2])
    if len(raw) > 25 * 1024 * 1024:
        raise ApiError("imagem grande demais (máx. 25 MB)")
    ext = {"jpeg": "jpg", "jpg": "jpg"}.get(m[1], m[1])
    d = out_dir / "capas_ia"
    d.mkdir(exist_ok=True)
    n = 1 + max([int(x[2]) for f in d.iterdir() if (x := COVER_RE.match(f.name)) and int(x[1]) == cid] or [0])
    f = d / f"{cid:02d}_ia{n}.{ext}"
    f.write_bytes(raw)
    return {"ok": True, "covers": _covers(out_dir.name, out_dir).get(cid, [])}


COVER_RULES = """Para cada corte, escreva a capa (thumbnail 9:16) que o usuário vai gerar no ChatGPT:
- text: 2 a 5 palavras em CAIXA ALTA, em português do Brasil, diferentes do título, que criem
  curiosidade (pergunta, revelação, número, frase forte tipo "ELE ESCOLHEU PERDOAR"). Nada que
  prometa o que o corte não entrega.
- scene: cena de fundo concreta e dramática, em português (objetos, lugar, ação, luz, clima),
  que mostre o assunto em 1 segundo. Não descreva a pessoa (ela vem de uma foto) e não ponha texto.
- style: "manchete" (texto no topo, pessoa embaixo: assunto grande, notícia, medo, ciência) ou
  "faixas" (pessoa em cima, cena embaixo, texto em faixas coloridas: história, emoção, fé, conselho).
Varie as cenas entre os cortes."""


def _clip_text(words: list[dict], segs: list, limit: int = 1500) -> str:
    out = []
    for a, b in segs or []:
        out += [w["w"] for w in words if a - 0.05 <= w["s"] < b]
    t = " ".join(out)
    return t if len(t) <= limit else t[:limit] + "…"


def _covers_parse(job: "Job", line: str) -> list[str]:
    try:
        ev = json.loads(line)
    except ValueError:
        return [line]
    if ev.get("type") == "system" and ev.get("subtype") == "init":
        return [f"Claude iniciado ({ev.get('model', '')})"]
    if ev.get("type") == "result":
        job.meta["result"] = str(ev.get("result") or "")
    return shorts_parse(job, line)


def _covers_done(job: "Job") -> None:
    """Resposta do Claude ({"covers": [{id, text, scene, style}]}) → clips.json → cover."""
    txt = job.meta.get("result") or ""
    m = re.search(r"\{.*\}", txt, re.S)
    try:
        items = json.loads(m[0])["covers"] if m else None
    except (ValueError, KeyError, TypeError):
        items = None
    if not isinstance(items, list) or not items:
        job.result_ok, job.status = False, "error"
        job.lines.append("O Claude não devolveu as capas no formato esperado.")
        return
    vid, n = job.meta["vid"], 0
    with CLIPS_LOCK:
        p = _clips_file(vid)
        data = _load(p, {})
        for it in items:
            try:
                c = _clip_entry(data, int(it["id"]))
            except (ApiError, KeyError, TypeError, ValueError):
                continue
            style = it.get("style") if it.get("style") in COVER_STYLES else "manchete"
            c["cover"] = {"text": " ".join(str(it.get("text", "")).split())[:80],
                          "scene": str(it.get("scene", "")).strip()[:800], "style": style}
            n += 1
        _save_clips(p, data)
    job.lines.append(f"Capas sugeridas para {n} corte(s).")


def cover_suggest(source, clip=None) -> dict:
    """Claude (headless, sem ferramentas) lê título/descrição/fala de cada corte e escreve cover."""
    vid = _source_dir(source).name
    data = _load(_clips_file(vid), {})
    clips = [c for c in data.get("clips", []) if clip is None or int(c.get("id", 0)) == int(clip)]
    if not clips:
        raise ApiError("corte não encontrado")
    if not (shutil.which("claude") or shutil.which("claude.exe")):
        raise ApiError("não achei o Claude Code (comando claude) no PATH desta máquina")
    words = _load(WORK / vid / "words.json", {}).get("words", [])
    info = _load(WORK / vid / "info.json", {})
    prof = _load(WORK / vid / "theme.json", {})
    parts = [f"Vídeo: \"{info.get('title', vid)}\" — {info.get('channel', '')}"]
    if prof.get("profile"):
        parts.append("Perfil do canal (público e tom):\n" + prof["profile"][:1500])
    for c in clips:
        segs = c.get("segments") or [[c.get("start"), c.get("end")]]
        parts.append(f"## Corte {c['id']}\nTítulo: {c.get('title', '')}\n"
                     f"Descrição: {c.get('description', '')[:400]}\nFala: {_clip_text(words, segs)}")
    prompt = (COVER_RULES + "\n\n" + "\n\n".join(parts) +
              '\n\nResponda SÓ com JSON, sem texto antes ou depois: '
              '{"covers": [{"id": <número do corte>, "text": "...", "scene": "...", "style": "manchete|faixas"}]}')
    claude = shutil.which("claude") or shutil.which("claude.exe") or "claude"
    cmd = [claude, "-p", prompt, "--output-format", "stream-json", "--verbose",
           "--permission-mode", "dontAsk", "--allowedTools", ""]
    title = f"Sugerindo capa{'s' if clip is None else ''}: {info.get('title') or vid}"[:120]
    meta = {"vid": vid, "clip": int(clip) if clip is not None else None}
    return _add_job(Job(f"covers:{vid}", "covers", cmd, title, parse=_covers_parse,
                        on_done=_covers_done, meta=meta))


def cover_delete(source, clip, file) -> dict:
    out_dir = _source_dir(source)
    name = Path(str(file)).name
    if not COVER_RE.match(name):
        raise ApiError("arquivo de capa inválido")
    (out_dir / "capas_ia" / name).unlink(missing_ok=True)
    return {"ok": True, "covers": _covers(out_dir.name, out_dir).get(int(clip), [])}


# ---------- trilha: catálogo (assets/music/catalog.json) + músicas enviadas pelo usuário (assets/music/meus) ----------

MUSIC_DIR = ROOT / "assets" / "music"
MUSIC_MINE = MUSIC_DIR / "meus"
MUSIC_EXT = (".mp3", ".wav", ".m4a", ".ogg", ".flac")
MUSIC_LUFS = -24.0  # = render.py --music-lufs
MUSIC_MUTE = -70.0  # galeria grava isto p/ "sem música" (render.py: <= -60 não mistura a trilha)


def music_default(vid: str) -> float:
    """Volume padrão da trilha do vídeo: live (stream.py) usa um mais baixo."""
    return stream.MUSIC_LUFS if stream.is_stream(WORK / str(vid)) else MUSIC_LUFS


def music_volume(source, clip=None, music_lufs=None, all_clips=False) -> dict:
    """Volume da trilha de um corte (ou de todos do vídeo) + render de novo. music_lufs None =
    voltar ao padrão; <= -60 = sem música (tira o crédito da descrição; voltar o volume devolve)."""
    vid = str(source)
    out_dir = _source_dir(vid)
    p = _clips_file(vid)
    dflt = music_default(vid)
    v = None if music_lufs is None else float(music_lufs)
    if v is not None:
        v = MUSIC_MUTE if v <= -60 else max(-45.0, min(-14.0, round(v, 1)))
    with CLIPS_LOCK:
        data = _load(p, {})
        targets = [c for c in data.get("clips", []) if all_clips or int(c.get("id", -1)) == int(clip)]
        if not targets:
            raise ApiError("corte não encontrado")
        for c in targets:
            if not c.get("music"):
                continue
            if v is None or v == dflt:
                c.pop("music_lufs", None)
            else:
                c["music_lufs"] = v
            mute = v is not None and v <= -60
            c["description"] = _set_music_credit(c.get("description", ""), "" if mute else music_credit(c["music"]))
        _save_clips(p, data)
    status = load_status(out_dir)
    done = []
    for c in targets:
        if not c.get("music"):
            continue
        cid = int(c["id"])
        status[str(cid)] = "revisar"
        j = JOBS.get(f"render:{vid}:{cid}")
        if not (j and j.status in ("queued", "running")):
            _add_job(render_job(vid, cid))
        done.append(cid)
    save_status(out_dir, status)
    if not done:
        raise ApiError("esse corte não tem música")
    return {"ok": True, "clips": done, "music_lufs": v if v is not None else dflt}


def music_tracks() -> list[dict]:
    cat = {t["music"]: t for t in _load(MUSIC_DIR / "catalog.json", {}).get("tracks", [])}
    out = []
    for f in sorted(MUSIC_DIR.rglob("*")):
        if f.suffix.lower() not in MUSIC_EXT or not f.is_file():
            continue
        mine = MUSIC_MINE in f.parents
        t = cat.get(f.stem, {})
        out.append({"music": f.stem, "title": t.get("title") or f.stem.replace("_", " "),
                    "mood": t.get("mood", ""), "use": t.get("use", ""), "credit": t.get("credit", ""),
                    "mine": mine, "url": "/music/" + quote(f.relative_to(MUSIC_DIR).as_posix())})
    out.sort(key=lambda t: (not t["mine"], t["title"].lower()))
    return out


def music_credit(name) -> str:
    return next((t["credit"] for t in music_tracks() if t["music"] == name), "") if name else ""


def music_upload(name, data) -> dict:
    """mp3/wav/m4a/ogg enviado pela galeria (data URL) → assets/music/meus/<nome>.<ext>."""
    import base64
    m = re.match(r"^data:audio/([\w.+-]+);base64,(.+)$", str(data or ""), re.S)
    if not m:
        raise ApiError("mande um arquivo de áudio (MP3, WAV, M4A ou OGG)")
    ext = {"mpeg": ".mp3", "mp3": ".mp3", "wav": ".wav", "x-wav": ".wav", "wave": ".wav", "mp4": ".m4a",
           "x-m4a": ".m4a", "m4a": ".m4a", "aac": ".m4a", "ogg": ".ogg", "flac": ".flac", "x-flac": ".flac"}.get(m[1].lower())
    if not ext:
        raise ApiError(f"formato de áudio não aceito ({m[1]}): use MP3, WAV, M4A ou OGG")
    raw = base64.b64decode(m[2])
    if len(raw) > 40 * 1024 * 1024:
        raise ApiError("arquivo grande demais (máx. 40 MB)")
    base = re.sub(r"[^\w-]+", "_", Path(str(name or "musica")).stem, flags=re.A).strip("_")[:60] or "musica"
    taken = {f.stem.lower() for f in MUSIC_DIR.rglob("*") if f.is_file()}
    stem, k = base, 2
    while stem.lower() in taken:  # nome único: o render acha a faixa pelo nome
        stem, k = f"{base}_{k}", k + 1
    MUSIC_MINE.mkdir(parents=True, exist_ok=True)
    (MUSIC_MINE / (stem + ext)).write_bytes(raw)
    return {"ok": True, "music": stem, "tracks": music_tracks()}


def _set_music_credit(desc: str, credit: str) -> str:
    """Troca a linha "Música: ..." da descrição pelo crédito da faixa nova (ou tira, se não precisa)."""
    lines = [ln for ln in str(desc or "").splitlines() if not re.match(r"^\s*m[úu]sica:", ln, re.I)]
    txt = "\n".join(lines).rstrip()
    return (txt + "\n\n" + credit).strip() if credit else txt


def trim_info(source, clip) -> dict:
    vid = str(source)
    c = _clip_entry(_load(_clips_file(vid), {}), clip)
    segs = c.get("segments") or [[c.get("start"), c.get("end")]]
    words = _load(WORK / vid / "words.json", {}).get("words", [])
    if not words:
        raise ApiError("falta work/<id>/words.json (transcrição)")
    keep, seen = [], set()
    for a, b in segs:  # palavras em volta de cada trecho: dá para estender até 60 s para cada lado
        for i, w in enumerate(words):
            if a - 60 <= w["s"] <= b + 60 and i not in seen:
                seen.add(i)
                keep.append({"i": i, "w": w["w"], "s": w["s"], "e": w["e"], "p": w.get("p", 1),
                             "fixed": bool(w.get("fixed"))})
    keep.sort(key=lambda w: w["i"])
    info = _load(WORK / vid / "info.json", {})
    # live (stream.py): no source.mp4, the editor plays the live's audio (same clock as words.json)
    return {"segments": segs, "words": keep, "source_url": f"/source/{quote(vid)}" if stream.has_media(WORK / vid) else None,
            "backup": (WORK / vid / "clips.json.bak").exists(), "title": c.get("title", ""),
            "music": c.get("music"), "music_lufs": c.get("music_lufs", music_default(vid)), "music_default": music_default(vid),
            "hold": c.get("hold") or [],
            "duration": info.get("duration") or (words[-1]["e"] if words else 0)}


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


HESITATION = re.compile(  # = render.HESITATION (a legenda não mostra; a transcrição do corte também não)
    r"^(ã+h*n*|hã+|a+h{2,}|ahn|[eé]{2,}h*|eh+|h?[uũ]+m{2,}|hu+m+|hm+|mhm+|uh+|er+m*)[.,!?…]*$",
    re.IGNORECASE)


def clip_words(source, clip) -> dict:
    """Words of a rendered cut on the cut's own clock (for the transcript beside the player).
    Exact when render.py saved the kept stretches ("keeps" in results.json); older renders fall
    back to the segments, squeezed evenly by the silence that was removed (close, not exact)."""
    vid = str(source)
    c = _clip_entry(_load(_clips_file(vid), {}), clip)
    r = _load(OUTPUT / vid / "results.json", {}).get(str(int(clip)), {})
    words = _load(WORK / vid / "words.json", {}).get("words", [])
    keeps, exact = r.get("keeps"), True
    if not keeps:
        exact = False
        keeps = c.get("segments") or [[c.get("start"), c.get("end")]]
    total = sum(b - a for a, b in keeps) or 1
    scale = 1.0 if exact else min(1.0, (_num(r.get("duration")) or total) / total)
    out, t0 = [], 0.0
    for a, b in keeps:
        for w in words:
            mid = (w["s"] + w["e"]) / 2
            if a <= mid <= b and not HESITATION.match(w["w"]):
                out.append({"w": w["w"], "s": round(t0 + (max(w["s"], a) - a) * scale, 3),
                            "e": round(t0 + (min(w["e"], b) - a) * scale, 3), "p": w.get("p", 1)})
        t0 += (b - a) * scale
    return {"words": out, "exact": exact}


def _after_render(job: Job) -> None:
    """New render may have a new file name (title changed): drop the superseded mp4 of this clip."""
    vid, cid = job.meta["vid"], int(job.meta["clip"])
    if job.status != "ok":
        return
    out_dir = OUTPUT / vid
    cur = Path(_load(out_dir / "results.json", {}).get(str(cid), {}).get("file", "")).name
    for f in out_dir.glob(f"{cid:02d}_*.mp4"):
        if cur and f.name != cur:
            try:
                f.unlink()
            except OSError:
                pass


def render_parse(job: Job, line: str) -> list[str]:
    """render.py's verdict, from its log: a job re-attached after a gallery restart has no exit
    code to read, so without this every such render would show up as failed."""
    if line.startswith("PRONTO:"):
        job.result_ok = True
    elif line.startswith("Traceback") or "Error:" in line:
        job.result_ok = False
    return [line]


def render_job(vid: str, cid: int) -> Job:
    cmd = [PY, str(PIPE / "render.py"), str(WORK / vid), "--only", str(int(cid))]
    return Job(f"render:{vid}:{int(cid)}", "render", cmd, f"Renderizando o corte {int(cid):02d}",
               logfile=WORK / vid / "tmp" / f"render_{int(cid):02d}.log", parse=render_parse,
               on_done=_after_render, meta={"vid": vid, "clip": int(cid)})


def _fix_words(vid: str, fixes, fix_all: bool = False) -> int:
    """Caption typos (names, brands Whisper got wrong): rewrite words in words.json. With
    fix_all, every word with the same text in the video gets it (other cuts pick it up when
    rendered again); their own trailing punctuation is kept."""
    p = WORK / vid / "words.json"
    data = _load(p, None)
    if not isinstance(data, dict) or not isinstance(data.get("words"), list):
        raise ApiError("words.json ilegível")
    ws = data["words"]

    def core(t: str) -> str:
        return re.sub(r"[^\w]+", "", str(t).lower())

    n = 0
    for f in fixes:
        i, new = int(f["i"]), " ".join(str(f.get("w", "")).split())
        if not 0 <= i < len(ws):
            raise ApiError("palavra fora da transcrição")
        if len(new) > 60:
            raise ApiError("correção longa demais (máx. 60 letras)")
        old = ws[i]["w"]
        targets = [k for k, w in enumerate(ws) if core(w["w"]) == core(old)] if fix_all and core(old) else [i]
        for k in targets:
            val = new
            if k != i and not re.search(r"[.,;:!?…]$", new):
                val += re.search(r"[.,;:!?…]*$", ws[k]["w"]).group(0)
            if ws[k]["w"] != val:
                ws[k]["w"], ws[k]["fixed"] = val, True
                n += 1
    if n:
        shutil.copy2(p, p.with_suffix(".json.bak"))
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)
    return n


def trim_save(source, clip, segments, fixes=None, fix_all=False, music=False, music_lufs=None,
              hold=None) -> dict:
    vid, cid = str(source), int(clip)
    out_dir = _source_dir(vid)
    if not isinstance(segments, list) or not segments:
        raise ApiError("nenhum trecho")
    segs = []
    for s in segments:
        a, b = round(float(s[0]), 3), round(float(s[1]), 3)
        if b - a < 0.3:
            raise ApiError("trecho curto demais (menos de 0,3 s)")
        segs.append([a, b])
    order = sorted(segs)  # a ordem pode ser fora da cronologia (cold open), mas sem sobreposição
    for (a1, b1), (a2, b2) in zip(order, order[1:]):
        if a2 < b1:
            raise ApiError("os trechos se sobrepõem")
    j = JOBS.get(f"render:{vid}:{cid}")
    if j and j.status in ("queued", "running"):
        raise ApiError("esse corte já está renderizando")
    with CLIPS_LOCK:
        p = _clips_file(vid)
        data = _load(p, None)
        c = _clip_entry(data, cid)
        if fixes:
            _fix_words(vid, fixes, bool(fix_all))
        c["segments"] = segs
        c.pop("start", None)
        c.pop("end", None)
        if music is not False:  # False = não mexe; None/"" = sem trilha
            if music and music not in {t["music"] for t in music_tracks()}:
                raise ApiError(f"música não encontrada: {music}")
            if (music or None) != c.get("music"):
                c["description"] = _set_music_credit(c.get("description", ""), music_credit(music))
            if music:
                c["music"] = music
            else:
                c.pop("music", None)
        if hold is not None:  # trechos com "manter pausas" (render.py não corta silêncio dentro)
            hs = [[round(float(a), 3), round(float(b), 3)] for a, b in hold if float(b) > float(a)]
            if hs:
                c["hold"] = hs
            else:
                c.pop("hold", None)
        if music_lufs is not None:
            v = float(music_lufs)
            v = MUSIC_MUTE if v <= -60 else max(-45.0, min(-14.0, round(v, 1)))
            if v == music_default(vid):
                c.pop("music_lufs", None)
            else:
                c["music_lufs"] = v
        _save_clips(p, data)
    status = load_status(out_dir)  # conteúdo mudou: volta para revisão
    status[str(cid)] = "revisar"
    save_status(out_dir, status)
    return _add_job(render_job(vid, cid))


def rerender(source, clip) -> dict:
    _source_dir(source)
    return _add_job(render_job(str(source), int(clip)))


def rerender_all(source, include_published=False) -> dict:
    """Queue every clip of a video for a fresh render (pipeline improved). Published clips are
    skipped unless asked: the uploaded copy would not change anyway. Status is kept."""
    vid = str(source)
    out_dir = _source_dir(vid)
    if not stream.has_media(WORK / vid):
        raise ApiError("o vídeo baixado (work/<id>/source.mp4) não existe mais: prepare de novo")
    status = load_status(out_dir)
    ids = sorted(int(k) for k in _load(out_dir / "results.json", {}))
    queued, skipped = [], 0
    for cid in ids:
        if not include_published and status.get(str(cid)) == "publicado":
            skipped += 1
            continue
        j = JOBS.get(f"render:{vid}:{cid}")
        if j and j.status in ("queued", "running"):
            continue
        _add_job(render_job(vid, cid))
        queued.append(cid)
    if not queued:
        raise ApiError("nenhum corte para renderizar" + (" (os publicados ficam como estão)" if skipped else ""))
    return {"ok": True, "queued": queued, "skipped": skipped}


def delete_source(source) -> dict:
    """Free the big download (work/<id>/source.mp4) and keep transcript/clips.json: enough to
    see and publish the cuts. Re-render or trimming needs "Preparar de novo". Permanent."""
    vid = str(source)
    _source_dir(vid)
    busy = [k for k, j in list(JOBS.items()) if j.status in ("queued", "running")
            and (k.startswith(f"render:{vid}:") or k in (f"shorts:{vid}", f"prepare:{vid}", f"thumbs:{vid}"))]
    if busy:
        raise ApiError("há tarefas rodando para esse vídeo: espere terminar")
    freed = 0
    parts = WORK / vid / "parts"  # live: HD stretches of the clips (fetched again on re-render)
    if parts.is_dir():
        freed += _size(parts)
        shutil.rmtree(parts, ignore_errors=True)
    f = WORK / vid / "source.mp4"
    if f.is_file():
        freed += f.stat().st_size
        f.unlink()
    return {"ok": True, "freed": freed}


# ---------- perfis (um por canal seu) + descobrir ----------

def _channels_cfg() -> dict:
    return load_discover_cfg()


def _save_cfg(cfg: dict) -> None:
    save_discover_cfg(cfg)


def _profile(cfg: dict, pid=None, required=True) -> dict | None:
    """Profile `pid` (or the active one) as stored in cfg["profiles"] (mutable, for saving)."""
    want = pid or (active_profile(cfg) or {}).get("id")
    p = next((x for x in cfg.get("profiles", []) if (x.get("id") or slug(x.get("name", ""))) == want), None)
    if p is None and required:
        raise ApiError("crie um perfil primeiro" if not want else f"perfil desconhecido: {want}")
    return p


def active_id(cfg: dict | None = None) -> str | None:
    p = active_profile(cfg or _channels_cfg())
    return p["id"] if p else None


def _owner_visible(vid: str, act: str | None, ids: set[str]) -> bool:
    """A video shows in the active profile's lists if it belongs to it (or to no profile at all)."""
    own = video_theme_id(vid)
    return act is None or own == act or own not in ids


def profiles_data(cfg: dict | None = None) -> dict:
    cfg = cfg or _channels_cfg()
    ps = profiles(cfg)
    act = active_profile(cfg)
    for p in ps:
        p["channel_names"] = [c.get("name") or c["url"] for c in p["channels"]]
    return {"profiles": ps, "active": act["id"] if act else None}


def _all_video_ids() -> set[str]:
    ids = set()
    for base in (WORK, OUTPUT):
        if base.is_dir():
            ids |= {d.name for d in base.iterdir() if d.is_dir() and VID_RE.match(d.name)}
    return ids


def _identity(url: str) -> dict:
    """Name/id/avatar of your own channel (best effort; empty if YouTube refuses)."""
    import yt_dlp
    r = {}
    # canal novo (só Shorts) não tem aba "Vídeos": /videos dá erro; a página do canal traz o avatar também
    for suf in ("/videos", "", "/shorts"):
        try:
            with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "extract_flat": True,
                                   "playlistend": 1, "skip_download": True}) as y:
                r = y.extract_info(url + suf, download=False) or {}
            break
        except Exception:  # noqa: BLE001
            continue
    if not r:
        return {}
    th = r.get("thumbnails") or []
    av = next((t["url"] for t in th if t.get("id") == "avatar_uncropped"), None) \
        or next((t["url"] for t in th if "avatar" in str(t.get("id"))), None)
    return {"yt_name": r.get("channel") or r.get("uploader"), "yt_id": r.get("channel_id"), "avatar": av}


def _color_name(r: int, g: int, b: int) -> str:
    """Portuguese name of a color, close enough for an image prompt (the hex goes along)."""
    import colorsys
    h, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
    h *= 360
    if v < 0.16:
        return "preto"
    if s < 0.14:
        return "branco" if v > 0.85 else "cinza-claro" if v > 0.6 else "cinza-escuro"
    if s < 0.35 and 20 <= h < 60 and v > 0.6:
        return "bege pergaminho"
    if 15 <= h < 45 and v < 0.55:
        return "marrom" if s > 0.35 else "sépia escuro"
    if 15 <= h < 50 and s < 0.55:
        return "bronze envelhecido"
    if h < 12 or h >= 345:
        return "vermelho-sangue" if v < 0.6 else "vermelho"
    for top, name in ((40, "laranja"), (52, "dourado" if s < 0.75 or v < 0.8 else "amarelo-ouro"), (68, "amarelo"),
                      (160, "verde"), (195, "ciano"), (250, "azul"), (285, "roxo"), (330, "magenta"), (345, "rosa")):
        if h < top:
            return name
    return "vermelho"


def _avatar_palette(url: str) -> list[dict]:
    """Main colors of the channel avatar (k-means), most present first: [{hex, name, share}].
    Used by the AI cover prompt so covers match the channel identity. Empty on any failure."""
    try:
        import urllib.request
        import cv2
        import numpy as np
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        raw = urllib.request.urlopen(req, timeout=15).read()
        img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        img = cv2.resize(img, (96, 96), interpolation=cv2.INTER_AREA)
        yy, xx = np.mgrid[:96, :96]  # avatars are shown round: corners don't count
        px = img[(yy - 47.5) ** 2 + (xx - 47.5) ** 2 <= 46 ** 2].astype(np.float32)
        _, lab, cen = cv2.kmeans(px, 6, None, (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.5),
                                 3, cv2.KMEANS_PP_CENTERS)
        cnt = np.bincount(lab.ravel(), minlength=6) / len(lab)
    except Exception:  # noqa: BLE001
        return []
    out, seen = [], set()
    for k in np.argsort(-cnt):
        b, g, r = (int(x) for x in cen[k])
        name = _color_name(r, g, b)
        if name in seen or cnt[k] < 0.03:
            continue
        seen.add(name)
        out.append({"hex": f"#{r:02x}{g:02x}{b:02x}", "name": name, "share": round(float(cnt[k]), 2),
                    "sat": max(r, g, b) - min(r, g, b)})
    out = out[:5]
    # destaque = a cor mais viva (anel, logo), mesmo ocupando pouco da foto
    vivid = max(out, key=lambda x: x["sat"], default=None)
    if vivid and vivid["sat"] >= 90:
        vivid["accent"] = True
    for x in out:
        x.pop("sat")
    return out


def profile_save(d: dict) -> dict:
    """Create or edit a profile (= one channel of yours): identity, search, /shorts profile text."""
    name = str(d.get("name") or "").strip()
    if not name:
        raise ApiError("dê um nome ao perfil")
    cfg = _channels_cfg()
    ps = cfg.setdefault("profiles", [])
    pid = str(d.get("id") or "")
    p = _profile(cfg, pid, required=False) if pid else None
    first = not ps
    if p is None:
        ids = {x.get("id") for x in ps}
        pid, n = slug(name), 2
        base = pid
        while pid in ids:
            pid, n = f"{base}-{n}", n + 1
        p = {"id": pid}
        ps.append(p)
        cfg["active"] = pid  # perfil novo já entra "logado"
    p["name"] = name
    if "yt_url" in d:
        raw = str(d.get("yt_url") or "").strip()
        if not raw:
            for k in ("yt_url", "yt_name", "yt_id", "avatar", "cover_palette"):
                p.pop(k, None)
        else:
            url = channel_url(raw)
            if url != p.get("yt_url") or not p.get("avatar"):  # sem foto (busca falhou antes): tenta de novo
                p["yt_url"] = url
                old_av = p.get("avatar")
                for k, v in _identity(url).items():
                    if v:
                        p[k] = v
                if p.get("avatar") != old_av:
                    p.pop("cover_palette", None)
    if p.get("avatar") and not p.get("cover_palette"):  # cores do avatar → prompt da capa com IA
        pal = _avatar_palette(p["avatar"])
        if pal:
            p["cover_palette"] = pal
    if "cover_colors" in d:  # cores escritas à mão pelo usuário: valem no lugar das do avatar
        txt = str(d.get("cover_colors") or "").strip()
        if txt:
            p["cover_colors"] = txt[:300]
        else:
            p.pop("cover_colors", None)
    for k in ("queries", "keywords"):
        if k in d:
            p[k] = [str(x).strip() for x in d.get(k) or [] if str(x).strip()]
    if "profile" in d:
        txt = str(d.get("profile") or "").strip()
        if txt:
            p["profile"] = txt
        else:
            p.pop("profile", None)
    if "hashtags" in d:
        tags = [("#" + h.strip().lstrip("#")) for h in str(d.get("hashtags") or "").replace(",", " ").split() if h.strip("# ")]
        if tags:
            p["hashtags"] = tags
        else:
            p.pop("hashtags", None)
    if "product_goal" in d:  # % de cortes de produto que o perfil mira (meta do card "publicados" e do /shorts)
        g = d.get("product_goal")
        if g in (None, ""):
            p.pop("product_goal", None)
        else:
            try:
                p["product_goal"] = max(0, min(100, int(g)))
            except (TypeError, ValueError):
                raise ApiError("meta de produto: número de 0 a 100")
    if "keywords" in d or "tech_filter" in d:
        if p.get("keywords"):
            p.pop("filter", None)  # palavras próprias substituem o filtro embutido de tecnologia
        elif d.get("tech_filter"):
            p["filter"] = "tech"
        else:
            p.pop("filter", None)
    if "only_channels" in d:
        if d.get("only_channels"):
            if not p.get("channels"):
                raise ApiError("adicione pelo menos um canal antes")
            p["only_channels"] = True
        else:
            p.pop("only_channels", None)
    _save_cfg(cfg)
    adopted = 0
    if first:  # o 1º perfil adota os vídeos que já existiam (eram de nichos antigos ou de nenhum)
        for vid in _all_video_ids():
            write_video_theme(vid, active_profile(cfg, pid))
            adopted += 1
    return {"ok": True, "id": pid, "adopted": adopted, **profiles_data()}


def profile_select(pid) -> dict:
    """Switch the active profile ("log in" as that channel): lists, Descobrir and new videos follow it."""
    cfg = _channels_cfg()
    p = _profile(cfg, str(pid or ""))
    cfg["active"] = p["id"]
    _save_cfg(cfg)
    return {"ok": True, **profiles_data(cfg)}


def profile_delete(pid, move_to=None) -> dict:
    """Delete a profile; its videos move to `move_to` (or stay without profile = show everywhere)."""
    cfg = _channels_cfg()
    p = _profile(cfg, str(pid or ""))
    dest = _profile(cfg, str(move_to), required=True) if move_to else None
    if dest and dest is p:
        raise ApiError("escolha outro perfil para os vídeos")
    cfg["profiles"] = [x for x in cfg["profiles"] if x is not p]
    if cfg.get("active") == p["id"]:
        cfg["active"] = (dest or {}).get("id") or (cfg["profiles"][0]["id"] if cfg["profiles"] else None)
        if not cfg["active"]:
            cfg.pop("active")
    _save_cfg(cfg)
    moved = 0
    for vid in _all_video_ids():
        if video_theme_id(vid) == p["id"]:
            if dest:
                write_video_theme(vid, active_profile(cfg, dest["id"]))
            else:
                (WORK / vid / "theme.json").unlink(missing_ok=True)
            moved += 1
    return {"ok": True, "moved": moved, **profiles_data()}


def discover_auto(d: dict) -> dict:
    """Daily search of the active profile: {"on", "hour"}; runs once a day after that hour."""
    cfg = _channels_cfg()
    p = _profile(cfg)
    auto = {**AUTO_DEFAULT, **(p.get("auto") or {})}
    if "on" in d:
        auto["on"] = bool(d["on"])
    if d.get("hour") is not None:
        auto["hour"] = max(0, min(23, int(d["hour"])))
    p["auto"] = auto
    _save_cfg(cfg)
    return {"ok": True, "auto": auto}


def _runs(pid: str) -> list[str]:
    """Rankings of a profile (<data>_<hora>.json), newest first."""
    d = profile_dir(pid)
    return sorted((f.stem for f in d.glob("*.json") if re.fullmatch(r"\d{4}-\d{2}-\d{2}(_\d{4})?", f.stem)),
                  reverse=True) if d.is_dir() else []


def _auto_discover_loop() -> None:
    """Every 10 min: each profile with its daily search on, past its hour and not run today, runs (one at a time)."""
    while True:
        time.sleep(600)
        try:
            cfg = _channels_cfg()
            now = datetime.now()
            today = now.strftime("%Y-%m-%d")
            if any(j.kind == "discover" and j.status in ("queued", "running", "waiting") for j in JOBS.values()):
                continue
            for p in profiles(cfg):
                if not p["auto"]["on"] or now.hour < p["auto"]["hour"]:
                    continue
                if any(r.startswith(today) for r in _runs(p["id"])):
                    continue
                j = JOBS.get(f"discover:{p['id']}")
                if j and j.ended and time.time() - j.ended < 3 * 3600:
                    continue  # falhou há pouco: não insistir de 10 em 10 min
                discover_run(pid=p["id"], title=f"Busca diária automática ({p['name']})")
                break  # um por vez; o próximo perfil entra na volta seguinte
        except Exception as e:  # nunca derrubar a galeria por causa disso
            print(f"busca diária: {e}", flush=True)


# ---------- modo streamer: as lives do próprio canal no lugar de "Vídeos em alta" ----------
_LIVES: dict = {"t": 0.0, "url": None, "items": [], "error": None}
_LIVES_LOCK = threading.Lock()


def recent_lives(force=False) -> dict:
    """Últimas lives do canal do perfil ativo (aba /streams), com o estado de cada uma aqui."""
    p = active_profile(_channels_cfg())
    url = (p or {}).get("yt_url")
    if not url:
        return {"items": [], "error": "o perfil não tem o link do canal (edite o perfil)"}
    with _LIVES_LOCK:
        if force or _LIVES["url"] != url or time.time() - _LIVES["t"] > 600:
            import yt_dlp
            from common import ydl_auth
            try:
                with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "extract_flat": True,
                                       "playlistend": 8, **ydl_auth()}) as ydl:
                    info = ydl.extract_info(url.rstrip("/") + "/streams", download=False)
                items = [{"id": e["id"], "title": e.get("title") or e["id"], "duration": e.get("duration"),
                          "live": e.get("live_status")} for e in info.get("entries") or [] if e.get("id")]
                _LIVES.update(t=time.time(), url=url, items=items, error=None)
            except Exception as e:  # noqa: BLE001 - sem internet / YouTube recusou: mostra o motivo
                _LIVES.update(t=time.time(), url=url, items=_LIVES["items"] if _LIVES["url"] == url else [],
                              error=_plain_error(str(e)))
        items, err = [dict(x) for x in _LIVES["items"]], _LIVES["error"]
    for it in items:
        vid = it["id"]
        it["prepared"] = (WORK / vid / "words.json").exists()
        it["clips"] = len(_load(OUTPUT / vid / "results.json", {}))
        j = _latest_job(vid)
        it["job"] = j.summary() if j else None
    return {"items": items, "error": err}


def discover_data(run=None) -> dict:
    cfg = _channels_cfg()
    pd = profiles_data(cfg)
    p = active_profile(cfg)
    if p is None:
        return {"health": health(), "prepared": [], "blocked": [], "runs": [], "stamp": None, "items": [],
                "job": None, "days": cfg.get("days", 14), "qstats": {}, "auto": dict(AUTO_DEFAULT), **pd}
    pdir = profile_dir(p["id"])
    runs = _runs(p["id"])
    stamp = run if run in runs else (runs[0] if runs else None)
    items = _load(pdir / f"{stamp}.json", []) if stamp else []
    items = [v for v in items if isinstance(v, dict)] if isinstance(items, list) else []
    hidden = set(_load(pdir / "hidden.json", []))
    perm = {_norm(c.get("name")): c.get("permission", "?") for c in cfg.get("channels", [])}
    blocked = p["blocked"]
    items = [v for v in items if not _is_blocked(v, blocked)]
    for v in items:
        vid = v.get("id", "")
        v["themes"] = [p["id"]]
        wd, od = WORK / vid, OUTPUT / vid
        v["channel"] = (v.get("channel") or "").strip()
        v["permission"] = perm.get(v["channel"].lower(), "?")
        v["hidden"] = vid in hidden
        v["vtheme"] = video_theme_id(vid)
        v["prepared"] = (wd / "words.json").exists()
        v["started"] = wd.is_dir() and not v["prepared"]
        v["cuts"] = len(_load(od / "results.json", {})) if od.is_dir() else 0
        job = _latest_job(vid)
        v["job"] = job.summary() if job else None
    _wake_on_new_cookies()
    d = JOBS.get(f"discover:{p['id']}")
    return {"health": health(), "prepared": prepared_sources(), "blocked": [c.get("name") for c in blocked],
            "runs": runs, "stamp": stamp, "items": items, "job": d.summary(tail=1) if d else None,
            "days": cfg.get("days", 14),
            "qstats": _load(pdir / "stats" / f"{stamp}.json", {}) if stamp else {},
            "auto": p["auto"], **pd}


def _latest_job(vid: str) -> Job | None:
    """The job that tells this video's story right now: /shorts over prepare, live over finished."""
    js = [j for j in (JOBS.get(f"shorts:{vid}"), JOBS.get(f"prepare:{vid}")) if j]
    js += [j for j in external_jobs().values() if j.kind == "prepare" and j.meta.get("vid") == vid]
    js.sort(key=lambda j: (j.status in ("queued", "running", "waiting"), j.started or j.ended or 0), reverse=True)
    return js[0] if js else None


def prepared_sources() -> list[dict]:
    """Videos without rendered cuts that are prepared (work/<id>/words.json, ready for /shorts)
    or have a prepare / /shorts job: pasted links and running generations show up here too."""
    out = []
    if not WORK.is_dir():
        return out
    ids = {wd.name for wd in WORK.iterdir() if wd.is_dir() and not wd.name.startswith(".") and wd.name != "discover"}
    ids |= {j.meta.get("vid") for j in _all_jobs() if j.kind in ("prepare", "shorts") and j.meta.get("vid")}
    cfg = load_discover_cfg()
    act, pids = active_id(cfg), {p["id"] for p in profiles(cfg)}
    for vid in ids:
        if not _owner_visible(vid, act, pids):
            continue
        wd = WORK / vid
        words = wd / "words.json"
        job = _latest_job(vid)
        if _load(OUTPUT / vid / "results.json", {}):
            if not (job and job.kind == "shorts" and job.status in ("queued", "running")):
                continue
        if not words.exists() and not job:
            continue
        info = _load(wd / "info.json", {})
        out.append({"id": vid, "title": info.get("title") or (job.title if job and job.kind == "prepare" else "") or vid,
                    "channel": (info.get("channel") or info.get("uploader") or "").strip(),
                    "duration": info.get("duration") or 0, "prepared": words.exists(),
                    "prepared_at": words.stat().st_mtime if words.exists() else (job.started or time.time()),
                    "work_bytes": _size(wd) if wd.is_dir() else 0,
                    "job": job.summary() if job else None,
                    "report": (wd / "shorts_report.md").exists(), "theme": video_theme_id(vid),
                    "url": info.get("webpage_url") or f"https://www.youtube.com/watch?v={vid}"})
    return sorted(out, key=lambda v: -v["prepared_at"])


def discover_hide(vid, hidden=True) -> dict:
    pdir = profile_dir(_profile(_channels_cfg())["id"])
    pdir.mkdir(parents=True, exist_ok=True)
    h = set(_load(pdir / "hidden.json", []))
    (h.add if hidden else h.discard)(str(vid))
    _save(pdir / "hidden.json", sorted(h))
    return {"ok": True}


def _norm(name) -> str:
    return str(name or "").strip().lower()


def _is_blocked(v: dict, blocked: list[dict]) -> bool:
    for c in blocked:
        if (_norm(c.get("name")) and _norm(c.get("name")) == _norm(v.get("channel"))) \
                or (c.get("channel_id") and c.get("channel_id") == v.get("channel_id")) \
                or (c.get("url") and c.get("url") == v.get("channel_url")):
            return True
    return False


def set_block(channel, blocked=True, url=None, channel_id=None) -> dict:
    """Active profile's blacklist: the channel never shows up in its Descobrir."""
    name = str(channel).strip()
    if not name:
        raise ApiError("canal sem nome")
    cfg = _channels_cfg()
    p = _profile(cfg)
    bl = p.setdefault("blocked", [])
    bl[:] = [c for c in bl if _norm(c.get("name")) != _norm(name)]
    if blocked:
        bl.append({k: v for k, v in (("name", name), ("url", url), ("channel_id", channel_id)) if v})
        # bloquear tira dos "meus canais" do perfil
        p["channels"] = [c for c in p.get("channels", []) if _norm(c.get("name")) != _norm(name)]
        if not p["channels"]:
            p.pop("only_channels", None)
    _save_cfg(cfg)
    return {"ok": True}


CHANNEL_RE = re.compile(r"^(?:https?://)?(?:www\.|m\.)?youtube\.com/(@[\w.\-%]+|channel/UC[\w-]{22}|c/[\w.\-%]+|user/[\w.\-%]+)", re.I)


def channel_url(raw) -> str:
    """'@Akitando', 'youtube.com/@Akitando/videos', '.../channel/UC…' → canonical channel url."""
    s = str(raw or "").strip()
    if re.fullmatch(r"@[\w.\-]+", s):
        return "https://www.youtube.com/" + s
    if re.fullmatch(r"UC[\w-]{22}", s):
        return "https://www.youtube.com/channel/" + s
    m = CHANNEL_RE.match(s)
    if not m:
        raise ApiError("cole o link do canal (youtube.com/@nome) ou o @nome")
    return "https://www.youtube.com/" + m.group(1)


def _resolve_channel(url: str) -> dict:
    """Name and id of a channel (1 flat request on its uploads; without login first)."""
    import yt_dlp
    from common import ydl_auth
    last = None
    for extra in ({}, ydl_auth()):
        opts = {"quiet": True, "no_warnings": True, "extract_flat": True, "playlistend": 1,
                "skip_download": True, **extra}
        try:
            with yt_dlp.YoutubeDL(opts) as y:
                r = y.extract_info(url + "/videos", download=False) or {}
        except Exception as e:  # noqa: BLE001
            last = e
            continue
        name = r.get("channel") or r.get("uploader") or re.sub(r" - (Videos|Vídeos)$", "", r.get("title") or "")
        if name:
            return {"name": name.strip(), "channel_id": r.get("channel_id") or r.get("id")}
    msg = str(last or "").splitlines()[0][:160] if last else ""
    raise ApiError("não achei esse canal no YouTube" + (f" ({msg})" if msg else ""))


def channel_add(d: dict) -> dict:
    """Hand-picked source channel for the active profile: its recent uploads enter every search."""
    url = channel_url(d.get("url"))
    cfg = _channels_cfg()
    p = _profile(cfg)
    chans = p.setdefault("channels", [])
    c = next((x for x in chans if x["url"].rstrip("/").lower() == url.lower()), None)
    if c is None:
        known = next((x for x in cfg.get("channels", []) if x.get("url", "").rstrip("/").lower() == url.lower()), None)
        info = {"name": known["name"], "channel_id": known.get("channel_id")} if known else _resolve_channel(url)
        c = next((x for x in chans if _norm(x.get("name")) == _norm(info["name"])
                  or (info["channel_id"] and x.get("channel_id") == info["channel_id"])), None)
        if c is None:
            c = {"name": info["name"], "url": url}
            chans.append(c)
        if info.get("channel_id"):
            c["channel_id"] = info["channel_id"]
    p["blocked"] = [x for x in p.get("blocked", []) if _norm(x.get("name")) != _norm(c["name"])]
    _save_cfg(cfg)
    return {"ok": True, "name": c["name"], **profiles_data()}


def channel_remove(d: dict) -> dict:
    """Take a hand-picked channel out of the active profile."""
    cfg = _channels_cfg()
    p = _profile(cfg)
    name = _norm(d.get("name"))
    before = len(p.get("channels", []))
    p["channels"] = [c for c in p.get("channels", []) if _norm(c.get("name")) != name]
    if len(p["channels"]) == before:
        raise ApiError("canal não encontrado")
    if not p["channels"]:
        p.pop("only_channels", None)
    _save_cfg(cfg)
    return {"ok": True, **profiles_data()}


def set_permission(channel, permission, url=None) -> dict:
    if permission not in ("sim", "nao", "?"):
        raise ApiError(f"permissão inválida: {permission}")
    name = str(channel).strip()
    if not name:
        raise ApiError("canal sem nome")
    cfg = _channels_cfg()
    chans = cfg.setdefault("channels", [])
    for c in chans:
        if c.get("name", "").strip().lower() == name.lower():
            c["permission"] = permission
            break
    else:  # canal novo: só a permissão (vale para todos os perfis)
        chans.append({"name": name, "url": url or "", "permission": permission})
    _save_cfg(cfg)
    return {"ok": True}


# ---------- atualização: reinicia sozinho quando o código muda, sem matar tarefa ----------

BOOT = str(int(time.time() * 1000))
CODE = (PIPE / "gallery.py", PIPE / "common.py")  # o que o processo da galeria importa
LIFE = {"pending": None, "restart": False, "srv": None, "argv": []}


def _code_mtime() -> float:
    return max((p.stat().st_mtime for p in CODE if p.exists()), default=0.0)


CODE_AT_BOOT = _code_mtime()


def _busy_jobs() -> list[Job]:
    """Running jobs a restart would break. /shorts and render write to a log file and the new
    gallery re-attaches to them, so they don't hold the restart back."""
    return [j for j in JOBS.values() if j.status == "running" and not j.logfile]


def _code_ok() -> str | None:
    """The new code must at least import, or the restart would take the gallery down."""
    r = subprocess.run([PY, str(PIPE / "gallery.py"), "--selftest"], cwd=ROOT, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW, timeout=60)
    return None if r.returncode == 0 else (r.stderr or r.stdout).strip().splitlines()[-1][:200]


def _watch_code() -> None:
    seen = CODE_AT_BOOT
    while True:
        time.sleep(2)
        m = _code_mtime()
        if m <= CODE_AT_BOOT:
            continue
        if m != seen:  # still being saved: wait for it to settle
            seen = m
            LIFE["pending"] = "código novo"
            continue
        err = _code_ok()
        if err:
            LIFE["pending"] = f"código novo com erro: {err}"
            seen = m
            while _code_mtime() == m:  # wait for the next save
                time.sleep(2)
            continue
        busy = _busy_jobs()
        if busy:
            LIFE["pending"] = f"esperando {len(busy)} tarefa(s) terminar"
            continue
        LIFE["restart"] = True
        save_jobs()
        LIFE["srv"].shutdown()
        return


def _ui_mtime() -> int:
    return int(max((p.stat().st_mtime for p in UI.rglob("*") if p.is_file()), default=0))


def version() -> dict:
    busy = _busy_jobs()
    return {"boot": BOOT, "ui": _ui_mtime(),
            "pending": LIFE["pending"], "running": len(busy),
            "jobs": [j.summary() for j in _all_jobs()  # + os rodados pelo terminal (common.track_run)
                     if j.status in ("queued", "running", "waiting") or (j.ended and time.time() - j.ended < 120)]}


POST_ROUTES = {
    "/api/meta": lambda d: set_meta(d["source"], d["clip"], d.get("title"), d.get("description"), d.get("hashtags")),
    "/api/cover/meta": lambda d: set_cover_meta(d["source"], d["clip"], d.get("text"), d.get("scene"), d.get("style")),
    "/api/cover/upload": lambda d: cover_upload(d["source"], d["clip"], d["data"]),
    "/api/cover/suggest": lambda d: cover_suggest(d["source"], d.get("clip")),
    "/api/cover/delete": lambda d: cover_delete(d["source"], d["clip"], d["file"]),
    "/api/trim": lambda d: trim_save(d["source"], d["clip"], d["segments"], d.get("fixes"), d.get("fix_all"),
                                     d.get("music", False), d.get("music_lufs"), d.get("hold")),
    "/api/music/upload": lambda d: music_upload(d.get("name"), d["data"]),
    "/api/rerender": lambda d: rerender(d["source"], d["clip"]),
    "/api/music/volume": lambda d: music_volume(d["source"], d.get("clip"), d.get("music_lufs"), d.get("all", False)),
    "/api/rerender-all": lambda d: rerender_all(d["source"], d.get("include_published", False)),
    "/api/delete-source": lambda d: delete_source(d["source"]),
    "/api/shorts/run": lambda d: shorts_run(d["id"]),
    "/api/shorts/regen": lambda d: shorts_regen(d["id"], d.get("avoid", True)),
    "/api/video/profile": lambda d: set_video_profile(d["id"], d.get("profile")),
    "/api/status": lambda d: set_status(d["source"], d["clip"], d["status"]),
    "/api/kind": lambda d: set_kind(d["source"], d["clip"], d["kind"]),
    "/api/delete": lambda d: delete(d["source"], d.get("clip")),
    "/api/restore": lambda d: restore(d["item"]),
    "/api/trash/empty": lambda d: trash_empty(),
    "/api/delete-work": lambda d: delete_work(d["source"]),
    "/api/delete-video": lambda d: delete_video(d["source"]),
    "/api/block": lambda d: set_block(d["channel"], d.get("blocked", True), d.get("url"), d.get("channel_id")),
    "/api/discover/run": lambda d: discover_run(d.get("days")),
    "/api/profiles/save": profile_save,
    "/api/profiles/select": lambda d: profile_select(d["id"]),
    "/api/profiles/delete": lambda d: profile_delete(d["id"], d.get("move_to")),
    "/api/channels/add": channel_add,
    "/api/channels/remove": channel_remove,
    "/api/discover/auto": discover_auto,
    "/api/discover/hide": lambda d: discover_hide(d["id"], d.get("hidden", True)),
    "/api/permission": lambda d: set_permission(d["channel"], d["permission"], d.get("url")),
    "/api/thumbs": lambda d: thumbs_run(d["source"], d.get("clip")),
    "/api/prepare": lambda d: prepare_run(d.get("id"), d.get("title", ""), d.get("max_height"),
                                          d.get("url"), d.get("then_shorts", False)),
    "/api/jobs/cancel": lambda d: job_cancel(d["key"]),
    "/api/jobs/retry": lambda d: job_retry(d["key"]),
}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # quiet
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data, code: int = 200) -> None:
        self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            return self._send(200, (UI / "index.html").read_bytes(), "text/html; charset=utf-8")
        if path.startswith("/ui/"):  # css/js da página
            f = (UI / unquote(path[len("/ui/"):])).resolve()
            if not f.is_file() or UI.resolve() not in f.parents:
                return self._send(404, b"not found", "text/plain")
            ctype = {".js": "text/javascript", ".css": "text/css"}.get(f.suffix, mimetypes.guess_type(f.name)[0] or "application/octet-stream")
            return self._send(200, f.read_bytes(), ctype + ("; charset=utf-8" if ctype.startswith("text/") else ""))
        if path == "/api/shorts":
            return self._json(collect())
        if path == "/api/profiles":
            return self._json(profiles_data())
        if path == "/api/lives":
            q = parse_qs(urlparse(self.path).query)
            return self._json(recent_lives(bool(q.get("force"))))
        if path == "/api/discover":
            q = parse_qs(urlparse(self.path).query)
            d = discover_data((q.get("run") or [None])[0])
            d["streamer"] = bool(_channels_cfg().get("streamer"))  # instalação de streamer: tela simplificada
            return self._json(d)
        if path == "/api/music":
            return self._json({"tracks": music_tracks(), "default": MUSIC_LUFS})
        if path == "/api/jobs":
            return self._json(jobs_list())
        if path == "/api/jobs/log":
            q = parse_qs(urlparse(self.path).query)
            try:
                return self._json(job_log((q.get("key") or [""])[0]))
            except ApiError as e:
                return self._json({"error": str(e)}, 404)
        if path == "/api/trash":
            return self._json(trash_list())
        if path == "/api/version":
            return self._json(version())
        if path == "/api/trim":
            q = parse_qs(urlparse(self.path).query)
            try:
                return self._json(trim_info((q.get("source") or [""])[0], (q.get("clip") or ["0"])[0]))
            except (ApiError, ValueError) as e:
                return self._json({"error": str(e)}, 400)
        if path == "/api/clipwords":
            q = parse_qs(urlparse(self.path).query)
            try:
                return self._json(clip_words((q.get("source") or [""])[0], (q.get("clip") or ["0"])[0]))
            except (ApiError, ValueError) as e:
                return self._json({"error": str(e)}, 400)
        if path == "/api/report":
            q = parse_qs(urlparse(self.path).query)
            vid = (q.get("id") or [""])[0]
            p = WORK / vid / "shorts_report.md"
            if not SRC_RE.match(vid) or not p.exists():
                return self._json({"error": "sem relatório"}, 404)
            return self._json({"text": p.read_text(encoding="utf-8")})
        if path.startswith("/video/"):
            return self._video(OUTPUT, unquote(path[len("/video/"):]))
        if path.startswith("/music/"):  # ouvir a trilha no editor
            return self._video(MUSIC_DIR, unquote(path[len("/music/"):]))
        if path.startswith("/source/"):  # vídeo original, para ouvir as bordas ao ajustar um corte
            vid = unquote(path[len("/source/"):])
            if not SRC_RE.match(vid):
                return self._send(404, b"not found", "text/plain")
            try:
                media = stream.media(WORK / vid)
            except FileNotFoundError:
                return self._send(404, b"not found", "text/plain")
            return self._video(WORK, f"{vid}/{media.name}")
        self._send(404, b"not found", "text/plain")

    def _video(self, base: Path, rel: str):
        f = (base / rel).resolve()
        if base.resolve() not in f.parents or not f.is_file():
            return self._send(404, b"not found", "text/plain")
        size = f.stat().st_size
        start, end = 0, size - 1
        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes="):  # seeking in <video> needs range requests
            a, _, b = rng[6:].partition("-")
            start = int(a) if a else max(0, size - int(b))
            end = int(b) if a and b else size - 1
            end = min(end, size - 1, start + RANGE_CAP - 1)
            self.send_response(HTTPStatus.PARTIAL_CONTENT)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(f.name)[0] or "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        with f.open("rb") as fh:
            fh.seek(start)
            left = end - start + 1
            try:
                while left > 0:
                    chunk = fh.read(min(1 << 20, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
            except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
                pass  # browser cancelled (normal while seeking)

    def do_POST(self):
        route = POST_ROUTES.get(urlparse(self.path).path)
        if not route:
            return self._send(404, b"not found", "text/plain")
        try:
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self._json(route(json.loads(raw) if raw else {}))
        except ApiError as e:
            self._json({"error": str(e)}, 400)
        except (ValueError, KeyError, TypeError) as e:
            self._json({"error": f"pedido inválido: {e}"}, 400)
        except OSError as e:
            self._json({"error": f"erro de arquivo: {e}"}, 500)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-open", action="store_true")
    ap.add_argument("--no-reload", action="store_true", help="não reiniciar sozinho quando o código mudar")
    ap.add_argument("--wait-pid", type=int, default=None, help=argparse.SUPPRESS)
    ap.add_argument("--selftest", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.selftest:  # usado antes de um reinício automático: o código novo pelo menos importa
        return
    if a.wait_pid:  # reinício automático: espera a galeria antiga soltar a porta e as tarefas
        for _ in range(80):
            if not _pid_alive(a.wait_pid):
                break
            time.sleep(0.25)
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    LIFE["srv"] = srv
    if (n := restore_jobs()):
        print(f"{n} tarefa(s) pendente(s) retomada(s)", flush=True)
    url = f"http://localhost:{a.port}"
    print(f"Galeria em {url}  (Ctrl+C para sair)", flush=True)
    if not a.no_open:
        threading.Timer(0.6, webbrowser.open, args=[url]).start()
    if not a.no_reload:
        threading.Thread(target=_watch_code, daemon=True).start()
    threading.Thread(target=_auto_discover_loop, daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    srv.server_close()
    if LIFE["restart"]:
        flags = (getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        log = open(WORK / ".gallery.log", "ab")
        subprocess.Popen([PY, str(PIPE / "gallery.py"), "--no-open", "--port", str(a.port),
                          "--wait-pid", str(os.getpid())], cwd=ROOT, stdin=subprocess.DEVNULL,
                         stdout=log, stderr=subprocess.STDOUT, creationflags=flags, close_fds=True)
        print("Código novo: reiniciando a galeria", flush=True)
        os._exit(0)


if __name__ == "__main__":
    main()
