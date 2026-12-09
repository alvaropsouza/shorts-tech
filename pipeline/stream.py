"""Long live streams (gameplay lives of 4-11 h, e.g. Tibia): the video is never downloaded whole.

A 7 h live at 1080p60 is ~20 GB; the clips use a few minutes of it. So, for a live:
  * prepare.py --stream  downloads only the ORIGINAL audio (~60 MB/h) + the chat replay,
    transcribes, finds chat/laughter/voice peaks (candidates.md) and looks at a few frames
    pulled straight from the HLS stream to learn the screen layout (game window + webcam);
  * render.py fetches, per clip, only its stretch of video in HD (work/<id>/parts/), muxed with
    the local audio (exact sync with words.json), and composes the 9:16 "stream" layout:
    webcam on top, game window (zoomed around the character, who is always at its center in
    Tibia) below.

    python pipeline/stream.py layout work/<id> [--at 1800,7200]   # re-detect + preview
    python pipeline/stream.py part work/<id> <start_s> <end_s>     # fetch one stretch in HD
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (FACE_MODEL, OUT_H, OUT_W, ffmpeg_bin, fmt_ts, load_json, save_json,  # noqa: E402
                    video_encoder_args, ydl_auth)

STREAM_FILE = "stream.json"
CAM_H = 672                 # output px of the webcam band (top); the game gets the rest (1248)
CAPTION_Y = 760             # captions just below the seam: over the game's top, far from the hero
MUSIC_LUFS = -30.0          # trilha mais baixa que no podcast: o som do jogo já disputa com a voz
STREAM_MAX_GAP = 1.0        # silence kept (s): gameplay keeps going while he is quiet
URL_TTL = 3 * 3600          # googlevideo URLs live ~6 h
GAME_ASPECT = 15 / 11       # Tibia game window: 15 x 11 tiles, character on the center tile
PART_PAD = 3.0              # s fetched beyond the clip on each side (snap/refine room)


# ---------------------------------------------------------------- workdir helpers
def is_stream(wd: Path) -> bool:
    return (Path(wd) / STREAM_FILE).is_file()


def load_cfg(wd: Path) -> dict:
    p = Path(wd) / STREAM_FILE
    return load_json(p) if p.is_file() else {}


def audio_file(wd: Path) -> Path | None:
    return next((p for p in sorted(Path(wd).glob("audio.*"))
                 if p.suffix not in (".part", ".ytdl") and p.stat().st_size > 0), None)


def media(wd: Path) -> Path:
    """What to read audio from: the full video if there is one, else the stream's audio."""
    src = Path(wd) / "source.mp4"
    if src.is_file():
        return src
    a = audio_file(wd)
    if a is None:
        raise FileNotFoundError(f"nem source.mp4 nem audio.* em {wd}")
    return a


def has_media(wd: Path) -> bool:
    try:
        media(wd)
        return True
    except FileNotFoundError:
        return False


# ---------------------------------------------------------------- HLS access
def hls_url(url: str, max_height: int = 1080) -> str:
    import yt_dlp

    fmt = (f"bv*[height<={max_height}][protocol^=m3u8][vcodec^=avc1]/"
           f"bv*[height<={max_height}][protocol^=m3u8]")
    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "format": fmt, "noplaylist": True,
                           **ydl_auth()}) as ydl:
        info = ydl.extract_info(url, download=False)
    u = info.get("url") or (info.get("requested_formats") or [{}])[0].get("url")
    if not u:
        raise RuntimeError("não achei o vídeo HLS desta live")
    return u


def cached_hls(wd: Path) -> str:
    cfg = load_cfg(wd)
    if cfg.get("hls") and time.time() - cfg.get("hls_at", 0) < URL_TTL:
        return cfg["hls"]
    cfg["hls"] = hls_url(cfg["url"], cfg.get("max_height", 1080))
    cfg["hls_at"] = time.time()
    save_json(Path(wd) / STREAM_FILE, cfg)
    return cfg["hls"]


def grab_frame(hls: str, t: float) -> np.ndarray | None:
    import cv2

    r = subprocess.run([ffmpeg_bin(), "-nostdin", "-v", "error", "-ss", f"{t:.2f}", "-i", hls,
                        "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"],
                       capture_output=True, timeout=180)
    if r.returncode or not r.stdout:
        return None
    return cv2.imdecode(np.frombuffer(r.stdout, np.uint8), cv2.IMREAD_COLOR)


