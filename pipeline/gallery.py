"""Local gallery ("mesa de luz") to review and publish rendered Shorts.

Usage:
    python pipeline/gallery.py            # http://localhost:8765 (opens the browser)
    python pipeline/gallery.py --port 9000 --no-open

Reads output/<id>/results.json + work/<id>/clips.json + work/<id>/info.json on every
request, so freshly rendered clips show up on reload. Per-clip state (revisar →
aprovado → publicado) lives in output/<id>/status.json (old published.json is migrated).

Deleting never removes files directly: clips and whole sources go to output/.lixeira/,
from where they can be restored. The only permanent delete is work/<id>/ (optional,
explicit) and "Esvaziar lixeira". Page lives in pipeline/gallery_ui/index.html.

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
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from collections import deque  # noqa: E402

from common import COOKIES_FILE, OUTPUT, ROOT, WORK, cookies_status  # noqa: E402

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
    cfg = _load(ROOT / "discover.json", {})
    return {c.get("name", "").strip().lower(): c.get("permission", "?") for c in cfg.get("channels", [])}


def _thumbs(vid: str, out_dir: Path, items: list) -> list[dict]:
    res = []
    for t in items:
        f = (out_dir / str(t.get("file", ""))).resolve()
        if f.is_file() and out_dir.resolve() in f.parents:
            res.append({"t": t.get("t", 0), "file": f.name, "why": t.get("why", ""),
                        "url": f"/video/{quote(vid)}/capas/{quote(f.name)}?v={int(f.stat().st_mtime)}"})
    return res


def collect() -> list[dict]:
    perm = permissions()
    sources = []
    dirs = [p for p in OUTPUT.iterdir() if p.is_dir() and not p.name.startswith(".")]
    for out_dir in sorted(dirs, key=lambda p: p.stat().st_mtime, reverse=True):
        vid = out_dir.name
        results = _load(out_dir / "results.json", {})
        clips = {str(c["id"]): c for c in _load(WORK / vid / "clips.json", {}).get("clips", [])}
        info = _load(WORK / vid / "info.json", {})
        status = load_status(out_dir)
        kinds = _load(out_dir / "kind.json", {})  # override manual feito na galeria
        thumbs = _load(out_dir / "thumbs.json", {})
        items = []
        for cid, r in sorted(results.items(), key=lambda kv: int(kv[0])):
            f = out_dir / Path(r.get("file", "")).name
            if not f.exists():
                continue
            c = clips.get(cid, {})
            items.append({
                "id": int(cid), "file": f.name,
                "url": f"/video/{quote(vid)}/{quote(f.name)}",
                "bytes": f.stat().st_size,
                "duration": r.get("duration"), "title": c.get("title", f.stem),
                "description": c.get("description", ""), "hashtags": c.get("hashtags", []),
                "score": c.get("score"), "kind": kinds.get(cid) or c.get("kind", "conteudo"),
                "why": c.get("why", ""), "products": c.get("products", []),
                "music": c.get("music"), "status": status.get(cid, "revisar"),
                "thumbs": _thumbs(vid, out_dir, thumbs.get(cid, [])),
            })
        channel = info.get("channel") or info.get("uploader") or ""
        work = WORK / vid
        sources.append({
            "id": vid, "title": info.get("title") or vid, "channel": channel,
            "url": info.get("webpage_url") or f"https://www.youtube.com/watch?v={vid}",
            "permission": perm.get(channel.strip().lower(), "?"),
            "output_bytes": _size(out_dir),
            "work_bytes": _size(work) if work.is_dir() else 0,
            "clips": items,
        })
        missing = [str(i["id"]) for i in items if not i["thumbs"]]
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


def restore(item_id) -> dict:
    item = _trash_item(item_id)
    meta = _load(item / "meta.json", {})
    src = str(meta.get("source", ""))
    target = (OUTPUT / src).resolve()
    if target.parent != OUTPUT.resolve() or not src or src.startswith("."):
        raise ApiError("item da lixeira corrompido (meta.json)")
    if meta.get("kind") == "source":
        if target.exists():
            raise ApiError(f"output/{src} já existe (foi renderizado de novo); apague essa versão antes")
        _move(item / "output", target)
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
DISCOVER_CFG = ROOT / "discover.json"
HIDDEN = DISCOVER_DIR / "hidden.json"
VID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class Job:
    def __init__(self, key: str, kind: str, cmd: list[str], title: str = ""):
        self.key, self.kind, self.cmd, self.title = key, kind, cmd, title
        self.lines: deque[str] = deque(maxlen=400)
        self.status = "queued"
        self.started = self.ended = None
        self.rc = None
        self.proc: subprocess.Popen | None = None
        self.attempt = 0
        self.bot = False
        self.retry_at: float | None = None
        self.timer: threading.Timer | None = None
        self.cookies_mtime = _cookies_mtime()

    def start(self) -> None:
        self.attempt += 1
        self.bot, self.retry_at, self.rc, self.ended = False, None, None, None
        self.cookies_mtime = _cookies_mtime()
        if self.attempt > 1:
            self.lines.append(f"— nova tentativa ({self.attempt}/{MAX_TRIES}) —")
        env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
        self.proc = subprocess.Popen(self.cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                     creationflags=NO_WINDOW)
        self.status, self.started = "running", time.time()
        threading.Thread(target=self._read, daemon=True).start()
        save_jobs()

    def _read(self) -> None:
        buf = b""
        while chunk := self.proc.stdout.read1(4096) if hasattr(self.proc.stdout, "read1") else self.proc.stdout.read(4096):
            buf += chunk
            *parts, buf = re.split(rb"[\r\n]+", buf)
            for line in parts:
                if line.strip():
                    self.lines.append(line.decode("utf-8", "replace"))
        if buf.strip():
            self.lines.append(buf.decode("utf-8", "replace"))
        self.rc = self.proc.wait()
        self.ended = time.time()
        recent = list(self.lines)[-40:]
        self.bot = self.rc != 0 and any(BOT_MARK in l or "pediu login" in l for l in recent)
        if self.status != "cancelled":
            self.status = "ok" if self.rc == 0 else "error"
            if self.bot:
                LAST_BOT.update(time=self.ended, cookies_mtime=_cookies_mtime())
                if self.kind == "prepare" and self.attempt < MAX_TRIES:
                    self.wait(RETRY_DELAYS[self.attempt - 1])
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
        if self.proc and self.proc.poll() is None:
            self.status = "cancelled"
            if os.name == "nt":  # kill the whole tree (yt-dlp, ffmpeg)
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.proc.pid)],
                               capture_output=True, creationflags=NO_WINDOW)
            else:
                self.proc.kill()

    def summary(self, tail: int = 1) -> dict:
        return {"key": self.key, "kind": self.kind, "title": self.title, "status": self.status,
                "started": self.started, "ended": self.ended, "rc": self.rc,
                "lines": list(self.lines)[-tail:], "bot": self.bot,
                "attempt": self.attempt, "max_tries": MAX_TRIES, "retry_at": self.retry_at,
                "progress": prepare_progress(self.lines) if self.kind == "prepare" and self.status == "running" else None}


DL_RE = re.compile(r"\[download\] (?P<name>[^:]+): +(?P<pct>\d+)% de (?P<size>[^·]+)·[^·]+·\s*(?:faltam|ETA) (?P<left>\S+)")
TR_RE = re.compile(r"\[transcribe\] (?P<a>[\d:.]+) / (?P<b>[\d:.]+)")
# fatia da barra geral de cada fase do prepare.py
PHASES = {"video": (0, 70, "Baixando vídeo"), "audio": (70, 80, "Baixando áudio"),
          "source": (0, 80, "Baixando"), "merge": (80, 82, "Juntando vídeo e áudio"),
          "model": (82, 84, "Carregando o Whisper"), "transcribe": (84, 100, "Transcrevendo")}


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
        lo, hi, label = PHASES[phase]
        return {"phase": phase, "label": label, "pct": pct, "left": left,
                "overall": round(lo + (hi - lo) * pct / 100)}
    return None


JOBS: dict[str, Job] = {}
JOBS_LOCK = threading.Lock()
MAX_TRIES = 3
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
    pend = [{"key": j.key, "cmd": j.cmd, "title": j.title, "status": j.status, "attempt": j.attempt,
             "retry_at": j.retry_at, "pid": j.proc.pid if j.proc and j.status == "running" else None}
            for j in list(JOBS.values()) if j.kind == "prepare" and j.status in ("queued", "running", "waiting")]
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
        if not str(d.get("key", "")).startswith("prepare:") or not d.get("cmd"):
            continue
        _kill_orphan(d.get("pid"))
        j = Job(d["key"], "prepare", d["cmd"], d.get("title", ""))
        j.attempt = max(0, int(d.get("attempt") or 1) - 1)  # start() counts the same attempt again
        j.lines.append("— retomado depois de reiniciar a galeria (continua de onde parou) —")
        JOBS[j.key] = j
        if d.get("status") == "waiting" and d.get("retry_at"):
            j.attempt += 1
            j.wait(max(5.0, d["retry_at"] - time.time()), note=False)
    _next_prepare()
    save_jobs()
    return len(saved)


def _cookies_mtime() -> float:
    try:
        return COOKIES_FILE.stat().st_mtime
    except OSError:
        return 0.0


def _wake_on_new_cookies() -> None:
    """A fresh cookies.txt is the fix for the block: retry waiting jobs immediately."""
    m = _cookies_mtime()
    for j in list(JOBS.values()):
        if j.status == "waiting" and m > j.cookies_mtime:
            j.requeue()


def health() -> dict:
    st = cookies_status()
    # cookies present, but YouTube refused anyway after they were saved → they were rejected
    if LAST_BOT and st.get("mode") == "file" and LAST_BOT.get("cookies_mtime") == st.get("mtime"):
        st["rejected"] = True
    st["last_bot"] = LAST_BOT.get("time")
    return {"cookies": st}


SERIAL = ("prepare", "thumbs")  # uma tarefa de cada tipo por vez (GPU / CPU pesada)


def _next_prepare() -> None:
    with JOBS_LOCK:
        for kind in SERIAL:
            if any(j.kind == kind and j.status == "running" for j in JOBS.values()):
                continue
            nxt = next((j for j in JOBS.values() if j.kind == kind and j.status == "queued"), None)
            if nxt:
                nxt.start()


def _add_job(job: Job) -> dict:
    with JOBS_LOCK:
        old = JOBS.get(job.key)
        if old and old.status in ("queued", "running", "waiting"):
            raise ApiError("isso já está na fila")
        JOBS[job.key] = job
        if job.kind not in SERIAL:
            job.start()
    save_jobs()
    if job.kind in SERIAL:
        _next_prepare()
    return {"ok": True, "job": job.summary()}


def jobs_list() -> dict:
    return {"jobs": [j.summary(tail=1) for j in sorted(JOBS.values(), key=lambda j: j.started or 9e18, reverse=True)]}


def job_log(key: str) -> dict:
    j = JOBS.get(key)
    if not j:
        raise ApiError("tarefa não encontrada")
    return j.summary(tail=400)


def job_retry(key: str) -> dict:
    j = JOBS.get(key)
    if not j or j.status != "waiting":
        raise ApiError("essa tarefa não está esperando nova tentativa")
    j.requeue()
    return {"ok": True}


def job_cancel(key: str) -> dict:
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


def discover_run(days=None) -> dict:
    cmd = [PY, str(PIPE / "discover.py")]
    if days:
        cmd += ["--days", str(int(days))]
    return _add_job(Job("discover", "discover", cmd, "Buscar vídeos em alta"))


def prepare_run(vid, title="", max_height=None) -> dict:
    vid = str(vid)
    if not VID_RE.match(vid):
        raise ApiError(f"id de vídeo inválido: {vid}")
    cmd = [PY, str(PIPE / "prepare.py"), f"https://www.youtube.com/watch?v={vid}"]
    if max_height:
        cmd += ["--max-height", str(int(max_height))]
    return _add_job(Job(f"prepare:{vid}", "prepare", cmd, str(title)[:120]))


# ---------- descobrir ----------

def _channels_cfg() -> dict:
    return _load(DISCOVER_CFG, {})


def _save_cfg(cfg: dict) -> None:
    """Keep discover.json readable: one channel per line."""
    chans = cfg.get("channels", [])
    body = {k: v for k, v in cfg.items() if k != "channels"}
    txt = json.dumps(body, ensure_ascii=False, indent=2)
    lines = ",\n".join("    " + json.dumps(c, ensure_ascii=False) for c in chans)
    txt = txt[:-2] + (',\n' if body else '\n') + '  "channels": [\n' + lines + "\n  ]\n}\n"
    json.loads(txt)  # never write a broken config
    DISCOVER_CFG.write_text(txt, encoding="utf-8")


def discover_data(run=None) -> dict:
    runs = sorted((p.stem for p in DISCOVER_DIR.glob("*.json") if p.name != HIDDEN.name), reverse=True)
    stamp = run if run in runs else (runs[0] if runs else None)
    items = _load(DISCOVER_DIR / f"{stamp}.json", []) if stamp else []
    hidden = set(_load(HIDDEN, []))
    perm = {c.get("name", "").strip().lower(): c.get("permission", "?") for c in _channels_cfg().get("channels", [])}
    for v in items:
        vid = v.get("id", "")
        wd, od = WORK / vid, OUTPUT / vid
        v["channel"] = (v.get("channel") or "").strip()
        v["permission"] = perm.get(v["channel"].lower(), "?")
        v["hidden"] = vid in hidden
        v["prepared"] = (wd / "words.json").exists()
        v["started"] = wd.is_dir() and not v["prepared"]
        v["cuts"] = len(_load(od / "results.json", {})) if od.is_dir() else 0
        job = JOBS.get(f"prepare:{vid}")
        v["job"] = job.summary() if job else None
    _wake_on_new_cookies()
    d = JOBS.get("discover")
    return {"health": health(), "prepared": prepared_sources(), "runs": runs, "stamp": stamp, "items": items, "job": d.summary(tail=1) if d else None,
            "days": _channels_cfg().get("days", 14)}


def prepared_sources() -> list[dict]:
    """Downloaded + transcribed (work/<id>/words.json) but no rendered cut yet: ready for /shorts."""
    out = []
    if not WORK.is_dir():
        return out
    for wd in WORK.iterdir():
        if not wd.is_dir() or wd.name.startswith(".") or wd.name == "discover":
            continue
        words = wd / "words.json"
        if not words.exists() or _load(OUTPUT / wd.name / "results.json", {}):
            continue
        info = _load(wd / "info.json", {})
        out.append({"id": wd.name, "title": info.get("title") or wd.name,
                    "channel": (info.get("channel") or info.get("uploader") or "").strip(),
                    "duration": info.get("duration") or 0, "prepared_at": words.stat().st_mtime,
                    "url": info.get("webpage_url") or f"https://www.youtube.com/watch?v={wd.name}"})
    return sorted(out, key=lambda v: -v["prepared_at"])


def discover_hide(vid, hidden=True) -> dict:
    DISCOVER_DIR.mkdir(parents=True, exist_ok=True)
    h = set(_load(HIDDEN, []))
    (h.add if hidden else h.discard)(str(vid))
    _save(HIDDEN, sorted(h))
    return {"ok": True}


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
    else:  # canal novo: guarda só a permissão; não entra no monitoramento
        chans.append({"name": name, "url": url or "", "permission": permission, "monitor": False})
    _save_cfg(cfg)
    return {"ok": True}


POST_ROUTES = {
    "/api/status": lambda d: set_status(d["source"], d["clip"], d["status"]),
    "/api/kind": lambda d: set_kind(d["source"], d["clip"], d["kind"]),
    "/api/delete": lambda d: delete(d["source"], d.get("clip")),
    "/api/restore": lambda d: restore(d["item"]),
    "/api/trash/empty": lambda d: trash_empty(),
    "/api/delete-work": lambda d: delete_work(d["source"]),
    "/api/discover/run": lambda d: discover_run(d.get("days")),
    "/api/discover/hide": lambda d: discover_hide(d["id"], d.get("hidden", True)),
    "/api/permission": lambda d: set_permission(d["channel"], d["permission"], d.get("url")),
    "/api/thumbs": lambda d: thumbs_run(d["source"], d.get("clip")),
    "/api/prepare": lambda d: prepare_run(d["id"], d.get("title", ""), d.get("max_height")),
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
        if path == "/api/shorts":
            return self._json(collect())
        if path == "/api/discover":
            q = parse_qs(urlparse(self.path).query)
            return self._json(discover_data((q.get("run") or [None])[0]))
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
        if path.startswith("/video/"):
            return self._video(unquote(path[len("/video/"):]))
        self._send(404, b"not found", "text/plain")

    def _video(self, rel: str):
        f = (OUTPUT / rel).resolve()
        if OUTPUT.resolve() not in f.parents or not f.is_file():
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
    a = ap.parse_args()
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    if (n := restore_jobs()):
        print(f"{n} preparo(s) pendente(s) retomado(s)", flush=True)
    url = f"http://localhost:{a.port}"
    print(f"Galeria em {url}  (Ctrl+C para sair)", flush=True)
    if not a.no_open:
        threading.Timer(0.6, webbrowser.open, args=[url]).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
