"""Shared helpers: paths, CUDA DLL setup, ffmpeg helpers."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT / "work"
OUTPUT = ROOT / "output"
MODELS = ROOT / "models"
FONTS = ROOT / "fonts"


def _load_dotenv(path: Path = ROOT / ".env") -> None:
    """KEY=value lines from .env (gitignored) into os.environ; real env vars win."""
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return
    for ln in lines:
        ln = ln.strip()
        if not ln or ln.startswith("#") or "=" not in ln:
            continue
        k, v = ln.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()

FACE_MODEL = MODELS / "face_detection_yunet_2023mar.onnx"
FACE_MODEL_URL = (
    "https://github.com/opencv/opencv_zoo/raw/main/models/"
    "face_detection_yunet/face_detection_yunet_2023mar.onnx"
)

LANDMARK_MODEL = MODELS / "face_landmarker.task"
LANDMARK_MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/face_landmarker/"
    "face_landmarker/float16/latest/face_landmarker.task"
)
HAND_MODEL = MODELS / "hand_landmarker.task"
HAND_MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/hand_landmarker/"
    "hand_landmarker/float16/latest/hand_landmarker.task"
)

# YouTube às vezes exige login ("Sign in to confirm you're not a bot"), em geral depois de
# muitas requisições do mesmo IP. Cookies de uma conta logada resolvem:
#   1. cookies.txt na raiz do projeto (formato Netscape, exportado do navegador) — preferido
#   2. variável YT_COOKIES_BROWSER=firefox (ou edge/chrome; Chrome no Windows costuma falhar)
COOKIES_FILE = ROOT / "cookies.txt"
BOT_CHECK = "Sign in to confirm"


_cookie_snaps: dict[int, dict] = {}  # thread id -> {"key", "path"}
_cookie_lock = threading.Lock()


def _cookie_cleanup() -> None:
    for s in list(_cookie_snaps.values()):
        try:
            os.unlink(s["path"])
        except Exception:
            pass


def _cookies_snapshot() -> str | None:
    with _cookie_lock:
        return _cookies_snapshot_locked()


def _cookies_snapshot_locked() -> str | None:
    """Private, validated copy of cookies.txt for this thread.

    yt-dlp writes the cookie jar back to `cookiefile` when each YoutubeDL closes. With several
    instances in parallel (discover.py's worker threads, gallery + prepare) sharing one file, one
    would read it while another was rewriting it ("does not look like a Netscape format cookies
    file"). Each thread now reads/writes its own copy; the user's cookies.txt is never rewritten.
    """
    import atexit
    import tempfile
    tid = threading.get_ident()
    _cookie_snap = _cookie_snaps.setdefault(tid, {})
    try:
        st = COOKIES_FILE.stat()
    except OSError:
        return None
    if st.st_size == 0:
        return None
    key = (st.st_mtime_ns, st.st_size)
    if _cookie_snap.get("key") == key and Path(_cookie_snap["path"]).exists():
        return _cookie_snap["path"]
    from yt_dlp.cookies import YoutubeDLCookieJar
    data = None
    for _ in range(5):  # the user may be saving a new export right now
        tmp = None
        try:
            raw = COOKIES_FILE.read_bytes()
            fd, tmp = tempfile.mkstemp(prefix="yt-cookies-", suffix=".txt")
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw)
            YoutubeDLCookieJar(tmp).load()
            data = tmp
            break
        except Exception:
            if tmp:
                try:
                    os.unlink(tmp)
                except Exception:
                    pass
            time.sleep(0.4)
    if not data:
        _cookie_snaps.pop(tid, None)
        print("[cookies] cookies.txt inválido (não é formato Netscape) — seguindo sem login",
              file=sys.stderr)
        return None
    old = _cookie_snap.get("path")
    _cookie_snap.update(key=key, path=data)
    if old:
        try:
            os.unlink(old)
        except Exception:
            pass
    if not _cookie_snaps.get(0):
        _cookie_snaps[0] = {"path": ""}  # marker: cleanup registered
        atexit.register(_cookie_cleanup)
    return data


def ydl_auth() -> dict:
    """Extra yt-dlp options with the user's YouTube cookies, when configured."""
    snap = _cookies_snapshot()
    if snap:
        return {"cookiefile": snap}
    browser = os.environ.get("YT_COOKIES_BROWSER", "").strip()
    if browser:
        return {"cookiesfrombrowser": (browser,)}
    return {}


AUTH_COOKIES = {"SAPISID", "__Secure-1PSID", "__Secure-3PSID", "SID", "LOGIN_INFO"}


def cookies_status() -> dict:
    """What the pipeline will use to authenticate on YouTube, and whether it still looks valid."""
    import time
    browser = os.environ.get("YT_COOKIES_BROWSER", "").strip()
    if not (COOKIES_FILE.exists() and COOKIES_FILE.stat().st_size > 0):
        return {"mode": "browser", "browser": browser} if browser else {"mode": "none"}
    now = time.time()
    expiries, n, yt = [], 0, False
    for line in COOKIES_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        elif not line.strip() or line.startswith("#"):
            continue
        f = line.split("\t")
        if len(f) < 7:
            continue
        n += 1
        domain, name = f[0], f[5]
        if "youtube.com" in domain:
            yt = True
        if name in AUTH_COOKIES and ("youtube.com" in domain or "google.com" in domain):
            try:
                exp = float(f[4])
            except ValueError:
                exp = 0
            if exp > 0:
                expiries.append(exp)
    st = {"mode": "file", "cookies": n, "youtube": yt, "logged": bool(expiries),
          "mtime": COOKIES_FILE.stat().st_mtime}
    if expiries:
        st["expires"] = min(expiries)
        st["expired"] = min(expiries) < now
    return st


BOT_HELP = (
    "O YouTube pediu login para baixar (checagem anti-robô; costuma vir depois de muitas "
    "requisições do mesmo IP). Saídas:\n"
    "  a) esperar algumas horas e tentar de novo;\n"
    "  b) salvar os cookies do YouTube em cookies.txt na raiz do projeto (extensão "
    "'Get cookies.txt LOCALLY', numa janela anônima logada, de preferência numa conta "
    "secundária) — o pipeline usa sozinho;\n"
    "  c) ou definir YT_COOKIES_BROWSER=firefox se você usa o Firefox logado."
)

OUT_W, OUT_H, OUT_FPS = 1080, 1920, 30

# Windows consoles default to cp1252; force UTF-8 so accents print fine.
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def setup_cuda_dlls() -> None:
    """Expose pip-installed NVIDIA DLLs (cublas/cudnn) to ctranslate2 on Windows."""
    if os.name != "nt":
        return
    nvidia = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    if not nvidia.exists():
        return
    for bin_dir in nvidia.glob("*/bin"):
        os.add_dll_directory(str(bin_dir))
        os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")


def cpu_threads() -> int:
    """Threads the heavy steps may use: SHORTS_THREADS (the gallery sets half the cores in
    eco mode, so the machine stays usable); 0 = no cap (library default)."""
    try:
        return max(0, int(os.environ.get("SHORTS_THREADS", "0")))
    except ValueError:
        return 0


def ff_threads() -> list[str]:
    """ffmpeg args capping decode/filter threads (put before -i), empty without a cap."""
    n = cpu_threads()
    return ["-threads", str(n), "-filter_threads", str(n)] if n else []


def ffmpeg_bin() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        sys.exit("ffmpeg não encontrado no PATH.")
    return exe


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=True, **kw)


def probe(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout
    return json.loads(out)


def video_size(path: Path) -> tuple[int, int, float]:
    info = probe(path)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    num, den = v.get("avg_frame_rate", "30/1").split("/")
    fps = float(num) / float(den) if float(den) else 30.0
    return int(v["width"]), int(v["height"]), fps


def load_audio(path: Path, sr: int = 16000):
    """Decode audio to mono float32 via ffmpeg (avoids PyAV API breakage)."""
    import numpy as np

    # Streamed into one growing buffer: capture_output + copy held the audio twice
    # (a 4 h podcast at 16 kHz is ~0.9 GB of float32).
    p = subprocess.Popen(
        [ffmpeg_bin(), "-v", "error", *ff_threads(), "-i", str(path), "-vn", "-ac", "1",
         "-ar", str(sr), "-f", "f32le", "-"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    buf = bytearray()
    while chunk := p.stdout.read(1 << 22):
        buf += chunk
    err = p.stderr.read()
    if p.wait():
        raise subprocess.CalledProcessError(p.returncode, "ffmpeg", stderr=err)
    return np.frombuffer(buf[: len(buf) // 4 * 4], np.float32)


_ENCODER: list[str] | None = None


def video_encoder_args() -> list[str]:
    """Prefer NVENC (fast, free on NVIDIA GPUs); fall back to libx264."""
    global _ENCODER
    if _ENCODER is not None:
        return _ENCODER
    test = subprocess.run(
        [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
         "color=black:s=256x256:d=0.2", "-c:v", "h264_nvenc", "-f", "null", "-"],
        capture_output=True, check=False,
    )
    if test.returncode == 0:
        _ENCODER = ["-c:v", "h264_nvenc", "-preset", "p6", "-tune", "hq", "-rc", "vbr",
                    "-cq", "20", "-b:v", "0", "-maxrate", "16M", "-bufsize", "32M",
                    "-profile:v", "high"]
    else:
        _ENCODER = ["-c:v", "libx264", "-preset", "medium", "-crf", "19", "-profile:v", "high"]
    return _ENCODER


def fmt_ts(t: float) -> str:
    m, s = divmod(max(t, 0.0), 60)
    h, m = divmod(int(m), 60)
    return f"{h}:{m:02d}:{s:04.1f}" if h else f"{m:02d}:{s:04.1f}"


def load_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def save_json(path: Path, data) -> None:
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------- profiles (one per channel of yours)
DISCOVER_CFG = ROOT / "discover.json"
DISCOVER_DIR = WORK / "discover"
AUTO_DEFAULT = {"on": False, "hour": 8}


def slug(text: str) -> str:
    import unicodedata

    s = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-") or "perfil"


def save_discover_cfg(cfg: dict) -> None:
    """Keep discover.json readable: one source channel per line; never write a broken file."""
    chans = cfg.get("channels", [])
    body = {k: v for k, v in cfg.items() if k != "channels"}
    txt = json.dumps(body, ensure_ascii=False, indent=2)
    lines = ",\n".join("    " + json.dumps(c, ensure_ascii=False) for c in chans)
    txt = txt[:-2] + (",\n" if body else "\n") + '  "channels": [\n' + lines + ("\n" if chans else "") + "  ]\n}\n"
    json.loads(txt)
    DISCOVER_CFG.write_text(txt, encoding="utf-8")


def _migrate_themes(cfg: dict) -> dict:
    """Old config (niches in "themes") → profiles, starting from zero: the old file is kept as
    discover.themes-backup.json, the source-channel list keeps only name/url/permission, and
    rankings made before profiles move to work/discover/_antigo/."""
    import shutil

    bak = ROOT / "discover.themes-backup.json"
    if not bak.exists():
        shutil.copy2(DISCOVER_CFG, bak)
    for k in ("themes", "auto", "queries", "dev_penalty"):
        cfg.pop(k, None)
    cfg["channels"] = [{k: c[k] for k in ("name", "url", "permission") if k in c}
                       for c in cfg.get("channels", []) if c.get("name")]
    cfg["profiles"] = []
    cfg.pop("active", None)
    old = DISCOVER_DIR / "_antigo"
    olds = list(DISCOVER_DIR.glob("20*")) + [DISCOVER_DIR / n for n in ("stats", "hidden.json")
                                              if (DISCOVER_DIR / n).exists()]
    for f in olds:
        old.mkdir(parents=True, exist_ok=True)
        shutil.move(str(f), str(old / f.name))
    save_discover_cfg(cfg)
    return cfg


def load_discover_cfg() -> dict:
    """discover.json (global search settings + profiles), migrated from niches on first read."""
    try:
        cfg = json.loads(DISCOVER_CFG.read_text(encoding="utf-8"))
    except FileNotFoundError:
        cfg = {}
    if "profiles" not in cfg and ("themes" in cfg or "queries" in cfg):
        cfg = _migrate_themes(cfg)
    cfg.setdefault("profiles", [])
    return cfg


def profiles(cfg: dict) -> list[dict]:
    """Normalized profiles: each one is a channel of yours with its own search (queries,
    keywords topic filter or filter="tech", dev_penalty, only_channels, channels = hand-picked
    source channels), blocked channels, daily search (auto) and /shorts profile text/hashtags."""
    out, seen = [], set()
    for p in cfg.get("profiles") or []:
        pid = p.get("id") or slug(p.get("name", ""))
        if pid in seen:
            continue
        seen.add(pid)
        out.append({**p, "id": pid, "name": p.get("name") or pid,
                    "queries": [q.strip() for q in p.get("queries", []) if str(q).strip()],
                    "keywords": [k.strip() for k in p.get("keywords", []) if str(k).strip()],
                    "channels": [c for c in p.get("channels", []) if isinstance(c, dict) and c.get("url")],
                    "blocked": [c for c in p.get("blocked", []) if isinstance(c, dict)],
                    "auto": {**AUTO_DEFAULT, **(p.get("auto") or {})}})
    return out


def active_profile(cfg: dict, pid: str | None = None) -> dict | None:
    ps = profiles(cfg)
    want = pid or cfg.get("active")
    return next((p for p in ps if p["id"] == want), None) or (None if pid else (ps[0] if ps else None))


def profile_dir(pid: str) -> Path:
    """work/discover/<profile>: rankings, stats and discarded videos of that profile."""
    return DISCOVER_DIR / pid


def video_theme_id(vid: str) -> str | None:
    """Profile (channel of yours) a source video belongs to (work/<id>/theme.json)."""
    p = WORK / vid / "theme.json"
    try:
        return json.loads(p.read_text(encoding="utf-8")).get("id") or None
    except (OSError, ValueError):
        return None


def write_video_theme(vid: str, theme: dict) -> None:
    """Owner profile + snapshot of its /shorts profile text (refreshed on every generation)."""
    d = WORK / vid
    d.mkdir(parents=True, exist_ok=True)
    save_json(d / "theme.json", {"id": theme["id"], "name": theme.get("name", theme["id"]),
                                 "profile": theme.get("profile", ""),
                                 "hashtags": theme.get("hashtags", []),
                                 "product_goal": theme.get("product_goal")})


# ---------------------------------------------------------------- runs started outside the gallery
RUNS_DIR = WORK / ".runs"


class _Tee:
    def __init__(self, stream, fh):
        self.stream, self.fh = stream, fh

    def write(self, s):
        try:
            self.fh.write(s)
            self.fh.flush()
        except (OSError, ValueError):
            pass
        return self.stream.write(s)

    def flush(self):
        self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)


_RUN: dict = {}


def track_run(kind: str, vid: str | None = None, title: str = "") -> None:
    """prepare.py/render.py run by hand (terminal, /shorts in a chat): leave a marker + a copy of
    the output in work/.runs/<pid>.json|.log so the gallery shows the run like one of its own jobs.
    Gallery jobs set SHORTS_GALLERY_JOB (it tracks those itself) and skip this."""
    if os.environ.get("SHORTS_GALLERY_JOB"):
        return
    import atexit

    pid = os.getpid()
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    if not _RUN:
        log = RUNS_DIR / f"{pid}.log"
        fh = open(log, "a", encoding="utf-8")  # noqa: SIM115 - lives as long as the process
        sys.stdout, sys.stderr = _Tee(sys.stdout, fh), _Tee(sys.stderr, fh)
        _RUN.update(pid=pid, kind=kind, started=time.time(), log=log.name, argv=sys.argv[1:])
        atexit.register(lambda: _RUN.update(ended=time.time()) or _save_run())
    if vid:
        _RUN["vid"] = vid
    if title:
        _RUN["title"] = title
    _save_run()


def _save_run() -> None:
    try:
        tmp = RUNS_DIR / f"{_RUN['pid']}.json.tmp"
        tmp.write_text(json.dumps(_RUN, ensure_ascii=False), encoding="utf-8")
        tmp.replace(RUNS_DIR / f"{_RUN['pid']}.json")
    except OSError:
        pass