def grab_frames(hls: str, times: list[float]) -> list[tuple[float, np.ndarray]]:
    with ThreadPoolExecutor(4) as ex:
        got = list(ex.map(lambda t: (t, grab_frame(hls, t)), times))
    return [(t, f) for t, f in got if f is not None]


# ---------------------------------------------------------------- layout detection
def _longest_runs(mask: np.ndarray) -> np.ndarray:
    """Longest run of True down each column."""
    best = np.zeros(mask.shape[1], np.int32)
    cur = best.copy()
    for row in mask:
        cur = np.where(row, cur + 1, 0)
        np.maximum(best, cur, out=best)
    return best


def _cluster(votes: Counter, tol: int = 4) -> list[tuple[int, int]]:
    out: list[list[int]] = []
    for pos in sorted(votes):
        if out and pos - out[-1][2] <= tol:
            out[-1][1] += votes[pos]
            out[-1][2] = pos
            if votes[pos] > out[-1][3]:
                out[-1][0], out[-1][3] = pos, votes[pos]
        else:
            out.append([pos, votes[pos], pos, votes[pos]])
    return [(c[0], c[1]) for c in out]


def _edges(gray: np.ndarray):
    dx = np.abs(np.diff(gray, axis=1)) > 18
    dy = np.abs(np.diff(gray, axis=0)) > 18
    return dx, dy


