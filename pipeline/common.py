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
