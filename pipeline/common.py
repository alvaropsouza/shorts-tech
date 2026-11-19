"""Shared helpers: paths, CUDA DLL setup, ffmpeg helpers."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT / "work"
OUTPUT = ROOT / "output"
MODELS = ROOT / "models"
FONTS = ROOT / "fonts"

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


def ydl_auth() -> dict:
    """Extra yt-dlp options with the user's YouTube cookies, when configured."""
    if COOKIES_FILE.exists() and COOKIES_FILE.stat().st_size > 0:
        return {"cookiefile": str(COOKIES_FILE)}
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

    raw = subprocess.run(
        [ffmpeg_bin(), "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(sr),
         "-f", "f32le", "-"], check=True, capture_output=True,
    ).stdout
    return np.frombuffer(raw, np.float32).copy()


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