def detect_game(frames: list[np.ndarray]) -> list[int] | None:
    """Game window = the 15:11 rectangle whose borders are long straight edges in most frames."""
    import cv2

    H, W = frames[0].shape[:2]
    vc, vr = Counter(), Counter()
    ex = np.zeros((H, W - 1), np.float32)  # share of frames with a vertical edge at each pixel
    ey = np.zeros((H - 1, W), np.float32)
    for f in frames:
        dx, dy = _edges(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY).astype(np.float32))
        ex += dx
        ey += dy
        for x in np.flatnonzero(_longest_runs(dx) > 0.25 * H):
            vc[int(x)] += 1
        for y in np.flatnonzero(_longest_runs(dy.T) > 0.2 * W):
            vr[int(y)] += 1
    ex /= len(frames)
    ey /= len(frames)
    # the game window changes all the time; the client's frames/panels around it barely do
    small = np.stack([cv2.cvtColor(cv2.resize(f, (W // 4, H // 4), interpolation=cv2.INTER_AREA),
                                   cv2.COLOR_BGR2GRAY) for f in frames]).astype(np.float32)
    moving = (small.std(axis=0) > 10).astype(np.float32) if len(frames) > 2 else np.ones_like(small[0])
    integ = np.pad(moving.cumsum(0).cumsum(1), ((1, 0), (1, 0)))

    def dyn(x0: int, y0: int, x1: int, y1: int) -> float:
        a, b, c, d = x0 // 4, y0 // 4, max(x0 // 4 + 1, x1 // 4), max(y0 // 4 + 1, y1 // 4)
        return float(integ[d, c] - integ[b, c] - integ[d, a] + integ[b, a]) / ((c - a) * (d - b))
    # a border line may sit 1 px either side of the strongest diff: take the best of 3
    ex = np.maximum(ex, np.maximum(np.roll(ex, 1, 1), np.roll(ex, -1, 1)))
    ey = np.maximum(ey, np.maximum(np.roll(ey, 1, 0), np.roll(ey, -1, 0)))
    cols = [c for c, v in _cluster(vc) if v >= max(1, len(frames) // 4)]
    rows = [r for r, v in _cluster(vr) if v >= max(1, len(frames) // 4)]

    def cover(side: np.ndarray) -> float:
        return float(side.mean()) if side.size else 0.0

    best, best_sc = None, 0.0
    for a in cols:
        for b in cols:
            if not (0.3 * W <= b - a <= 0.9 * W):
                continue
            left, right = ex[:, a], ex[:, b]
            for t in rows:
                for u in rows:
                    h = u - t
                    if h < 0.3 * H:
                        continue
                    ar = (b - a) / h
                    if abs(ar - GAME_ASPECT) > 0.03:  # tiles are square: the window is 15:11
                        continue
                    sides = [cover(left[t:u]), cover(right[t:u]), cover(ey[t, a:b]), cover(ey[u, a:b])]
                    if min(sides) < 0.45:  # every side must be a real, continuous border
                        continue
                    sc = sum(sides) + 2 * dyn(a, t, b, u) - 10 * abs(ar - GAME_ASPECT)
                    if sc > best_sc:
                        best, best_sc = [a + 1, t + 1, b - a - 1, h - 1], sc
    return best


_DET = None


def _faces(frame: np.ndarray) -> list[tuple[float, float, float, float, float]]:
    import cv2

    global _DET
    H, W = frame.shape[:2]
    if _DET is None or _DET[1] != (W, H):
        _DET = (cv2.FaceDetectorYN.create(str(FACE_MODEL), "", (W, H), 0.7, 0.3, 50), (W, H))
    _, f = _DET[0].detect(frame)
    return [] if f is None else [(float(a[0]), float(a[1]), float(a[2]), float(a[3]), float(a[-1])) for a in f]


def detect_cam(frames: list[np.ndarray], game: list[int] | None) -> dict | None:
    """Webcam overlay: the face outside the game window + the overlay's borders around it
    (long straight edges nearest to the face; e.g. the donation bar on top), as a crop box with
    the aspect of the output's webcam band."""
    import cv2

    H, W = frames[0].shape[:2]
    hits = []
    for f in frames:
        best = None
        for x, y, w, h, s in _faces(f):
            cx, cy = x + w / 2, y + h / 2
            if game and game[0] < cx < game[0] + game[2] and game[1] < cy < game[1] + game[3]:
                continue  # a "face" inside the game is a sprite
            if w < 0.03 * W:
                continue
            if best is None or w > best[2]:
                best = (x, y, w, h)
        if best:
            hits.append((best, f))
    if len(hits) < max(1, 0.4 * len(frames)):
        return None
    fx, fy, fw, fh = (float(np.median([h[0][k] for h in hits])) for k in range(4))
    cx, cy = fx + fw / 2, fy + fh / 2

    # overlay borders: long edges near the face, voted over the frames with a face
    vt, vb, vl, vr = Counter(), Counter(), Counter(), Counter()
    x0, x1 = int(max(0, fx - fw)), int(min(W, fx + 2 * fw))
    need = max(1, len(hits) // 2)

    def pick(v: Counter, nearest_high: bool, default: float) -> float:
        good = [p for p, n in _cluster(v) if n >= need]
        return float(max(good) if nearest_high else min(good)) if good else default

    edges = [_edges(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY).astype(np.float32)) for _, f in hits]
    for _, dy in edges:  # top/bottom first: rows with a long edge across the face's columns
        hr = _longest_runs(dy[:, x0:x1].T)
        for y in np.flatnonzero(hr > 0.6 * (x1 - x0)):
            (vt if y < fy - 0.15 * fh else vb if y > fy + 1.15 * fh else Counter())[int(y)] += 1
    top = pick(vt, True, max(0.0, fy - 1.3 * fh)) + 2
    bottom = pick(vb, False, H) - 1
    y0, y1 = int(max(0, top)), int(min(H, bottom))
    for dx, _ in edges:  # then the sides, measured only between them (chat text breaks the line)
        vrun = _longest_runs(dx[y0:y1])
        for x in np.flatnonzero(vrun > 0.4 * (y1 - y0)):
            (vl if x < fx - 0.3 * fw else vr if x > fx + 1.3 * fw else Counter())[int(x)] += 1
    left = pick(vl, True, -1) + 2
    right = pick(vr, False, W) - 1
    if game:  # never reach into the game window
        if cx < game[0]:
            right = min(right, game[0] - 4)
        elif cx > game[0] + game[2]:
            left = max(left, game[0] + game[2] + 4)
        elif cy > game[1] + game[3]:  # under the window
            top = max(top, game[1] + game[3] + 4)
        elif cy < game[1]:
            bottom = min(bottom, game[1] - 4)
    left, top = max(0.0, left), max(0.0, top)
    right, bottom = min(float(W), right), min(float(H), bottom)

    # largest box with the band's aspect inside the overlay, centered on the face, at most
    # ~4.5 face widths wide (a full-screen "just chatting" cam would leave the face tiny)
    ar = OUT_W / CAM_H
    bw = min(right - left, (bottom - top) * ar, 4.5 * fw)
    bh = bw / ar
    bx = min(max(cx - bw / 2, left), right - bw)
    by = min(max(cy - bh * 0.48, top), bottom - bh)
    return {"face": [round(cx), round(cy), round(fw)], "box": [round(bx), round(by), round(bw), round(bh)],
            "area": [round(left), round(top), round(right - left), round(bottom - top)],
            "seen": round(len(hits) / len(frames), 2)}


def detect_layout(frames: list[np.ndarray], game: list[int] | None = None) -> dict:
    H, W = frames[0].shape[:2]
    game = game or detect_game(frames)
    return {"W": W, "H": H, "game": game, "cam": detect_cam(frames, game) if frames else None}


def game_crop(game: list[int], band_h: int) -> list[int]:
    """Full-height slice of the game window with the band's aspect, centered on the window
    (= on the character): ~9-10 of the 15 tiles across, the whole 11 tall."""
    gx, gy, gw, gh = game
    inset = round(gh * 0.012)  # stay clear of the window border
    gy, gh = gy + inset, gh - 2 * inset
    cw = min(gw - 2 * inset, gh * OUT_W / band_h)
    ch = cw * band_h / OUT_W
    return [round(gx + (gw - cw) / 2), round(gy + (gh - ch) / 2), round(cw), round(ch)]


class StreamComposer:
    """Webcam band on top + game below; game only (fit) when no webcam was found."""

    static_max = 0.0
    drift_spans: list = []

    def __init__(self, layout: dict):
        self.cam = (layout.get("cam") or {}).get("box")
        self.game = layout.get("game")
        band = OUT_H - (CAM_H if self.cam else 0)
        self.gcrop = game_crop(self.game, band) if self.game else None
        self.band = band

    def compose(self, frame: np.ndarray, t: float = 0.0) -> np.ndarray:
        import cv2

        if self.gcrop is None:  # nothing detected: whole frame over a blurred copy
            return _fit(frame)
        x, y, w, h = self.gcrop
        g = cv2.resize(frame[y:y + h, x:x + w], (OUT_W, self.band), interpolation=cv2.INTER_CUBIC)
        if not self.cam:
            return g
        x, y, w, h = self.cam
        c = cv2.resize(frame[y:y + h, x:x + w], (OUT_W, CAM_H), interpolation=cv2.INTER_CUBIC)
        out = np.vstack([c, g])
        out[CAM_H - 2:CAM_H + 2] = (18, 18, 18)  # thin seam
        return out


def _fit(frame: np.ndarray) -> np.ndarray:
    import cv2

    h, w = frame.shape[:2]
    s = max(OUT_W / w, OUT_H / h)
    bg = cv2.resize(cv2.GaussianBlur(cv2.resize(frame, (w // 8, h // 8)), (0, 0), 6),
                    (int(w * s), int(h * s)))
    oy, ox = (bg.shape[0] - OUT_H) // 2, (bg.shape[1] - OUT_W) // 2
    bg = (bg[oy:oy + OUT_H, ox:ox + OUT_W] * 0.45).astype(np.uint8)
    fg = cv2.resize(frame, (OUT_W, int(h * OUT_W / w)), interpolation=cv2.INTER_CUBIC)
    top = (OUT_H - fg.shape[0]) // 2
    bg[top:top + fg.shape[0]] = fg
    return bg


def preview(frames: list[np.ndarray], layout: dict, out: Path) -> None:
    import cv2

    comp = StreamComposer(layout)
    tiles = [cv2.resize(comp.compose(f), (360, 640)) for f in frames[:4]]
    cv2.imwrite(str(out), np.hstack(tiles))


# ---------------------------------------------------------------- per-clip HD stretches
def _parts(wd: Path) -> list[tuple[float, float, Path]]:
    out = []
    for p in (Path(wd) / "parts").glob("*.mp4"):
        m = re.fullmatch(r"(\d+(?:\.\d+)?)_(\d+(?:\.\d+)?)", p.stem)
        if m:
            out.append((float(m[1]), float(m[2]), p))
    return out


def ensure_part(wd: Path, a: float, b: float) -> tuple[Path, float]:
    """HD video of [a, b] (+ padding) muxed with the local audio; returns (file, its start).
    Re-encoded on both ends so the cut is exact and in sync with words.json."""
    wd = Path(wd)
    if (wd / "source.mp4").is_file():
        return wd / "source.mp4", 0.0
    for s, e, p in _parts(wd):
        if s <= a and e >= b and p.stat().st_size > 0:
            return p, s
    cfg = load_cfg(wd)
    if audio_file(wd) is None:
        raise RuntimeError("o áudio da live (work/<id>/audio.*) não existe: rode o prepare.py antes")
    dur = cfg.get("duration") or 1e9
    s, e = max(0.0, a - PART_PAD), min(dur, b + PART_PAD)
    out = wd / "parts" / f"{s:.1f}_{e:.1f}.mp4"
    out.parent.mkdir(exist_ok=True)
    tmp = out.with_suffix(".tmp.mp4")
    print(f"[trecho] baixando {fmt_ts(s)}–{fmt_ts(e)} ({e - s:.0f}s) em HD...", flush=True)
    for attempt in range(2):
        hls = cached_hls(wd)
        cmd = [ffmpeg_bin(), "-nostdin", "-y", "-v", "error", "-ss", f"{s:.3f}", "-i", hls,
               "-ss", f"{s:.3f}", "-i", str(audio_file(wd)), "-t", f"{e - s:.3f}",
               "-map", "0:v:0", "-map", "1:a:0", "-vf", "fps=30", *video_encoder_args(),
               "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(tmp)]
        t0 = time.time()
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode == 0 and tmp.is_file() and tmp.stat().st_size > 0:
            tmp.replace(out)
            print(f"[trecho] pronto em {time.time() - t0:.0f}s ({out.stat().st_size / 1e6:.0f} MB)", flush=True)
            return out, s
        print(f"[trecho] falhou ({(r.stderr or '').strip()[-300:]}); renovando o link...", flush=True)
        cfg = load_cfg(wd)
        cfg.pop("hls", None)
        save_json(wd / STREAM_FILE, cfg)
    raise RuntimeError(f"não consegui baixar o trecho {fmt_ts(s)}–{fmt_ts(e)} da live")


def part_layout(wd: Path, part: Path, offset: float, segs: list[list[float]]) -> dict:
    """Layout for one clip, detected on the clip's own frames (layout.json of the video as fallback):
    game window and webcam (streamers resize/move the cam mid-live)."""
    base = load_json(wd / "layout.json") if (wd / "layout.json").is_file() else {}
    per = max(2, -(-8 // len(segs)))  # ~8 frames over the clip
    times = [float(t) - offset for s, e in segs for t in np.linspace(s, e, per + 1, endpoint=False)[1:]]
    frames = [f for _, f in grab_frames(str(part), times[:12])]
    if not frames:
        return base
    H, W = frames[0].shape[:2]
    game = detect_game(frames) or base.get("game")
    cam = detect_cam(frames, game) or base.get("cam")
    return {"W": W, "H": H, "game": game, "cam": cam}


# ---------------------------------------------------------------- chat replay
LAUGH = re.compile(r"(k{3,}|(ha){2,}|(he){3,}|rs{2,}|😂|🤣|:face-with-tears-of-joy:|:rolling)", re.I)
HYPE = re.compile(r"(^f+$|\brip\b|morr|\bgg\b|caralho|crl|nossa|meu deus|vish|clip|absurd|insano|"
                  r"pog|😱|😮|🔥|\?\?\?|!!!)", re.I)


def download_chat(url: str, wd: Path) -> Path | None:
    import yt_dlp

    out = Path(wd) / "chat.live_chat.json"
    if out.is_file() and out.stat().st_size > 0:
        return out
    print("[chat] baixando o chat da live (pode demorar em lives longas)...", flush=True)
    t0 = time.time()
    try:
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True,
                               "writesubtitles": True, "subtitleslangs": ["live_chat"],
                               "outtmpl": str(Path(wd) / "chat.%(ext)s"), **ydl_auth()}) as ydl:
            ydl.download([url])
    except Exception as e:  # noqa: BLE001 - chat is a bonus signal, never fatal
        print(f"[chat] [aviso] chat não baixou: {e!r}", flush=True)
        return None
    if out.is_file():
        print(f"[chat] pronto em {time.time() - t0:.0f}s ({out.stat().st_size / 1e6:.0f} MB)", flush=True)
        return out
    print("[chat] [aviso] esta live não tem replay do chat", flush=True)
    return None


def _runs_text(runs: list) -> str:
    parts = []
    for r in runs or []:
        if "text" in r:
            parts.append(r["text"])
        elif "emoji" in r:
            e = r["emoji"]
            sc = (e.get("shortcuts") or [None])[0]
            parts.append(e.get("emojiId") if len(e.get("emojiId", "")) <= 2 else (sc or ""))
    return "".join(parts).strip()


def parse_chat(path: Path) -> list[dict]:
    """[{t, a, m, paid}] sorted by video time."""
    msgs = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            r = d.get("replayChatItemAction") or {}
            try:
                t = int(r.get("videoOffsetTimeMsec", 0)) / 1000
            except ValueError:
                continue
            for act in r.get("actions") or []:
                item = (act.get("addChatItemAction") or {}).get("item") or {}
                for kind, paid in (("liveChatTextMessageRenderer", None), ("liveChatPaidMessageRenderer", 1)):
                    m = item.get(kind)
                    if not m:
                        continue
                    text = _runs_text((m.get("message") or {}).get("runs"))
                    if paid:
                        paid = (m.get("purchaseAmountText") or {}).get("simpleText") or "?"
                    msgs.append({"t": round(t, 1), "a": (m.get("authorName") or {}).get("simpleText", ""),
                                 "m": text, "paid": paid})
    msgs.sort(key=lambda x: x["t"])
    return msgs


def write_chat_txt(wd: Path, msgs: list[dict]) -> None:
    lines = [f"[{m['t']:.0f}] {'💲' + m['paid'] + ' ' if m['paid'] else ''}{m['a']}: {m['m']}" for m in msgs]
    (Path(wd) / "chat.txt").write_text(
        "# Chat da live (tempo em segundos do vídeo; o chat reage ~5-20 s DEPOIS do momento)\n"
        + "\n".join(lines), encoding="utf-8")


# ---------------------------------------------------------------- candidate moments
def _z(x: np.ndarray) -> np.ndarray:
    if not len(x):
        return x
    med = np.median(x)
    mad = np.median(np.abs(x - med)) * 1.4826 + 1e-6
    return np.clip((x - med) / mad, -3, 12)


def _smooth(x: np.ndarray, n: int) -> np.ndarray:
    return np.convolve(x, np.ones(n) / n, mode="same") if len(x) >= n else x


# what a streamer says when something happens (death, drop, rage, surprise, laughter)
SPEECH_HYPE = re.compile(r"^(caralho|porra|puta|merda|nossa|meu deus|morri|morreu|morre|socorro|"
                         r"corre|caraca|cacete|vish|eita|mano|velho|véi|absurdo|insano|kkk+|haha+|"
                         r"não+|nao+|para+|foge|dropou|dropo|caiu|olha|rapaz|pqp|vai+)[.,!?…]*$", re.I)


def candidates(words: list[dict], msgs: list[dict], energy: np.ndarray, hop: float, dur: float,
               k: int = 30, gap: float = 150.0) -> list[dict]:
    """Moments where the streamer's voice spikes, he blurts reaction words, and (when the live
    has a chat replay) chat volume/laughter/hype spike too. Chat lags the stream (latency +
    typing): its curve is shifted ~10 s back."""
    n = int(dur // 5) + 1
    chat, laugh, hype, paid = (np.zeros(n) for _ in range(4))
    said, rate = np.zeros(n), np.zeros(n)
    for w in words:
        i = int(w["s"] // 5)
        if i < n:
            rate[i] += 1
            said[i] += bool(SPEECH_HYPE.match(w["w"])) or w["w"].endswith("!")
    for m in msgs:
        i = int(max(0.0, m["t"] - 10) // 5)
        if i < n:
            chat[i] += 1
            laugh[i] += bool(LAUGH.search(m["m"]))
            hype[i] += bool(HYPE.search(m["m"]))
            paid[i] += bool(m["paid"])
    voice = np.zeros(n)
    if len(energy):
        per = int(round(5 / hop))
        e = energy[: len(energy) // per * per].reshape(-1, per).max(axis=1)
        voice[: min(n, len(e))] = e[:n]
    sc = np.zeros(n)
    if len(msgs) >= dur / 60:  # at least ~1 message a minute: a chat worth listening to
        sc += 1.0 * _z(_smooth(chat, 4)) + 1.3 * _z(_smooth(laugh, 4)) + 0.8 * _z(_smooth(hype, 4))
        sc += 2.0 * np.minimum(paid, 1)
    sc += 1.0 * _z(_smooth(voice, 3)) + 1.0 * _z(_smooth(said, 4)) + 0.4 * _z(_smooth(rate, 6))
    picked: list[int] = []
    for i in np.argsort(sc)[::-1]:
        if all(abs(int(i) - p) * 5 >= gap for p in picked):
            picked.append(int(i))
        if len(picked) >= k:
            break
    out = []
    for rank, i in enumerate(picked, 1):
        t = i * 5 + 2.5
        lo, hi = max(0.0, t - 90), min(dur, t + 30)
        win = [m for m in msgs if t - 10 <= m["t"] - 10 <= t + 25]
        out.append({"rank": rank, "t": round(t), "score": round(float(sc[i]), 1),
                    "chat_per_min": round(float(chat[max(0, i - 2):i + 3].sum()) * 60 / 25, 0),
                    "laughs": int(laugh[max(0, i - 2):i + 3].sum()),
                    "reactions": int(said[max(0, i - 2):i + 3].sum()), "lo": lo, "hi": hi,
                    "chat": win})
    return out


def write_candidates(wd: Path, words: list[dict], cands: list[dict]) -> None:
    md = ["# Momentos candidatos (picos de voz + palavras de reação + chat, quando houver)",
          "Cada bloco: transcrição de ~90 s antes até ~30 s depois do pico (o momento costuma vir ANTES",
          "da reação) + mensagens do chat no pico. Ordenados por força do sinal. É um mapa, não a",
          "escolha: confira cada um e procure também fora daqui (transcript.txt).", ""]
    for c in sorted(cands, key=lambda c: c["rank"]):
        chat = f" · chat ~{c['chat_per_min']:.0f}/min · risadas no chat {c['laughs']}" if c["chat"] else ""
        md.append(f"## #{c['rank']} — pico em {fmt_ts(c['t'])} ({c['t']} s) · sinal {c['score']} · "
                  f"reações na fala {c['reactions']}{chat}")
        cur, start = [], None
        for w in words:
            if c["lo"] <= w["s"] <= c["hi"]:
                if start is None:
                    start = w["s"]
                cur.append(w["w"])
                if re.search(r"[.?!…]$", w["w"]) or len(cur) >= 26:
                    md.append(f"[{start:.1f}] {' '.join(cur)}")
                    cur, start = [], None
        if cur:
            md.append(f"[{start:.1f}] {' '.join(cur)}")
        chat = c["chat"]
        if chat:
            common = Counter(re.sub(r"\s+", " ", m["m"].lower())[:40] for m in chat if m["m"]).most_common(6)
            paid = [m for m in chat if m["paid"]]
            md.append("Chat: " + " | ".join(f"{txt} ×{n}" if n > 1 else txt for txt, n in common))
            for m in paid[:3]:
                md.append(f"💲 {m['paid']} {m['a']}: {m['m']}")
        md.append("")
    (Path(wd) / "candidates.md").write_text("\n".join(md), encoding="utf-8")


# ---------------------------------------------------------------- CLI
def cmd_layout(wd: Path, at: list[float] | None) -> dict:
    cfg = load_cfg(wd)
    dur = cfg.get("duration") or 3600
    times = at or [float(x) for x in np.linspace(dur * 0.08, dur * 0.92, 10)]
    print(f"[layout] pegando {len(times)} quadros da live...", flush=True)
    got = grab_frames(cached_hls(wd), times)
    if not got:
        print("[layout] [aviso] nenhum quadro baixou; layout fica para o render", flush=True)
        return {}
    frames = [f for _, f in got]
    lay = detect_layout(frames)
    save_json(wd / "layout.json", lay)
    preview(frames, lay, wd / "layout.jpg")
    print(f"[layout] jogo={lay['game']} cam={(lay['cam'] or {}).get('box')} → {wd / 'layout.jpg'}", flush=True)
    return lay


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("layout")
    p.add_argument("workdir")
    p.add_argument("--at", default=None, help="tempos (s) separados por vírgula")
    p = sub.add_parser("part")
    p.add_argument("workdir")
    p.add_argument("start", type=float)
    p.add_argument("end", type=float)
    a = ap.parse_args()
    wd = Path(a.workdir).resolve()
    if a.cmd == "layout":
        cmd_layout(wd, [float(x) for x in a.at.split(",")] if a.at else None)
    else:
        print(ensure_part(wd, a.start, a.end))


if __name__ == "__main__":
    main()
