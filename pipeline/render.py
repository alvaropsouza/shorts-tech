"""Step 3: turn Claude's clip choices into finished 9:16 Shorts.

For each clip:
  * cuts dead air between words (jump cuts, keeps a little breathing room)
  * finds faces, detects who is talking (lip motion) and follows that person
    with a smooth, mostly-still virtual camera; hard-cuts on speaker change
  * falls back to "fit" (full frame over blurred background) when nobody is
    on screen (slides, screen share, b-roll)
  * subtle alternate punch-in zoom on jump cuts to hide them
  * animated word-by-word captions + optional hook title in the first seconds
  * loudness normalized to -14 LUFS (YouTube target)

Usage:
    python pipeline/render.py work/<id> [--clips work/<id>/clips.json] [--only 1,3]
"""
from __future__ import annotations

import argparse
import math
import re
import subprocess
import sys
import unicodedata
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (FACE_MODEL, FACE_MODEL_URL, FONTS, OUT_FPS, OUT_H, OUT_W, OUTPUT, ROOT,  # noqa: E402
                    ffmpeg_bin, fmt_ts, load_json, save_json, video_encoder_args, video_size)

SAMPLE_FPS = 6          # face analysis rate
ANALYSIS_W = 640        # face analysis width
FONT_URL = "https://github.com/google/fonts/raw/main/ofl/poppins/Poppins-ExtraBold.ttf"
FONT_NAME = "Poppins ExtraBold"


# ============================================================ keep intervals
# pure hesitations (PT-BR + EN) are treated like silence and cut out
HESITATION = re.compile(
    r"^(ã+h*n*|hã+|a+h{2,}|ahn|[eé]{2,}h*|eh+|h?[uũ]+m{2,}|hu+m+|hm+|mhm+|uh+|er+m*)[.,!?…]*$",
    re.IGNORECASE)

# PT-BR function words a caption chunk should never end on
FUNCTION_WORDS = {"de", "da", "do", "das", "dos", "o", "a", "os", "as", "e", "que", "em", "no",
                  "na", "nos", "nas", "pra", "pro", "um", "uma", "com", "por", "se", "me", "te",
                  "mais", "muito", "é", "não", "eu", "ele", "ela", "the", "of", "to", "and", "in"}


def build_keeps(words: list[dict], segments: list[list[float]], max_gap: float,
                pad_pre: float, pad_post: float) -> list[tuple[float, float]]:
    """Speech-only intervals inside Claude's segments; silences > max_gap removed."""
    words = [w for w in words if not HESITATION.match(w["w"])]
    keeps: list[tuple[float, float]] = []
    for seg_s, seg_e in segments:
        # A word belongs to the segment if it STARTS inside it; never chop the
        # last word mid-syllable just because seg_e was set at its start.
        ws = [w for w in words if seg_s - 0.05 <= w["s"] < seg_e]
        if not ws:
            keeps.append((seg_s, seg_e))
            continue
        cur_s = max(seg_s, ws[0]["s"] - pad_pre)
        prev_e = ws[0]["e"]
        for w in ws[1:]:
            if w["s"] - prev_e > max_gap:
                keeps.append((cur_s, prev_e + pad_post))
                cur_s = w["s"] - pad_pre
            prev_e = w["e"]
        # Let the last word finish (+pad), but don't bleed into the next word.
        nxt = next((w["s"] for w in words if w["s"] >= seg_e), None)
        end = max(seg_e, prev_e + pad_post)
        if nxt is not None:
            end = min(end, max(prev_e, nxt - 0.02))
        keeps.append((cur_s, end))
    # merge overlaps / drop crumbs
    keeps.sort()
    merged: list[list[float]] = []
    for s, e in keeps:
        if merged and s <= merged[-1][1] + 0.02:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return [(s, e) for s, e in merged if e - s >= 0.12]


@dataclass
class Timeline:
    keeps: list[tuple[float, float]]
    out_starts: list[float] = field(default_factory=list)

    def __post_init__(self):
        t = 0.0
        for s, e in self.keeps:
            self.out_starts.append(t)
            t += e - s
        self.duration = t

    def to_out(self, t_src: float) -> float | None:
        for (s, e), o in zip(self.keeps, self.out_starts):
            if s - 1e-3 <= t_src <= e + 1e-3:
                return o + (t_src - s)
        return None

    def interval_at(self, t_out: float) -> int:
        for i in range(len(self.keeps) - 1, -1, -1):
            if t_out >= self.out_starts[i] - 1e-6:
                return i
        return 0


