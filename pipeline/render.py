"""Step 3: turn Claude's clip choices into finished 9:16 Shorts.

For each clip:
  * cuts dead air between words (jump cuts, keeps a little breathing room)
  * finds faces, detects who is talking (lip motion) and follows that person
    with a smooth, mostly-still virtual camera; hard-cuts on speaker change
  * falls back to "fit" (full frame over blurred background) when nobody is
    on screen (slides, screen share, b-roll)
  * subtle alternate punch-in zoom on jump cuts to hide them (more eager at 15–40 s)
  * slow push-in on any stretch with no visual change for > STATIC_MAX s (static podcast
    shots): retention drops in the middle of ~1 min Shorts when the picture sits still
  * animated word-by-word captions + optional hook title in the first seconds
  * loudness normalized to -14 LUFS (YouTube target)

Usage:
    python pipeline/render.py work/<id> [--clips work/<id>/clips.json] [--only 1,3]
"""
from __future__ import annotations

import argparse
import bisect
import json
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
                    cpu_threads, ff_threads, ffmpeg_bin, fmt_ts, load_json, save_json, track_run,
                    video_encoder_args, video_size)
import stream  # noqa: E402

if cpu_threads():  # eco mode (gallery): leave cores for the rest of the machine
    cv2.setNumThreads(cpu_threads())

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
                pad_pre: float, pad_post: float,
                hold: list[list[float]] | None = None) -> list[tuple[float, float]]:
    """Speech-only intervals inside Claude's segments; silences > max_gap removed, except inside
    `hold` ranges (clip field): there the picture is the point (a death in a game, a drop, a
    reaction without words) and the stretch plays whole."""
    words = [w for w in words if not HESITATION.match(w["w"])]
    hold = [(float(a), float(b)) for a, b in (hold or [])]

    def held(a: float, b: float) -> bool:
        return any(ha < b and hb > a for ha, hb in hold)
    merged: list[list[float]] = []

    def add(s: float, e: float) -> None:
        # Segment order is the edit order (a cold open puts a later line first), so never
        # sort: only glue a stretch to the previous one when it continues it in time.
        if merged and merged[-1][0] <= s <= merged[-1][1] + 0.02:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])

    for seg_s, seg_e in segments:
        # A word belongs to the segment if it STARTS inside it; never chop the
        # last word mid-syllable just because seg_e was set at its start.
        ws = [w for w in words if seg_s - 0.05 <= w["s"] < seg_e]
        if not ws:
            add(seg_s, seg_e)
            continue
        cur_s = seg_s if held(seg_s, ws[0]["s"]) else max(seg_s, ws[0]["s"] - pad_pre)
        prev_e = ws[0]["e"]
        for w in ws[1:]:
            if w["s"] - prev_e > max_gap and not held(prev_e, w["s"]):
                add(cur_s, prev_e + pad_post)
                cur_s = w["s"] - pad_pre
            prev_e = w["e"]
        # Let the last word finish (+pad), but don't bleed into the next word.
        nxt = next((w["s"] for w in words if w["s"] >= seg_e), None)
        end = max(seg_e, prev_e + pad_post)
        if nxt is not None:
            end = min(end, max(prev_e, nxt - 0.02))
        add(cur_s, end)
    return [(s, e) for s, e in merged if e - s >= 0.12]


ENV_HOP = 0.01  # s per loudness frame when checking cut points


