"""Build a labeled contact sheet of frames at given timestamps so Claude can
*see* the video (who is on screen, slides/screen content, camera angles).

Usage:
    python pipeline/frames.py <workdir> 120 135.5 610 ... [--out sheet.jpg]
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import ffmpeg_bin, fmt_ts  # noqa: E402

TILE_W = 480


def grab(src: Path, t: float) -> np.ndarray | None:
    cmd = [ffmpeg_bin(), "-v", "error", "-ss", f"{t:.3f}", "-i", str(src), "-frames:v", "1",
           "-vf", f"scale={TILE_W}:-2", "-f", "image2pipe", "-vcodec", "png", "-"]
    data = subprocess.run(cmd, capture_output=True, check=False).stdout
    if not data:
        return None
    return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("workdir")
    ap.add_argument("times", nargs="+", type=float)
    ap.add_argument("--out", default=None)
    ap.add_argument("--cols", type=int, default=4)
    a = ap.parse_args()

    wd = Path(a.workdir)  # a workdir (uses source.mp4) or any video file
    src = wd if wd.is_file() else wd / "source.mp4"
    if not src.is_file():
        sys.exit(f"Arquivo não encontrado: {src} (apagado, movido ou nome errado?)")
    if wd.is_file():
        wd = wd.parent
    tiles = []
    for t in a.times:
        img = grab(src, t)
        if img is None:
            continue
        cv2.rectangle(img, (0, 0), (150, 34), (0, 0, 0), -1)
        cv2.putText(img, fmt_ts(t), (6, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2)
        tiles.append(img)
    if not tiles:
        sys.exit("Nenhum frame extraído.")
    h = max(t.shape[0] for t in tiles)
    tiles = [cv2.copyMakeBorder(t, 0, h - t.shape[0], 0, 0, cv2.BORDER_CONSTANT) for t in tiles]
    while len(tiles) % a.cols:
        tiles.append(np.zeros_like(tiles[0]))
    rows = [np.hstack(tiles[i:i + a.cols]) for i in range(0, len(tiles), a.cols)]
    sheet = np.vstack(rows)
    out = Path(a.out) if a.out else wd / "frames" / "sheet.jpg"
    out.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out), sheet, [cv2.IMWRITE_JPEG_QUALITY, 85])
    print(out)


if __name__ == "__main__":
    main()