def map_words(words: list[dict], tl: Timeline) -> list[dict]:
    out = []
    for w in words:
        if HESITATION.match(w["w"]):
            continue
        s, e = tl.to_out(w["s"]), tl.to_out(w["e"])
        if s is None and e is None:
            continue
        if s is None:
            s = max(0.0, e - (w["e"] - w["s"]))
        if e is None:
            e = s + (w["e"] - w["s"])
        out.append({"w": w["w"], "s": s, "e": max(e, s + 0.05)})
    return out


# ============================================================ face analysis
def ensure_assets() -> None:
    FACE_MODEL.parent.mkdir(parents=True, exist_ok=True)
    if not FACE_MODEL.exists():
        urllib.request.urlretrieve(FACE_MODEL_URL, FACE_MODEL)
    FONTS.mkdir(parents=True, exist_ok=True)
    font = FONTS / "Poppins-ExtraBold.ttf"
    if not font.exists():
        try:
            urllib.request.urlretrieve(FONT_URL, font)
        except Exception as e:  # noqa: BLE001
            print(f"[aviso] não baixei a fonte ({e}); libass usará fallback.")


def decode_frames(src: Path, start: float, dur: float, fps: float, w: int, h: int):
    cmd = [ffmpeg_bin(), "-v", "error", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(src),
           "-an", "-vf", f"fps={fps},scale={w}:{h}:flags=lanczos", "-f", "rawvideo",
           "-pix_fmt", "bgr24", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    size = w * h * 3
    try:
        while True:
            buf = p.stdout.read(size)
            if len(buf) < size:
                break
            yield np.frombuffer(buf, np.uint8).reshape(h, w, 3)
    finally:
        if p.poll() is None:
            p.kill()  # stopped early on purpose; avoid broken-pipe noise
        p.stdout.close()
        p.wait()


@dataclass
class Track:
    id: int
    cx: float
    cy: float
    w: float
    t: float
    patch: np.ndarray | None = None


def mouth_patch(gray: np.ndarray, f: np.ndarray) -> np.ndarray | None:
    x, y, w, h = f[:4]
    nose_y = f[9]
    mx1, mx2 = min(f[10], f[12]), max(f[10], f[12])
    my = (f[11] + f[13]) / 2
    x1, x2 = int(mx1 - 0.12 * w), int(mx2 + 0.12 * w)
    y1, y2 = int(nose_y + 0.05 * h), int(my + 0.22 * h)
    H, W = gray.shape
    x1, x2, y1, y2 = max(0, x1), min(W, x2), max(0, y1), min(H, y2)
    if x2 - x1 < 4 or y2 - y1 < 4:
        return None
    p = cv2.resize(gray[y1:y2, x1:x2], (24, 16), interpolation=cv2.INTER_AREA).astype(np.float32)
    return (p - p.mean()) / (p.std() + 8.0)


def analyze_faces(src: Path, tl: Timeline, W: int, H: int) -> list[dict]:
    """Return samples: {t, faces:[{id,cx,cy,w,h,motion}]} in source pixel coords."""
    aw = ANALYSIS_W
    ah = int(round(H * aw / W / 2) * 2)
    scale = W / aw
    det = cv2.FaceDetectorYN.create(str(FACE_MODEL), "", (aw, ah), 0.6, 0.3, 50)
    tracks: list[Track] = []
    next_id = 0
    samples = []
    for (s, e), o in zip(tl.keeps, tl.out_starts):
        for i, frame in enumerate(decode_frames(src, s, e - s, SAMPLE_FPS, aw, ah)):
            t = o + i / SAMPLE_FPS
            _, faces = det.detect(frame)
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            rec = []
            used: set[int] = set()
            for f in (faces if faces is not None else []):
                x, y, w, h = f[:4]
                if w < 0.035 * aw:  # tiny background faces
                    continue
                cx, cy = x + w / 2, y + h / 2
                best, best_d = None, 1e9
                for tr in tracks:
                    if tr.id in used or t - tr.t > 1.0:
                        continue
                    d = math.hypot(cx - tr.cx, cy - tr.cy)
                    if d < 0.7 * max(w, tr.w) and d < best_d:
                        best, best_d = tr, d
                if best is None:
                    best = Track(next_id, cx, cy, w, t)
                    next_id += 1
                    tracks.append(best)
                used.add(best.id)
                patch = mouth_patch(gray, f)
                motion = 0.0
                if patch is not None and best.patch is not None and t - best.t < 0.5:
                    motion = float(np.abs(patch - best.patch).mean())
                best.cx, best.cy, best.w, best.t, best.patch = cx, cy, w, t, patch
                rec.append({"id": best.id, "cx": cx * scale, "cy": cy * scale,
                            "w": w * scale, "h": h * scale, "motion": motion})
            samples.append({"t": t, "faces": rec})
    return samples


# ============================================================ camera planning
@dataclass
class Plan:
    grid_t: np.ndarray
    mode: np.ndarray      # 0 = follow face, 1 = fit (blurred background)
    run: np.ndarray       # shot id (hard cut when it changes)
    cx: np.ndarray
    cy: np.ndarray
    zoom_per_keep: list[float]


def _runs(labels: list) -> list[list]:
    out = []
    for i, v in enumerate(labels):
        if out and out[-1][0] == v:
            out[-1][2] = i + 1
        else:
            out.append([v, i, i + 1])
    return out


def plan_camera(samples: list[dict], tl: Timeline, W: int, H: int, layout: str,
                punch: float, min_shot: float = 2.0) -> Plan:
    n = len(samples)
    grid_t = np.array([s["t"] for s in samples]) if n else np.zeros(1)
    face_ratio = sum(1 for s in samples if s["faces"]) / max(1, n)
    if layout == "fit" or (layout == "auto" and face_ratio < 0.35) or n == 0:
        m = max(1, n)
        return Plan(grid_t, np.ones(m, int), np.zeros(m, int), np.full(m, W / 2),
                    np.full(m, H / 2), [1.0] * len(tl.keeps))

    # --- 1s windows: who is the active speaker?
    win = SAMPLE_FPS
    nwin = math.ceil(n / win)
    labels: list = []
    for k in range(nwin):
        chunk = samples[k * win:(k + 1) * win]
        score: dict[int, list] = {}
        for s in chunk:
            for f in s["faces"]:
                score.setdefault(f["id"], []).append(f)
        if not score:
            labels.append(None)
            continue
        best = max(score.items(), key=lambda kv: (
            np.mean([f["motion"] for f in kv[1]]) * math.sqrt(np.mean([f["w"] for f in kv[1]]) / W)
            * (len(kv[1]) / len(chunk))))
        labels.append(best[0])

    # majority smoothing
    sm = labels[:]
    for k in range(nwin):
        nb = [x for x in labels[max(0, k - 1):k + 2] if x is not None]
        if nb:
            sm[k] = max(set(nb), key=nb.count) if labels[k] is not None or len(nb) >= 2 else None
    labels = sm
    # long face-less stretches -> fit; short ones -> hold previous shot
    runs = _runs(labels)
    for r in runs:
        if r[0] is None and (r[2] - r[1]) < 2 and layout != "fit":
            r[0] = "hold"
    flat: list = []
    for v, a, b in runs:
        flat += [v] * (b - a)
    prev = None
    for k, v in enumerate(flat):
        if v == "hold":
            flat[k] = prev if prev is not None else None
        prev = flat[k] if flat[k] is not None else prev
    # absorb shots shorter than min_shot into neighbor
    min_w = max(1, int(round(min_shot)))
    for _ in range(3):
        runs = _runs(flat)
        if len(runs) <= 1:
            break
        for i, (v, a, b) in enumerate(runs):
            if b - a < min_w:
                nbr = runs[i - 1][0] if i > 0 else runs[i + 1][0]
                for k in range(a, b):
                    flat[k] = nbr
        if layout == "face":
            flat = [x if x is not None else next((y for y in flat if y is not None), None) for x in flat]

    # --- per-sample target
    mode = np.zeros(n, int)
    run_id = np.zeros(n, int)
    cx = np.full(n, W / 2.0)
    cy = np.full(n, H / 2.0)
    win_runs = _runs(flat)
    for ri, (tid, a, b) in enumerate(win_runs):
        sa, sb = a * win, min(n, b * win)
        run_id[sa:sb] = ri
        if tid is None:
            mode[sa:sb] = 1
            continue
        xs, ys, have = [], [], []
        for j in range(sa, sb):
            f = next((f for f in samples[j]["faces"] if f["id"] == tid), None)
            if f:
                xs.append(f["cx"])
                ys.append(f["cy"])
                have.append(j)
        if not have:
            mode[sa:sb] = 1
            continue
        idx = np.arange(sa, sb)
        px = np.interp(idx, have, xs)
        py = np.interp(idx, have, ys)
        px, py = _smooth_camera(px, W), _smooth_camera(py, H)
        cx[sa:sb], cy[sa:sb] = px, py

    # --- punch-in zoom alternating on jump cuts (only when cut is inside a shot)
    zooms = [1.0]
    last_change = 0.0
    for i in range(1, len(tl.keeps)):
        t = tl.out_starts[i]
        z = zooms[-1]
        j = min(n - 1, int(t * SAMPLE_FPS))
        jp = max(0, j - 1)
        same_shot = run_id[j] == run_id[jp] and mode[j] == 0
        if punch > 1.0 and same_shot and t - last_change >= 3.0:
            z = punch if z == 1.0 else 1.0
            last_change = t
        zooms.append(z)
    return Plan(grid_t, mode, run_id, cx, cy, zooms)


def _smooth_camera(p: np.ndarray, extent: float) -> np.ndarray:
    """Zero-phase EMA + dead-zone: camera holds still, moves only when needed."""
    if len(p) < 2:
        return p
    a = 1 - math.exp(-1 / (SAMPLE_FPS * 0.5))
    f = p.copy()
    for i in range(1, len(f)):
        f[i] = f[i - 1] + a * (f[i] - f[i - 1])
    for i in range(len(f) - 2, -1, -1):
        f[i] = f[i + 1] + a * (f[i] - f[i + 1])
    dz = 0.035 * extent
    cam = np.empty_like(f)
    c = float(np.median(f[: max(1, SAMPLE_FPS)]))
    for i, v in enumerate(f):
        if v - c > dz:
            c = v - dz
        elif c - v > dz:
            c = v + dz
        cam[i] = c
    b = 1 - math.exp(-1 / (SAMPLE_FPS * 0.25))
    for i in range(1, len(cam)):
        cam[i] = cam[i - 1] + b * (cam[i] - cam[i - 1])
    return cam


# ============================================================ frame composition
class Composer:
    def __init__(self, W: int, H: int, plan: Plan, tl: Timeline):
        self.W, self.H, self.plan, self.tl = W, H, plan, tl
        if W * 16 >= H * 9:
            self.ch0, self.cw0 = float(H), H * 9 / 16
        else:
            self.cw0, self.ch0 = float(W), W * 16 / 9

    def _state(self, t: float):
        p = self.plan
        g = t * SAMPLE_FPS
        i = min(len(p.mode) - 1, max(0, int(g)))
        j = min(len(p.mode) - 1, i + 1)
        frac = g - int(g)
        if p.run[i] == p.run[j]:
            cx = p.cx[i] + (p.cx[j] - p.cx[i]) * frac
            cy = p.cy[i] + (p.cy[j] - p.cy[i]) * frac
        else:
            cx, cy = p.cx[i], p.cy[i]
        return int(p.mode[i]), cx, cy

    def compose(self, frame: np.ndarray, t: float) -> np.ndarray:
        mode, cx, cy = self._state(t)
        if mode == 1:
            return self._fit(frame)
        z = self.plan.zoom_per_keep[self.tl.interval_at(t)]
        cw, ch = self.cw0 / z, self.ch0 / z
        x = min(max(cx - cw / 2, 0), self.W - cw)
        y = min(max(cy - ch * 0.40, 0), self.H - ch) if ch < self.H else (self.H - ch) / 2
        crop = frame[int(y):int(y + ch), int(x):int(x + cw)]
        return cv2.resize(crop, (OUT_W, OUT_H), interpolation=cv2.INTER_LANCZOS4)

    def _fit(self, frame: np.ndarray) -> np.ndarray:
        h, w = frame.shape[:2]
        s = max(OUT_W / w, OUT_H / h)
        small = cv2.resize(frame, (max(1, int(w * s / 8)), max(1, int(h * s / 8))),
                           interpolation=cv2.INTER_AREA)
        small = cv2.GaussianBlur(small, (0, 0), 6)
        bg = cv2.resize(small, (int(w * s), int(h * s)), interpolation=cv2.INTER_LINEAR)
        oy, ox = (bg.shape[0] - OUT_H) // 2, (bg.shape[1] - OUT_W) // 2
        bg = (bg[oy:oy + OUT_H, ox:ox + OUT_W] * 0.45).astype(np.uint8)
        fs = OUT_W / w
        fg = cv2.resize(frame, (OUT_W, int(h * fs)), interpolation=cv2.INTER_LANCZOS4)
        fh = min(fg.shape[0], OUT_H)
        top = max(0, int(OUT_H * 0.44 - fh / 2))
        bg[top:top + fh] = fg[:fh]
        return bg


# ============================================================ captions (ASS)
def _ass_time(t: float) -> str:
    t = max(0.0, t)
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _clean(word: str) -> str:
    w = re.sub(r"[{}\\]", "", word)
    return re.sub(r"[,.;:…]+$", "", w).strip()


def _wrap(text: str, width: int) -> str:
    lines, cur = [], ""
    for word in text.split():
        if cur and len(cur) + 1 + len(word) > width:
            lines.append(cur)
            cur = word
        else:
            cur = f"{cur} {word}".strip()
    if cur:
        lines.append(cur)
    return r"\N".join(lines)


def write_ass(path: Path, words: list[dict], duration: float, hook: str | None,
              upper: bool, caption_y: int) -> None:
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {OUT_W}
PlayResY: {OUT_H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{FONT_NAME},108,&H00FFFFFF,&H00FFFFFF,&H00000000,&H90000000,-1,0,0,0,100,100,0,0,1,7,4,5,60,60,0,1
Style: Hook,{FONT_NAME},{HOOK_SIZE},&H00111111,&H00111111,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,0,0,8,80,80,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    # chunk words: max 3 words / 16 chars, break on punctuation or pauses
    chunks: list[list[dict]] = []
    for w in words:
        txt = _clean(w["w"])
        if not txt:
            continue
        item = {**w, "t": txt.upper() if upper else txt}
        if chunks:
            c = chunks[-1]
            chars = sum(len(x["t"]) for x in c) + len(c)
            prev_punct = re.search(r"[,.;:?!…]$", c[-1]["w"]) is not None
            dangling = c[-1]["t"].lower() in FUNCTION_WORDS and len(c) < 4
            fits = len(c) < 3 and chars + len(item["t"]) <= 16
            if (fits or dangling) and not prev_punct and w["s"] - c[-1]["e"] < 0.25:
                c.append(item)
                continue
        chunks.append([item])

    for ci, c in enumerate(chunks):
        c_start = c[0]["s"]
        nxt = chunks[ci + 1][0]["s"] if ci + 1 < len(chunks) else duration
        c_end = min(nxt, c[-1]["e"] + 0.6)
        for wi, w in enumerate(c):
            s = c_start if wi == 0 else w["s"]
            e = c[wi + 1]["s"] if wi + 1 < len(c) else c_end
            if e <= s:
                continue
            parts = []
            for k, x in enumerate(c):
                parts.append(r"{\c&H00D4FF&}" + x["t"] + r"{\c&HFFFFFF&}" if k == wi else x["t"])
            pop = r"{\fscx88\fscy88\t(0,90,\fscx100\fscy100)}" if wi == 0 else ""
            ev.append(f"Dialogue: 0,{_ass_time(s)},{_ass_time(e)},Cap,,0,0,0,,"
                      f"{{\\an5\\pos({OUT_W // 2},{caption_y})}}{pop}{' '.join(parts)}")

    if hook:
        ev.extend(_hook_card(re.sub(r"[{}\\]", "", hook).strip(), min(duration, 3.8)))
    path.write_text(header + "\n".join(ev) + "\n", encoding="utf-8-sig")


HOOK_SIZE = 104         # px, ASS Fontsize (= line height in libass) of the hook
HOOK_TOP = 250          # px, top edge of the card
HOOK_PAD_X, HOOK_PAD_Y, HOOK_RADIUS = 46, 30, 30


def _rounded_rect(w: float, h: float, r: float) -> str:
    """ASS vector drawing (\\p1) of a rounded rectangle with top-left at 0,0."""
    k = r * 0.4477  # bezier handle offset for a quarter circle
    return (f"m {r} 0 l {w - r} 0 b {w - k} 0 {w} {k} {w} {r} "
            f"l {w} {h - r} b {w} {h - k} {w - k} {h} {w - r} {h} "
            f"l {r} {h} b {k} {h} 0 {h - k} 0 {h - r} "
            f"l 0 {r} b 0 {k} {k} 0 {r} 0")


def _hook_card(text: str, end: float) -> list[str]:
    """Shorts-style title: one white rounded card sized to the text, black bold
    text, pop-in + fade-out. Text is measured with the real font (Pillow)."""
    from PIL import ImageFont

    path = str(FONTS / "Poppins-ExtraBold.ttf")
    # libass scales a font so ascent+descent == Fontsize; match that in Pillow.
    asc, desc = ImageFont.truetype(path, 1000).getmetrics()
    em = HOOK_SIZE * 1000 / (asc + desc)
    font = ImageFont.truetype(path, round(em))
    lines = _wrap(text, 18).split(r"\N")
    line_h = HOOK_SIZE
    text_w = max(font.getlength(ln) for ln in lines)
    card_w = round(text_w + 2 * HOOK_PAD_X)
    card_h = round(line_h * len(lines) + 2 * HOOK_PAD_Y)
    cx, cy = OUT_W // 2, HOOK_TOP + card_h // 2
    # libass scales around the alignment point: both centered (\an5) at the
    # same spot so card and text pop together without drifting apart.
    anim = ("\\fad(80,280)"
            "\\fscx70\\fscy70\\t(0,140,\\fscx106\\fscy106)\\t(140,240,\\fscx100\\fscy100)")
    t0, t1 = _ass_time(0), _ass_time(end)
    card = (f"Dialogue: 1,{t0},{t1},Hook,,0,0,0,,{{\\an5\\pos({cx},{cy}){anim}"
            f"\\bord0\\shad0\\1c&HFFFFFF&\\1a&H00&\\p1}}{_rounded_rect(card_w, card_h, HOOK_RADIUS)}")
    txt = (f"Dialogue: 2,{t0},{t1},Hook,,0,0,0,,{{\\an5\\pos({cx},{cy}){anim}"
           f"\\bord0\\shad0\\1c&H111111&\\q2}}" + r"\N".join(lines))
    return [card, txt]


# ============================================================ audio & encode
def render_audio(src: Path, keeps: list[tuple[float, float]], out_wav: Path) -> None:
    lines, labels = [], []
    for i, (s, e) in enumerate(keeps):
        d = e - s
        f = min(0.012, d / 4)
        lines.append(f"[0:a]atrim=start={s:.4f}:end={e:.4f},asetpts=PTS-STARTPTS,"
                     f"afade=t=in:d={f:.4f},afade=t=out:st={d - f:.4f}:d={f:.4f}[a{i}]")
        labels.append(f"[a{i}]")
    lines.append("".join(labels) + f"concat=n={len(keeps)}:v=0:a=1,"
                 "loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[out]")
    script = out_wav.with_suffix(".filter.txt")
    script.write_text(";\n".join(lines), encoding="utf-8")
    subprocess.run([ffmpeg_bin(), "-y", "-v", "error", "-i", str(src),
                    "-/filter_complex", str(script), "-map", "[out]",
                    "-ac", "2", "-c:a", "pcm_s16le", str(out_wav)], check=True)


MUSIC_DIR = ROOT / "assets" / "music"


def resolve_music(name: str | None) -> Path | None:
    """clip["music"] → file in assets/music (exact name, or first file starting with it,
    case/space-insensitive; a subfolder name picks its first track)."""
    if not name:
        return None
    p = Path(name)
    if p.is_file():
        return p
    key = name.lower().replace(" ", "_")
    cands = sorted(MUSIC_DIR.rglob("*.*"))
    for c in cands:
        stem = c.stem.lower().replace(" ", "_")
        if c.suffix.lower() in (".mp3", ".wav", ".m4a", ".ogg", ".flac") and (
                stem == key or stem.startswith(key) or c.parent.name.lower() == key):
            return c
    print(f"  AVISO: música '{name}' não encontrada em {MUSIC_DIR}; seguindo sem música.")
    return None


def mix_music(voice_wav: Path, music: Path, out_wav: Path, duration: float,
              music_lufs: float) -> None:
    """Background bed under the voice: looped, loudness-normalised very low, ducked
    further while someone speaks (sidechain), with fade in/out. Voice untouched."""
    fo = min(2.5, duration / 4)
    graph = (
        f"[1:a]atrim=0:{duration:.3f},asetpts=PTS-STARTPTS,aresample=48000,"
        f"aformat=channel_layouts=stereo,loudnorm=I={music_lufs}:TP=-6:LRA=7,"
        f"afade=t=in:d=1.5,afade=t=out:st={duration - fo:.3f}:d={fo:.3f}[m];"
        "[0:a]asplit=2[v][sc];"
        # gentle duck while the voice is present, recover in pauses. Calibrated: bed at
        # -20 LUFS ends ~-26.5 LUFS under speech (~12 dB below the -14 LUFS voice).
        # -24/ratio 3 gave ~-32 (18 dB below): inaudible on phone speakers.
        # threshold 0.02/ratio 6 crushed it to ~-45 LUFS — don't go back.
        "[m][sc]sidechaincompress=threshold=0.05:ratio=2:attack=15:release=450:makeup=1[md];"
        "[v][md]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[out]")
    subprocess.run([ffmpeg_bin(), "-y", "-v", "error", "-i", str(voice_wav),
                    "-stream_loop", "-1", "-i", str(music), "-filter_complex", graph,
                    "-map", "[out]", "-ac", "2", "-c:a", "pcm_s16le", str(out_wav)], check=True)


def render_clip(src: Path, words: list[dict], clip: dict, out_dir: Path, tmp: Path,
                args) -> dict:
    W, H, _ = video_size(src)
    segs = clip.get("segments") or [[clip["start"], clip["end"]]]
    keeps = build_keeps(words, segs, args.max_gap, args.pad_pre, args.pad_post)
    tl = Timeline(keeps)
    print(f"  {len(keeps)} trechos, {tl.duration:.1f}s (original {sum(e - s for s, e in segs):.1f}s)")

    layout = clip.get("layout", "auto")
    print("  analisando rostos/falante...")
    samples = analyze_faces(src, tl, W, H) if layout != "fit" else []
    plan = plan_camera(samples, tl, W, H, layout, args.punch if clip.get("punch", True) else 1.0)
    comp = Composer(W, H, plan, tl)

    tmp.mkdir(parents=True, exist_ok=True)
    wav = tmp / "audio.wav"
    render_audio(src, keeps, wav)
    music = None if args.no_music else resolve_music(clip.get("music"))
    if music:
        print(f"  trilha: {music.name}")
        mixed = tmp / "audio_music.wav"
        mix_music(wav, music, mixed, tl.duration, clip.get("music_lufs", args.music_lufs))
        wav = mixed

    ass = tmp / "captions.ass"
    if not args.no_captions:
        write_ass(ass, map_words(words, tl), tl.duration, clip.get("hook_text"),
                  args.upper, args.caption_y)

    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{clip['id']:02d}_{slug(clip.get('title', 'clip'))}.mp4"
    vf = []
    if not args.no_captions:
        rel = ass.relative_to(ROOT).as_posix()
        vf = ["-vf", f"ass={rel}:fontsdir={FONTS.relative_to(ROOT).as_posix()}"]
    enc = [ffmpeg_bin(), "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
           "-s", f"{OUT_W}x{OUT_H}", "-r", str(OUT_FPS), "-i", "-", "-i", str(wav),
           *vf, *video_encoder_args(), "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
           "-map", "0:v", "-map", "1:a", "-movflags", "+faststart", str(out)]
    p = subprocess.Popen(enc, stdin=subprocess.PIPE, cwd=ROOT)

    print("  renderizando vídeo...")
    for i, ((s, e), o) in enumerate(zip(tl.keeps, tl.out_starts)):
        f0, f1 = round(o * OUT_FPS), round((o + e - s) * OUT_FPS)
        need = f1 - f0
        last = None
        k = 0
        for frame in decode_frames(src, s, e - s + 0.2, OUT_FPS, W, H):
            if k >= need:
                break
            last = comp.compose(frame, (f0 + k) / OUT_FPS)
            p.stdin.write(last.tobytes())
            k += 1
        while k < need and last is not None:
            p.stdin.write(last.tobytes())
            k += 1
        print(f"\r  {i + 1}/{len(tl.keeps)}", end="", flush=True)
    print()
    p.stdin.close()
    if p.wait() != 0:
        raise RuntimeError("ffmpeg falhou ao codificar")

    fit_share = float(plan.mode.mean()) if len(plan.mode) else 1.0
    cuts = int(np.count_nonzero(np.diff(plan.run))) if len(plan.run) > 1 else 0
    return {"file": str(out), "duration": round(tl.duration, 2),
            "removed_silence_s": round(sum(e - s for s, e in segs) - tl.duration, 2),
            "jump_cuts": len(keeps) - 1, "speaker_switches": cuts,
            "fit_layout_share": round(fit_share, 2)}


def slug(text: str) -> str:
    t = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    t = re.sub(r"[^a-zA-Z0-9]+", "-", t).strip("-").lower()
    return t[:50] or "clip"


def write_summary(out_dir: Path, info: dict, clips: list[dict], results: dict) -> None:
    md = [f"# Shorts — {info.get('title')}", f"Fonte: {info.get('webpage_url')}", ""]
    for c in clips:
        r = results.get(c["id"])
        if not r:
            continue
        segs = c.get("segments") or [[c["start"], c["end"]]]
        md += [f"## {c['id']:02d}. {c.get('title')}",
               f"- Arquivo: `{Path(r['file']).name}`  |  {r['duration']}s  |  score {c.get('score', '-')}"
               f"  |  tipo: {c.get('kind', 'conteudo')}",
               f"- Trechos originais: " + ", ".join(f"{fmt_ts(s)}–{fmt_ts(e)}" for s, e in segs),
               f"- Por quê: {c.get('why', '')}",
               "", "**Descrição:**", "", c.get("description", ""), "",
               "**Hashtags:** " + " ".join(c.get("hashtags", [])), ""]
        products = c.get("products") or []
        if products:
            md += ["**Produtos para marcar (YouTube Shopping):**", ""]
            md += [f"- {p.get('name')} — buscar: `{p.get('search', '')}` — {p.get('why', '')}"
                   for p in products]
            md += [""]
    (out_dir / "clips.md").write_text("\n".join(md), encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("workdir")
    ap.add_argument("--clips", default=None)
    ap.add_argument("--only", default=None, help="ids separados por vírgula")
    ap.add_argument("--max-gap", type=float, default=0.35, help="silêncio máximo mantido (s)")
    ap.add_argument("--pad-pre", type=float, default=0.08)
    ap.add_argument("--pad-post", type=float, default=0.14)
    ap.add_argument("--punch", type=float, default=1.12, help="zoom nos jump cuts (1 = desliga)")
    ap.add_argument("--caption-y", type=int, default=1340)
    ap.add_argument("--upper", action="store_true", help="legendas em CAIXA ALTA")
    ap.add_argument("--no-captions", action="store_true")
    ap.add_argument("--no-music", action="store_true", help="ignora o campo 'music' dos cortes")
    ap.add_argument("--no-thumbs", action="store_true", help="não escolhe os quadros de capa")
    ap.add_argument("--music-lufs", type=float, default=-20,
                    help="volume base da trilha antes do ducking (LUFS; voz fica em -14). "
                         "-20 → ~12 dB abaixo da voz na fala. Mais negativo = mais baixo")
    a = ap.parse_args()

    ensure_assets()
    wd = Path(a.workdir).resolve()
    src = wd / "source.mp4"
    words = load_json(wd / "words.json")["words"]
    info = load_json(wd / "info.json")
    clips = load_json(Path(a.clips) if a.clips else wd / "clips.json")["clips"]
    only = {int(x) for x in a.only.split(",")} if a.only else None

    out_dir = OUTPUT / wd.name
    results_path = out_dir / "results.json"
    results = {int(k): v for k, v in load_json(results_path).items()} if results_path.exists() else {}
    for c in clips:
        if only and c["id"] not in only:
            continue
        print(f"[clip {c['id']}] {c.get('title')}")
        results[c["id"]] = render_clip(src, words, c, out_dir, wd / "tmp" / f"clip{c['id']:02d}", a)
        print(f"  -> {results[c['id']]}")
        out_dir.mkdir(parents=True, exist_ok=True)
        save_json(results_path, results)
    write_summary(out_dir, info, clips, results)
    if not a.no_thumbs and out_dir.exists():
        import thumbs
        print("\n[capas] escolhendo os melhores quadros")
        done = {str(c["id"]) for c in clips if (not only or c["id"] in only) and c["id"] in results}
        thumbs.run_source(out_dir, done)
    print(f"\nPRONTO: {out_dir}")


if __name__ == "__main__":
    main()