def _envelope(src: Path, t0: float, t1: float) -> np.ndarray:
    """Short-term loudness (dB, 10 ms frames) of the source audio between t0 and t1."""
    raw = subprocess.run([ffmpeg_bin(), "-v", "error", "-ss", f"{t0:.3f}", "-t", f"{t1 - t0:.3f}",
                          "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                         capture_output=True, check=True).stdout
    a = np.frombuffer(raw, np.float32)
    n = int(16000 * ENV_HOP)
    k = len(a) // n
    if k == 0:
        return np.zeros(0)
    rms = np.sqrt((a[:k * n].reshape(k, n).astype(np.float64) ** 2).mean(axis=1) + 1e-12)
    return 20 * np.log10(rms + 1e-9)


def refine_keeps(src: Path, keeps: list[tuple[float, float]], words: list[dict],
                 max_pre: float = 0.12, max_post: float = 0.25) -> tuple[list[tuple[float, float]], dict]:
    """Whisper word times are often ~100 ms off, so a cut can clip the first consonant or the
    tail of the last syllable. Look at the real audio at every cut and, when it lands on sound,
    move it outwards to the nearest quiet spot — never into a word that was left out."""
    if not keeps or not words:
        return keeps, {}
    starts = sorted(w["s"] for w in words)
    ends = sorted(w["e"] for w in words)
    envs = []
    for s, e in keeps:
        t0 = max(0.0, s - max_pre - 0.05)
        envs.append((t0, _envelope(src, t0, e + max_post + 0.05)))
    allv = np.concatenate([v for _, v in envs if len(v)] or [np.zeros(0)])
    if len(allv) < 100:
        return keeps, {}
    floor, speech = np.percentile(allv, 10), np.percentile(allv, 90)
    if speech - floor < 10:  # no real silence (music bed, noisy room): trust the word times
        return keeps, {"skipped": "sem silêncio claro"}
    thr = float(floor + max(6.0, 0.25 * (speech - floor)))
    out: list[list[float]] = []
    loud_before = loud_after = moved = 0
    for (s, e), (t0, env) in zip(keeps, envs):
        def lvl(t: float) -> float:
            return float(env[min(len(env) - 1, max(0, int(round((t - t0) / ENV_HOP))))])

        i = bisect.bisect_right(ends, s + 0.01) - 1          # last word over before s
        lo = min(s, max(s - max_pre, t0, ends[i] + 0.02 if i >= 0 else 0.0))
        j = bisect.bisect_left(starts, e - 0.01)             # first word not yet started at e
        hi = max(e, min(e + max_post, starts[j] - 0.02 if j < len(starts) else e + max_post))
        ns, ne = s, e
        loud_before += (lvl(s) > thr) + (lvl(e) > thr)
        if lvl(s) > thr:
            grid = np.arange(s, lo - 1e-9, -ENV_HOP)
            quiet = [t for t in grid if lvl(t) <= thr]
            ns = quiet[0] if quiet else min(grid, key=lvl)
        if lvl(e) > thr:
            grid = np.arange(e, hi + 1e-9, ENV_HOP)
            quiet = [t for t in grid if lvl(t) <= thr]
            ne = min(hi, quiet[0] + 0.03) if quiet else min(grid, key=lvl)
        ns, ne = float(ns), float(ne)
        loud_after += (lvl(ns) > thr) + (lvl(ne) > thr)
        moved += (abs(ns - s) > 1e-3) + (abs(ne - e) > 1e-3)
        if out and out[-1][0] <= ns <= out[-1][1] + 0.02:
            out[-1][1] = max(out[-1][1], ne)
        else:
            out.append([ns, ne])
    return [(a, b) for a, b in out], {"cuts": 2 * len(keeps), "moved": moved,
                                     "on_sound_before": loud_before, "on_sound_after": loud_after}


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


def in_cut(w: dict, tl: Timeline) -> bool:
    """Word really heard in the cut: at least ~50 ms of it inside a kept stretch (a word that
    merely starts at the very end of a stretch must not flash as a caption on the last frame)."""
    d = min(0.05, (w["e"] - w["s"]) / 2)
    return tl.to_out(w["s"] + d) is not None or tl.to_out(w["e"] - d) is not None


def map_words(words: list[dict], tl: Timeline) -> list[dict]:
    out = []
    for w in words:
        if HESITATION.match(w["w"]) or not in_cut(w, tl):
            continue
        s, e = tl.to_out(w["s"]), tl.to_out(w["e"])
        if s is None and e is None:
            continue
        if s is None:
            s = max(0.0, e - (w["e"] - w["s"]))
        if e is None:
            e = s + (w["e"] - w["s"])
        out.append({"w": w["w"], "s": s, "e": max(e, s + 0.05)})
    return sorted(out, key=lambda w: w["s"])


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
    cmd = [ffmpeg_bin(), "-v", "error", *ff_threads(), "-ss", f"{start:.3f}", "-t", f"{dur:.3f}",
           "-i", str(src), "-an", "-vf", f"fps={fps},scale={w}:{h}:flags=lanczos", "-f", "rawvideo",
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


SCENE_GRAY = 15.0   # mean abs diff (0-255) of a 32x18 thumbnail between samples
SCENE_HIST = 0.2    # Bhattacharyya distance of the hue/sat histogram
CUT_BURST = 0.4     # s: per-frame cuts closer than this are one transition (or motion, not a cut)
FLASH = 0.3         # s: shots shorter than this inside a kept stretch are frozen over (see flash_plan)
BIG_FACE = 0.30     # face width / crop width above which a shot is already a close-up: no punch-in
PIP_FACE = 0.10     # face width / source width below which a face low in the frame (or tucked in a top
                    # corner) is a picture-in-picture over a full-screen graphic: show the whole frame


def _is_pip(cx: float, cy: float, w: float, W: int, H: int) -> bool:
    """Small face sitting where a camera never puts one (bottom part, or a top corner): the source
    is showing a graphic with the host in a little window. Cropping on that face fills the short
    with a slice of the graphic, so the shot goes "fit" instead."""
    if w >= PIP_FACE * W:
        return False
    return cy > 0.6 * H or (cy < 0.25 * H and (cx < 0.25 * W or cx > 0.75 * W))
HEAD_UP = 0.95      # top of the head (hair) above the face-box center, in face widths
STATIC_MAX = 4.5    # s without any visual change (camera cut, zoom step, reframe) before a push-in
DRIFT = 0.07        # push-in over such a stretch (zoom 1 → 1.07), smoothstep
DRIFT_CLOSE = 0.035 # same on a close-up (face already big: keep the head in)
DRIFT_PART = 6.0    # s: a longer still stretch alternates push-in / pull-out
MID = (15.0, 40.0)  # where viewers drop off in ~1 min Shorts: punch-in on jump cuts sooner


def _scene_sig(frame: np.ndarray):
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    h = cv2.calcHist([hsv], [0, 1], None, [16, 8], [0, 180, 0, 256])
    cv2.normalize(h, h)
    g = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (32, 18),
                   interpolation=cv2.INTER_AREA).astype(np.float32)
    return h, g


def _scene_cut(a, b) -> bool:
    """Camera change in the source edit (measured: cuts 22–70 gray diff, same shot <= 9)."""
    gd = float(np.abs(a[1] - b[1]).mean())
    return gd > 2.5 * SCENE_GRAY or (gd > SCENE_GRAY and
                                     cv2.compareHist(a[0], b[0], cv2.HISTCMP_BHATTACHARYYA) > SCENE_HIST)


def detect_cuts(src: Path, tl: Timeline) -> list[float]:
    """Camera changes of the source edit, checked on every rendered frame (OUT_FPS grid, tiny
    frames): output time of the first frame of each new shot. The 6 fps face samples alone miss
    shots shorter than a sample step and cuts between two similar-looking samples, and only know
    the cut to within 1/6 s. Jump cuts between kept stretches are not listed (always a new scene)."""
    cuts = []
    gap = round(CUT_BURST * OUT_FPS)
    for (s, e), o in zip(tl.keeps, tl.out_starts):
        need = round((e - s) * OUT_FPS)
        sigs = [_scene_sig(f) for k, f in zip(range(need), decode_frames(src, s, e - s + 0.2, OUT_FPS, 96, 54))]
        hits = [k for k in range(1, len(sigs)) if _scene_cut(sigs[k - 1], sigs[k])]
        # fast motion, flashes and animated b-roll trip the per-frame test on several frames in a
        # row: a burst is one camera change only if the picture before it and after it differ
        groups: list[list[int]] = []
        for k in hits:
            if groups and k - groups[-1][-1] <= gap:
                groups[-1].append(k)
            else:
                groups.append([k])
        for g in groups:
            if len(g) == 1 or _scene_cut(sigs[g[0] - 1], sigs[g[-1]]):
                cuts.append(round(o + g[0] / OUT_FPS, 4))
    return cuts


def flash_plan(tl: Timeline, cuts: list[float], i: int) -> list[str]:
    """Per output frame of kept stretch i: 'own' (render it), 'next' (show the first frame of the
    next real shot) or 'prev' (repeat the last shown frame). A jump cut that lands right next to
    a camera change of the source leaves 1-8 frame flashes of another camera; they have no face
    sample of their own (badly framed) and only read as a glitch, so they are frozen over."""
    s, e = tl.keeps[i]
    o = tl.out_starts[i]
    need = round((e - s) * OUT_FPS)
    edges = [0] + sorted({round((c - o) * OUT_FPS) for c in cuts if o < c < o + (e - s)} - {0, need}) + [need]
    shots = [(a, b) for a, b in zip(edges, edges[1:]) if b > a]
    good = [b - a >= FLASH * OUT_FPS for a, b in shots]
    if not any(good) or all(good):
        return ["own"] * need
    first = good.index(True)
    out = []
    for k, ((a, b), ok) in enumerate(zip(shots, good)):
        out += ["own" if ok else ("next" if k < first else "prev")] * (b - a)
    return out


def analyze_faces(src: Path, tl: Timeline, W: int, H: int, cuts: list[float] | None = None) -> list[dict]:
    """Return samples: {t, scene, faces:[{id,cx,cy,w,h,motion}]} in source pixel coords.
    `scene` changes at every jump cut and at every camera change inside the source (exact
    frame-level `cuts` from detect_cuts, plus what the samples show, e.g. dissolves)."""
    aw = ANALYSIS_W
    ah = int(round(H * aw / W / 2) * 2)
    scale = W / aw
    det = cv2.FaceDetectorYN.create(str(FACE_MODEL), "", (aw, ah), 0.6, 0.3, 50)
    tracks: list[Track] = []
    next_id = 0
    samples = []
    scene = -1
    cuts = sorted(cuts or [])
    step = max(1, round(OUT_FPS / SAMPLE_FPS))
    for (s, e), o in zip(tl.keeps, tl.out_starts):
        # Same frame grid as the render loop (decode at OUT_FPS, keep every `step`-th frame): an
        # fps=6 decode lands a couple of frames off, so a sample "before" a camera change could
        # already show the next shot and its framing got applied to the old one. Each cut also
        # gets a sample on its exact first frame, so the new shot is framed from frame one.
        need = round((e - s) * OUT_FPS)
        cut_k = {round((c - o) * OUT_FPS) for c in cuts if o < c < o + (e - s)}
        prev_sig = None
        for k, frame in enumerate(decode_frames(src, s, e - s + 0.2, OUT_FPS, aw, ah)):
            if k >= need:
                break
            if k % step and k not in cut_k:
                continue
            t = o + k / OUT_FPS
            sig = _scene_sig(frame)
            if prev_sig is None or k in cut_k or _scene_cut(prev_sig, sig):
                scene += 1
                for tr in tracks:  # another shot: positions and mouth motion don't carry over
                    tr.t, tr.patch = -1e9, None
            prev_sig = sig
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
            samples.append({"t": t, "scene": scene, "faces": rec})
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
    scene: np.ndarray | None = None
    switches: int = 0
    fw: np.ndarray | None = None  # framed face width (source px), 0 when not framing a face


def _best_face(block: list[dict], W: int):
    """Who to frame in a shot where the chosen speaker isn't visible: whoever talks most."""
    score: dict[int, list] = {}
    for s in block:
        for f in s["faces"]:
            score.setdefault(f["id"], []).append(f)
    if not score:
        return None
    return max(score.items(), key=lambda kv: (np.mean([f["motion"] for f in kv[1]]) + 1e-3)
               * math.sqrt(np.mean([f["w"] for f in kv[1]]) / W) * len(kv[1]))[0]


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
                    np.full(m, H / 2), [1.0] * len(tl.keeps), np.zeros(m, int))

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
    fw = np.zeros(n)
    win_runs = _runs(flat)
    scene = np.array([s.get("scene", 0) for s in samples])
    blk = 0
    for tid, a, b in win_runs:
        sa, sb = a * win, min(n, b * win)
        # Each shot of the source (and each jump cut) is framed on its own: smoothing or
        # interpolating across a camera change would aim the wide shot where the close-up
        # face was (empty background on screen until the camera catches up).
        for _sc, ba, bb in _runs(list(scene[sa:sb])):
            ba, bb = sa + ba, sa + bb
            run_id[ba:bb] = blk
            blk += 1
            if tid is None:
                mode[ba:bb] = 1
                continue
            fid = tid
            if not any(f["id"] == tid for j in range(ba, bb) for f in samples[j]["faces"]):
                fid = _best_face(samples[ba:bb], W)
            xs, ys, ws, have = [], [], [], []
            for j in range(ba, bb):
                f = next((f for f in samples[j]["faces"] if f["id"] == fid), None)
                if f:
                    xs.append(f["cx"])
                    ys.append(f["cy"])
                    ws.append(f["w"])
                    have.append(j)
            if not have or _is_pip(float(np.median(xs)), float(np.median(ys)), float(np.median(ws)), W, H):
                mode[ba:bb] = 1
                continue
            idx = np.arange(ba, bb)
            px = _smooth_camera(np.interp(idx, have, xs), W)
            py = _smooth_camera(np.interp(idx, have, ys), H)
            cx[ba:bb], cy[ba:bb] = px, py
            fw[ba:bb] = float(np.median(ws))

    # --- one look per short shot: the 1 s speaker windows don't line up with shots, so a shot
    # shorter than min_shot could start in "fit" and jump to a face crop halfway (or the other
    # way). Such a shot takes its majority mode; a face crop holds the nearest face target.
    for _sc, a, b in _runs(list(scene)):
        if b - a >= min_shot * SAMPLE_FPS or len(set(mode[a:b])) < 2:
            continue
        if (mode[a:b] == 0).sum() * 2 >= b - a:
            face = [j for j in range(a, b) if mode[j] == 0]
            for j in range(a, b):
                if mode[j] == 1:
                    near = min(face, key=lambda f: abs(f - j))
                    mode[j], cx[j], cy[j], fw[j] = 0, cx[near], cy[near], fw[near]
            run_id[a:b] = run_id[face[0]]
        else:
            mode[a:b] = 1
            run_id[a:b] = run_id[a]

    # --- punch-in zoom alternating on jump cuts (only when cut is inside a shot)
    # A source that is already a close-up gets no punch-in: the face would fill the frame and
    # the top of the head would be cut off.
    cw0 = H * 9 / 16 if W * 16 >= H * 9 else float(W)
    zooms = [1.0]
    last_change = 0.0
    for i in range(1, len(tl.keeps)):
        t = tl.out_starts[i]
        z = zooms[-1]
        j = min(n - 1, int(np.searchsorted(grid_t, t - 1e-6)))
        jp = max(0, j - 1)
        same_shot = run_id[j] == run_id[jp] and mode[j] == 0
        if max(fw[j], fw[jp]) > BIG_FACE * cw0:
            if z != 1.0:
                last_change = t
            z = 1.0
        elif punch > 1.0 and same_shot and t - last_change >= (2.0 if MID[0] <= t <= MID[1] else 3.0):
            z = punch if z == 1.0 else 1.0
            last_change = t
        zooms.append(z)
    # virtual-camera cuts we add: target changes inside one source shot (camera changes
    # of the original edit and jump cuts are not ours)
    switches = sum(1 for x, y in zip(win_runs, win_runs[1:])
                   if x[0] != y[0] and y[1] * win < n and scene[y[1] * win] == scene[y[1] * win - 1])
    return Plan(grid_t, mode, run_id, cx, cy, zooms, scene, switches, fw)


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
    def __init__(self, W: int, H: int, plan: Plan, tl: Timeline, cuts: list[float] | None = None):
        self.W, self.H, self.plan, self.tl = W, H, plan, tl
        self.cuts = np.array(sorted(cuts)) if cuts else None
        if W * 16 >= H * 9:
            self.ch0, self.cw0 = float(H), H * 9 / 16
        else:
            self.cw0, self.ch0 = float(W), W * 16 / 9
        self.prev_px: np.ndarray | None = None
        self.cut_seen = -1
        self._static_spans()

    def _static_spans(self) -> None:
        """Stretches with no visual change (source camera cut, punch-in step, reframe on another
        target or layout): the long ones get a slow push-in (drift)."""
        p, tl = self.plan, self.tl
        n = len(p.mode)
        gt = p.grid_t if len(p.grid_t) == n else np.arange(n) / SAMPLE_FPS
        ch = {0.0, float(tl.duration)}
        ch.update(float(c) for c in (self.cuts if self.cuts is not None else []))
        ch.update(float(tl.out_starts[i]) for i in range(1, len(tl.keeps))
                  if p.zoom_per_keep[i] != p.zoom_per_keep[i - 1])
        ch.update(float(gt[k]) for k in range(1, n) if p.run[k] != p.run[k - 1] or p.mode[k] != p.mode[k - 1])
        pts = sorted(x for x in ch if 0 <= x <= tl.duration)
        spans = list(zip(pts, pts[1:]))
        self.static_max = max((b - a for a, b in spans), default=0.0)
        self.drift_spans = [(a, b) for a, b in spans if b - a > STATIC_MAX]

    def _drift(self, t: float, close: bool) -> float:
        """Zoom factor of the slow push: a long still stretch is split into ~DRIFT_PART s parts
        that alternate in and out (continuous, no jump), so something moves every few seconds."""
        for a, b in self.drift_spans:
            if a <= t < b:
                parts = max(1, round((b - a) / DRIFT_PART))
                k, x = divmod((t - a) / (b - a) * parts, 1.0)
                x = x * x * (3 - 2 * x)
                if int(k) % 2:
                    x = 1 - x
                return 1.0 + (DRIFT_CLOSE if close else DRIFT) * x
        return 1.0

    def _state(self, t: float, frame: np.ndarray):
        p = self.plan
        n = len(p.mode)
        gt = p.grid_t if len(p.grid_t) == n else np.arange(n) / SAMPLE_FPS
        # samples are indexed by their real time: each kept stretch starts its own 6 fps grid
        i = min(n - 1, max(0, int(np.searchsorted(gt, t + 1e-6)) - 1))
        j = min(n - 1, i + 1)
        if self.cuts is not None:
            # exact camera change between sample i and this frame: frame the new shot from its own
            # first sample (no glide from the old shot), if that sample is still in this stretch
            c = np.searchsorted(self.cuts, t + 1e-6) - 1
            if c >= 0 and self.cuts[c] > gt[i] + 1e-6:
                k = self.tl.interval_at(t)
                end = self.tl.out_starts[k] + (self.tl.keeps[k][1] - self.tl.keeps[k][0])
                jn = min(n - 1, int(np.searchsorted(gt, self.cuts[c] - 1e-6)))
                if gt[jn] < end - 1e-6:
                    i = jn
                    j = min(n - 1, i + 1)
            return self._target(i, j, t)
        px = frame[::36, ::36].astype(np.int16)
        if j != i and p.scene is not None and p.scene[j] != p.scene[i] and gt[j] - gt[i] < 0.5:
            # a source camera change happens somewhere before sample j: switch on the exact frame
            if self.cut_seen == j or (self.prev_px is not None and
                                      float(np.abs(px - self.prev_px).mean()) > SCENE_GRAY):
                self.cut_seen = i = j
        self.prev_px = px
        return self._target(i, j, t)

    def _target(self, i: int, j: int, t: float):
        p = self.plan
        n = len(p.mode)
        gt = p.grid_t if len(p.grid_t) == n else np.arange(n) / SAMPLE_FPS
        if j != i and p.run[i] == p.run[j] and gt[j] > gt[i]:
            frac = min(1.0, max(0.0, (t - gt[i]) / (gt[j] - gt[i])))
            cx = p.cx[i] + (p.cx[j] - p.cx[i]) * frac
            cy = p.cy[i] + (p.cy[j] - p.cy[i]) * frac
        else:
            cx, cy = p.cx[i], p.cy[i]
        return int(p.mode[i]), cx, cy, (float(p.fw[i]) if p.fw is not None else 0.0)

    def compose(self, frame: np.ndarray, t: float) -> np.ndarray:
        mode, cx, cy, fw = self._state(t, frame)
        if mode == 1:
            return self._fit(frame)
        z = self.plan.zoom_per_keep[self.tl.interval_at(t)]
        z *= self._drift(t, fw > BIG_FACE * self.cw0)
        cw, ch = self.cw0 / z, self.ch0 / z
        x = min(max(cx - cw / 2, 0), self.W - cw)
        y = cy - ch * 0.40
        if fw:  # keep the whole head in: hair top plus a little air below the frame edge
            y = min(y, cy - HEAD_UP * fw - 0.04 * ch)
        y = min(max(y, 0), self.H - ch) if ch < self.H else (self.H - ch) / 2
        # One affine warp with fractional offsets: a slow pan glides instead of stepping a
        # whole source pixel (~2 output px) at a time, as an int() crop + resize did.
        k = OUT_W / cw
        m = np.float32([[k, 0, -x * k], [0, k, -y * k]])
        return cv2.warpAffine(frame, m, (OUT_W, OUT_H), flags=cv2.INTER_CUBIC,
                              borderMode=cv2.BORDER_REPLICATE)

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
    cat = "".join(labels) + f"concat=n={len(keeps)}:v=0:a=1,"
    script = out_wav.with_suffix(".filter.txt")
    # Pass 1 measures the edit; pass 2 applies one linear gain to hit -14 LUFS. Single-pass
    # loudnorm rides the gain up and down inside the clip (audible "pumping" between lines).
    target = "I=-14:TP=-1.5:LRA=11"
    script.write_text(";\n".join(lines + [cat + f"loudnorm={target}:print_format=json[out]"]),
                      encoding="utf-8")
    r = subprocess.run([ffmpeg_bin(), "-hide_banner", "-nostats", "-i", str(src),
                        "-/filter_complex", str(script), "-map", "[out]", "-f", "null", "-"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    norm = f"loudnorm={target}"
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", r.stderr or "")
    if r.returncode == 0 and m:
        st = json.loads(m.group(0))
        if all(math.isfinite(float(st[k])) for k in ("input_i", "input_tp", "input_lra", "input_thresh")):
            norm += (f":measured_I={st['input_i']}:measured_TP={st['input_tp']}"
                     f":measured_LRA={st['input_lra']}:measured_thresh={st['input_thresh']}"
                     f":offset={st['target_offset']}:linear=true")
    script.write_text(";\n".join(lines + [cat + norm + ",aresample=48000[out]"]), encoding="utf-8")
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
    cands.sort(key=lambda c: c.stem.lower().replace(" ", "_") != key)  # nome exato antes do prefixo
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
        # -20 LUFS ends ~-26.5 LUFS under speech (~12 dB below the -14 LUFS voice): too loud
        # (user, 2026-11-20). Default -24 → ~-30.5 (~16 dB below).
        # -24/ratio 3 gave ~-32 (18 dB below): inaudible on phone speakers.
        # threshold 0.02/ratio 6 crushed it to ~-45 LUFS — don't go back.
        "[m][sc]sidechaincompress=threshold=0.05:ratio=2:attack=15:release=450:makeup=1[md];"
        # loudnorm works at 192 kHz and amix keeps it: back to 48 kHz, or the AAC comes out
        # at 96 kHz (bits wasted on inaudible band).
        "[v][md]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95,"
        "aresample=48000[out]")
    subprocess.run([ffmpeg_bin(), "-y", "-v", "error", "-i", str(voice_wav),
                    "-stream_loop", "-1", "-i", str(music), "-filter_complex", graph,
                    "-map", "[out]", "-ac", "2", "-c:a", "pcm_s16le", str(out_wav)], check=True)


def render_clip(src: Path, words: list[dict], clip: dict, out_dir: Path, tmp: Path,
                args) -> dict:
    W, H, _ = video_size(src)
    segs = clip.get("segments") or [[clip["start"], clip["end"]]]
    keeps = build_keeps(words, segs, clip.get("max_gap", args.max_gap), args.pad_pre, args.pad_post,
                        clip.get("hold"))
    snap = {}
    if not args.no_snap:
        keeps, snap = refine_keeps(src, keeps, words)
        if snap.get("cuts"):
            print(f"  cortes no áudio: {snap['moved']}/{snap['cuts']} ajustados; caíam em som: "
                  f"{snap['on_sound_before']} → {snap['on_sound_after']}")
    tl = Timeline(keeps)
    print(f"  {len(keeps)} trechos, {tl.duration:.1f}s (original {sum(e - s for s, e in segs):.1f}s)")

    layout = clip.get("layout", "auto")
    if layout == "stream":  # live gameplay: fixed regions (webcam band + game), no face tracking
        lay = clip.get("_stream_layout") or {}
        print(f"  layout de live: jogo={lay.get('game')} cam={(lay.get('cam') or {}).get('box')}")
        cuts, plan = [], None
        comp = stream.StreamComposer(lay)
    else:
        print("  analisando rostos/falante...")
        cuts = detect_cuts(src, tl) if layout != "fit" else []
        if cuts:
            print(f"  {len(cuts)} troca(s) de câmera no original: " + ", ".join(f"{c:.2f}s" for c in cuts[:12])
                  + ("…" if len(cuts) > 12 else ""))
        samples = analyze_faces(src, tl, W, H, cuts) if layout != "fit" else []
        plan = plan_camera(samples, tl, W, H, layout, args.punch if clip.get("punch", True) else 1.0)
        comp = Composer(W, H, plan, tl, cuts)

    tmp.mkdir(parents=True, exist_ok=True)
    wav = tmp / "audio.wav"
    render_audio(src, keeps, wav)
    muted = clip.get("music_lufs", 0) <= MUSIC_MUTE  # galeria: volume no mínimo = sem trilha
    music = None if args.no_music or muted else resolve_music(clip.get("music"))
    if music:
        print(f"  trilha: {music.name}")
        mixed = tmp / "audio_music.wav"
        mix_music(wav, music, mixed, tl.duration, clip.get("music_lufs", args.music_lufs))
        wav = mixed

    ass = tmp / "captions.ass"
    if not args.no_captions:
        write_ass(ass, map_words(words, tl), tl.duration, clip.get("hook_text"),
                  args.upper, clip.get("caption_y", args.caption_y))

    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{clip['id']:02d}_{slug(clip.get('title', 'clip'))}.mp4"
    vf = []
    if not args.no_captions:
        rel = ass.relative_to(ROOT).as_posix()
        vf = ["-vf", f"ass={rel}:fontsdir={FONTS.relative_to(ROOT).as_posix()}"]
    enc = [ffmpeg_bin(), "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
           "-s", f"{OUT_W}x{OUT_H}", "-r", str(OUT_FPS), "-i", "-", "-i", str(wav),
           *vf, *video_encoder_args(), "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
           "-map", "0:v", "-map", "1:a", "-movflags", "+faststart", str(out)]
    p = subprocess.Popen(enc, stdin=subprocess.PIPE, cwd=ROOT)

    print("  renderizando vídeo...")
    flashes = 0
    for i, ((s, e), o) in enumerate(zip(tl.keeps, tl.out_starts)):
        f0, f1 = round(o * OUT_FPS), round((o + e - s) * OUT_FPS)
        need = f1 - f0
        fp = flash_plan(tl, cuts, i)
        flashes += sum(x != "own" for x in fp)
        last = None
        k = held = 0  # held: leading flash frames waiting for the first real shot
        for frame in decode_frames(src, s, e - s + 0.2, OUT_FPS, W, H):
            if k >= need:
                break
            how = fp[k] if k < len(fp) else "own"
            if how == "next":
                held += 1
            elif how == "prev" and last is not None:
                p.stdin.write(last.tobytes())
            else:
                last = comp.compose(frame, (f0 + k) / OUT_FPS)
                p.stdin.write(last.tobytes() * (held + 1))
                held = 0
            k += 1
        k -= held
        while k < need and last is not None:
            p.stdin.write(last.tobytes())
            k += 1
        print(f"\r  {i + 1}/{len(tl.keeps)}", end="", flush=True)
    print()
    if flashes:
        print(f"  {flashes} quadro(s) de flash de outra câmera congelados (tomadas < {FLASH:.1f}s)")
    p.stdin.close()
    if p.wait() != 0:
        raise RuntimeError("ffmpeg falhou ao codificar")
    for f in tmp.glob("*.wav"):  # ~80 MB per clip; captions/filter scripts stay for debugging
        f.unlink(missing_ok=True)

    qa = lint_clip(words, tl)
    for q in qa:
        print(f"  [qa] {q}")
    fit_share = (float(plan.mode.mean()) if len(plan.mode) else 1.0) if plan else 0.0
    return {"file": str(out), "duration": round(tl.duration, 2),
            "removed_silence_s": round(sum(e - s for s, e in segs) - tl.duration, 2),
            "jump_cuts": len(keeps) - 1, "speaker_switches": plan.switches if plan else 0, "camera_cuts": len(cuts),
            "cuts_on_sound": snap.get("on_sound_after"),
            "fit_layout_share": round(fit_share, 2),
            "static_max_s": round(comp.static_max, 1), "push_ins": len(comp.drift_spans), "qa": qa,
            "keeps": [[round(a, 3), round(b, 3)] for a, b in keeps]}  # galeria: transcrição no tempo do corte


MUSIC_MUTE = -60.0  # music_lufs at or below this = no soundtrack


def render_live_clip(wd: Path, words: list[dict], clip: dict, out_dir: Path, tmp: Path, args) -> dict:
    """Live workdir (no source.mp4): fetch the clip's stretch in HD, render it in local time
    (words/segments shifted to the part), report keeps back in the live's time."""
    segs = clip.get("segments") or [[clip["start"], clip["end"]]]
    lo, hi = min(s for s, _ in segs), max(e for _, e in segs)
    part, off = stream.ensure_part(wd, lo, hi)
    c2 = {**clip, "segments": [[s - off, e - off] for s, e in segs],
          "hold": [[a - off, b - off] for a, b in clip.get("hold") or []]}
    c2.setdefault("layout", "stream")
    c2.setdefault("max_gap", stream.STREAM_MAX_GAP)
    c2.setdefault("music_lufs", stream.MUSIC_LUFS)
    if c2["layout"] == "stream":
        c2.setdefault("caption_y", stream.CAPTION_Y)
        c2["_stream_layout"] = stream.part_layout(wd, part, off, segs)
    w2 = [{**w, "s": round(w["s"] - off, 3), "e": round(w["e"] - off, 3)}
          for w in words if lo - 30 <= w["s"] <= hi + 30]
    res = render_clip(part, w2, c2, out_dir, tmp, args)
    res["keeps"] = [[round(a + off, 3), round(b + off, 3)] for a, b in res["keeps"]]
    if c2["layout"] == "stream":
        res["stream_layout"] = c2["_stream_layout"]
    return res


# words a finished thought practically never ends on (Whisper often drops the final period,
# so missing punctuation alone says nothing)
DANGLING_END = {"de", "da", "do", "das", "dos", "o", "a", "os", "as", "e", "que", "em", "no", "na",
                "nos", "nas", "pra", "pro", "um", "uma", "com", "por", "se", "mas", "porque", "tipo",
                "the", "of", "to", "and", "but", "a", "an"}
WEAK_OPEN = ("então", "e aí", "tipo", "né", "daí", "enfim", "aí", "e", "bom")


def lint_clip(words: list[dict], tl: Timeline) -> list[str]:
    """Objective red flags of a finished cut, for the /shorts QA step and the gallery."""
    ws = sorted((w for w in words if not HESITATION.match(w["w"]) and in_cut(w, tl)),
                key=lambda w: tl.to_out(w["s"]) or tl.to_out(w["e"]))
    out = []
    if not ws:
        return ["Nenhuma fala transcrita dentro do corte"]
    norm = [re.sub(r"[^\w]+", "", w["w"].lower()) for w in ws[:2]]
    opener = next((o for o in WEAK_OPEN if " ".join(norm[:len(o.split())]) == o), None)
    if opener:
        out.append(f"Começa com \"{ws[0]['w']}\": gancho fraco (comece na frase forte)")
    last = re.sub(r"[^\w]+", "", ws[-1]["w"].lower())
    if last in DANGLING_END and not re.search(r"[.?!…]$", ws[-1]["w"]):
        out.append(f"Termina em \"{ws[-1]['w']}\" (\"…{' '.join(w['w'] for w in ws[-3:])}\"): "
                   "frase cortada no meio")
    if tl.duration < 45:
        out.append(f"Curto: {tl.duration:.0f} s (alvo 60–90 s)")
    elif tl.duration > 125:
        out.append(f"Longo: {tl.duration:.0f} s (retenção cai depois de ~2 min)")
    doubt = [w["w"] for w in ws if w.get("p", 1) < 0.35]
    if len(doubt) >= max(4, 0.04 * len(ws)):
        out.append(f"{len(doubt)} palavras com transcrição incerta na legenda (ex.: {', '.join(doubt[:4])}): confira")
    return out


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
    ap.add_argument("--no-snap", action="store_true",
                    help="não ajusta os pontos de corte pelo áudio (usa só os tempos do Whisper)")
    ap.add_argument("--out-dir", default=None, help="pasta de saída (padrão output/<id>)")
    ap.add_argument("--punch", type=float, default=1.12, help="zoom nos jump cuts (1 = desliga)")
    ap.add_argument("--caption-y", type=int, default=1340)
    ap.add_argument("--upper", action="store_true", help="legendas em CAIXA ALTA")
    ap.add_argument("--no-captions", action="store_true")
    ap.add_argument("--no-music", action="store_true", help="ignora o campo 'music' dos cortes")
    ap.add_argument("--no-thumbs", action="store_true", help="não escolhe os quadros de capa")
    ap.add_argument("--music-lufs", type=float, default=-24,
                    help="volume base da trilha antes do ducking (LUFS; voz fica em -14). "
                         "-24 → ~16 dB abaixo da voz na fala (-20 = ~12 dB). Mais negativo = mais baixo")
    a = ap.parse_args()

    ensure_assets()
    wd = Path(a.workdir).resolve()
    src = wd / "source.mp4"
    live = stream.is_stream(wd) and not src.is_file()
    words = load_json(wd / "words.json")["words"]
    info = load_json(wd / "info.json")
    track_run("render", wd.name, f"Renderizar: {info.get('title') or wd.name}")
    clips = load_json(Path(a.clips) if a.clips else wd / "clips.json")["clips"]
    only = {int(x) for x in a.only.split(",")} if a.only else None

    out_dir = Path(a.out_dir).resolve() if a.out_dir else OUTPUT / wd.name
    results_path = out_dir / "results.json"
    results = {int(k): v for k, v in load_json(results_path).items()} if results_path.exists() else {}
    for c in clips:
        if only and c["id"] not in only:
            continue
        print(f"[clip {c['id']}] {c.get('title')}")
        tmp = wd / "tmp" / f"clip{c['id']:02d}"
        if live:
            results[c["id"]] = render_live_clip(wd, words, c, out_dir, tmp, a)
        else:
            results[c["id"]] = render_clip(src, words, c, out_dir, tmp, a)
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
