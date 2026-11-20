"""Pick the best cover frames of each rendered Short.

YouTube doesn't take a custom thumbnail for Shorts: in the app you can only pick a frame of
the video. So we pick the frames for you, on the *rendered* 9:16 mp4 (timestamps are the ones
you drag to in the app; the jpgs also serve as Reels/TikTok covers).

How a frame is judged (MediaPipe Face Landmarker: 478 landmarks + 52 blendshapes + head pose):
  * eyes open and on the camera   blink / look-down / look-sideways blendshapes (glasses-proof)
  * head facing the camera        yaw absolute; pitch relative to the clip median (camera height)
  * expression                    smile, surprise (brows up + jaw); mid-word "talking mouth" and
                                  "ooh" mouth shapes lose points
  * technical                     face sharpness vs the clip median, face size, exposure,
                                  face not sinking into the caption band, not right at a cut
  * stability                     the neighbours (±1/6 s) must be good too: you will drag a
                                  slider in the app, a one-frame wonder is impossible to hit
  * hands                         hand over mouth/eyes/face (MediaPipe Hand Landmarker). The
                                  slowest model (~2x the face one), so it only runs on the
                                  finalists: the best-scored frames and their neighbours, until
                                  every pick has been checked (hands only ever lower a score).
Picks are spread in time and, when possible, show different expressions.

Writes output/<id>/capas/<NN>_<k>.jpg and output/<id>/thumbs.json:
    {"1": [{"t": 12.33, "file": "capas/01_1.jpg", "score": 0.82, "why": "sorriso"}, ...]}

Usage:
    python pipeline/thumbs.py output/<id>              # all clips
    python pipeline/thumbs.py output/<id> --only 1,3   # some clips
    python pipeline/thumbs.py --all                    # every source in output/
    python pipeline/thumbs.py output/<id> --debug      # + sheet of the top candidates (QA)
"""
from __future__ import annotations

import argparse
import math
import os
import subprocess
import sys
import unicodedata
from pathlib import Path

os.environ.setdefault("GLOG_minloglevel", "2")  # mediapipe: quiet
os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")

import cv2  # noqa: E402
import numpy as np  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (HAND_MODEL, HAND_MODEL_URL, LANDMARK_MODEL, LANDMARK_MODEL_URL, OUT_H,  # noqa: E402
                    OUTPUT, ff_threads, ffmpeg_bin, fmt_ts, load_json, save_json)

FPS = 6                   # frames analysed per second
AW, AH = 432, 768         # analysis size (9:16)
EDGE_SKIP = (0.5, 1.0)    # ignore the first / last seconds (cut-in, fade)
MIN_GAP = 3.0             # picks at least this far apart
N_PICKS = 3
CAPTION_TOP = 1300 / OUT_H  # where the burned-in captions start (render --caption-y 1340)


def clip01(x: float) -> float:
    return float(min(1.0, max(0.0, x)))


def ensure_model() -> None:
    import urllib.request
    for path, url in ((LANDMARK_MODEL, LANDMARK_MODEL_URL), (HAND_MODEL, HAND_MODEL_URL)):
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            urllib.request.urlretrieve(url, path)


class _quiet_stderr:
    """MediaPipe/LiteRT print INFO lines straight to fd 2 from C++; silence them."""
    def __enter__(self):
        sys.stderr.flush()
        self.saved = os.dup(2)
        self.null = os.open(os.devnull, os.O_WRONLY)
        os.dup2(self.null, 2)

    def __exit__(self, *exc):
        sys.stderr.flush()
        os.dup2(self.saved, 2)
        os.close(self.saved)
        os.close(self.null)


def make_landmarker():
    try:
        import mediapipe as mp
        from mediapipe.tasks.python import BaseOptions, vision
    except ImportError:
        sys.exit("thumbs.py precisa do mediapipe: .venv/Scripts/python.exe -m pip install -r requirements.txt")
    opts = vision.FaceLandmarkerOptions(
        base_options=BaseOptions(model_asset_path=str(LANDMARK_MODEL)),
        running_mode=vision.RunningMode.VIDEO, num_faces=3,
        min_face_detection_confidence=0.5, min_tracking_confidence=0.5,
        output_face_blendshapes=True, output_facial_transformation_matrixes=True)
    hopts = vision.HandLandmarkerOptions(
        base_options=BaseOptions(model_asset_path=str(HAND_MODEL)),
        running_mode=vision.RunningMode.IMAGE, num_hands=4,
        min_hand_detection_confidence=0.4, min_tracking_confidence=0.4)
    return mp, vision.FaceLandmarker.create_from_options(opts), vision.HandLandmarker.create_from_options(hopts)


def frames(src: Path):
    cmd = [ffmpeg_bin(), "-v", "error", *ff_threads(), "-i", str(src), "-an",
           "-vf", f"fps={FPS},scale={AW}:{AH}:flags=area", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    size = AW * AH * 3
    i = 0
    try:
        while len(buf := p.stdout.read(size)) == size:
            yield i / FPS, np.frombuffer(buf, np.uint8).reshape(AH, AW, 3)
            i += 1
    finally:
        p.stdout.close()
        p.wait()


# ------------------------------------------------------------------ per-frame features
def _box(pts, idx, pad: float) -> tuple[float, float, float, float]:
    xs = [pts[i].x for i in idx]; ys = [pts[i].y for i in idx]
    w, h = max(xs) - min(xs), max(ys) - min(ys)
    return min(xs) - pad * w, min(ys) - pad * h, max(xs) + pad * w, max(ys) + pad * h


def _inside(p, b) -> bool:
    return b[0] <= p.x <= b[2] and b[1] <= p.y <= b[3]


MOUTH = (61, 291, 0, 17, 13, 14)
EYES = (33, 133, 159, 145, 263, 362, 386, 374)


def measure(mp, lm, t: float, rgb: np.ndarray, prev_small: np.ndarray | None) -> dict:
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    small = cv2.resize(gray, (54, 96), interpolation=cv2.INTER_AREA).astype(np.float32)
    m = {"t": t, "small": small, "face": None,
         "cut": prev_small is not None and float(np.abs(small - prev_small).mean()) > 14,
         "sharp": float(cv2.Laplacian(gray, cv2.CV_64F).var()),
         "bright": float(gray.mean()),
         "color": float(cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)[..., 1].mean())}
    image = mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgb))
    r = lm.detect_for_video(image, int(round(t * 1000)))
    if not r.face_landmarks:
        return m
    # main face = biggest one
    best, best_area, box = 0, -1.0, None
    for i, pts in enumerate(r.face_landmarks):
        xs = np.array([p.x for p in pts]); ys = np.array([p.y for p in pts])
        area = (xs.max() - xs.min()) * (ys.max() - ys.min())
        if area > best_area:
            best, best_area, box = i, area, (xs.min(), ys.min(), xs.max(), ys.max())
    x1, y1, x2, y2 = box
    fw, fh = x2 - x1, y2 - y1
    if fh < 0.08:  # tiny background face
        return m
    bs = {c.category_name: c.score for c in r.face_blendshapes[best]}
    R = np.array(r.facial_transformation_matrixes[best])[:3, :3]
    px1, py1 = max(0, int(x1 * AW)), max(0, int(y1 * AH))
    px2, py2 = min(AW, int(x2 * AW)), min(AH, int(y2 * AH))
    crop = gray[py1:py2, px1:px2]
    if crop.size < 400:
        return m
    avg = lambda a, b: (bs[a] + bs[b]) / 2  # noqa: E731
    pts = r.face_landmarks[best]
    # hands are checked later, only on finalists (check_hands): keep the boxes and a jpg
    m["_boxes"] = (_box(pts, MOUTH, 0.35), _box(pts, EYES, 0.15), (x1, y1, x2, y2))
    m["_jpg"] = cv2.imencode(".jpg", rgb, [cv2.IMWRITE_JPEG_QUALITY, 92])[1]
    m["face"] = {
        "h": float(fh), "w": float(fw), "bottom": float(y2), "cx": float((x1 + x2) / 2),
        "sharp": float(cv2.Laplacian(crop, cv2.CV_64F).var()),
        "lum": float(crop.mean()),
        "blink": max(bs["eyeBlinkLeft"], bs["eyeBlinkRight"]),
        "down": avg("eyeLookDownLeft", "eyeLookDownRight"),
        "side": max(avg("eyeLookOutLeft", "eyeLookInRight"), avg("eyeLookInLeft", "eyeLookOutRight")),
        "smile": avg("mouthSmileLeft", "mouthSmileRight"),
        "brow": max(bs["browInnerUp"], avg("browOuterUpLeft", "browOuterUpRight")),
        "wide": avg("eyeWideLeft", "eyeWideRight"),
        "jaw": bs["jawOpen"],
        "ooh": max(bs["mouthFunnel"], bs["mouthPucker"]),
        "yaw": math.degrees(math.asin(max(-1.0, min(1.0, -R[2, 0])))),
        "pitch": math.degrees(math.atan2(R[2, 1], R[2, 2])),
        "faces": len(r.face_landmarks),
        "hand_mouth": 0, "hand_eyes": 0, "hand_face": 0,
        "x1": float(x1), "x2": float(x2), "y1": float(y1),
    }
    return m


def check_hands(mp, hands, m: dict) -> None:
    """Fill the hand-over-face features of one sample (once)."""
    jpg = m.pop("_jpg", None)
    if jpg is None or not m["face"]:
        return
    rgb = cv2.imdecode(jpg, cv2.IMREAD_COLOR)  # same channel order it was encoded with (RGB)
    hr = hands.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgb)))
    mouth, eyes, face = m["_boxes"]
    f = m["face"]
    for hp in hr.hand_landmarks or []:
        f["hand_mouth"] = max(f["hand_mouth"], sum(_inside(p, mouth) for p in hp))
        f["hand_eyes"] = max(f["hand_eyes"], sum(_inside(p, eyes) for p in hp))
        f["hand_face"] = max(f["hand_face"], sum(_inside(p, face) for p in hp))


HAND_TOP = 24  # finalists per round that get the hand check (plus their neighbours)


# ------------------------------------------------------------------ scoring
def score_face(f: dict, med: dict) -> tuple[float, str, dict]:
    # looking down lowers the lids too; a real smile squints (raises "blink") without closing the eyes
    eye = max(f["down"], f["blink"] - 0.6 * f["smile"])
    eyes_ok = clip01(1 - (eye - 0.2) / 0.3)
    gaze = clip01(1 - (f["side"] - 0.35) / 0.35)
    yaw_ok = clip01(1 - (abs(f["yaw"]) - 12) / 25)
    pitch_ok = clip01(1 - (abs(f["pitch"] - med["pitch"]) - 6) / 15)
    surprise = clip01(0.9 * f["brow"] + 0.4 * f["wide"] + (0.5 * f["jaw"] if f["brow"] > 0.25 else 0))
    smile = clip01(f["smile"] * 1.15)
    expr = max(smile, surprise)
    sharp = clip01(f["sharp"] / med["sharp"] / 1.4)
    size = clip01(f["h"] / 0.30) - max(0.0, f["h"] - 0.62)
    s = (0.27 * eyes_ok + 0.10 * gaze + 0.08 * yaw_ok + 0.08 * pitch_ok
         + 0.19 * expr + 0.18 * sharp + 0.10 * size)
    pen = {}
    if f["ooh"] > 0.3:
        pen["boca em 'u'"] = 0.15 * clip01((f["ooh"] - 0.3) / 0.3)
    if 0.12 < f["jaw"] < 0.5 and expr < 0.35:
        pen["meio da fala"] = 0.08
    if f["bottom"] > CAPTION_TOP:
        pen["legenda no rosto"] = 0.25 * clip01((f["bottom"] - CAPTION_TOP) / 0.12)
    if not 55 < f["lum"] < 205:
        pen["rosto escuro/estourado"] = 0.12
    if f["hand_mouth"] >= 2 or f["hand_eyes"] >= 2:
        pen["mão na boca/olhos"] = 0.4
    elif f["hand_face"] >= 3:
        pen["mão no rosto"] = 0.12
    cut = max(0.0, 0.015 - f["x1"]) + max(0.0, f["x2"] - 0.985) + max(0.0, 0.01 - f["y1"])
    if cut > 0:
        pen["rosto cortado"] = 0.1 + 0.3 * clip01(cut / 0.1)
    s -= sum(pen.values())
    if eye > 0.5:  # eyes closed / looking down: unusable as cover
        s *= 0.4
    if smile >= 0.45 and smile >= surprise:
        why = "sorriso"
    elif surprise >= 0.45:
        why = "surpresa"
    elif eyes_ok > 0.8 and gaze > 0.8 and yaw_ok > 0.8:
        why = "olhar na câmera"
    else:
        why = "rosto nítido"
    parts = {"olhos": eyes_ok, "olhar": gaze, "pose": (yaw_ok + pitch_ok) / 2, "expressão": expr,
             "nitidez": sharp, "tamanho": size, **{k: -v for k, v in pen.items()}}
    return s, why, parts


def score_plain(m: dict, med: dict) -> float:
    """Clip/stretch without a usable face (screens, B-roll): sharp, bright, colourful."""
    s = 0.5 * clip01(m["sharp"] / med["sharp_all"] / 1.4) + 0.3 * clip01(m["color"] / 110) + 0.2
    if not 45 < m["bright"] < 215:
        s -= 0.2
    return s


def score_all(samples: list[dict], duration: float) -> list[dict]:
    faced = [m["face"] for m in samples if m["face"]]
    med = {"sharp_all": float(np.median([m["sharp"] for m in samples])) + 1e-6}
    if faced:
        med["pitch"] = float(np.median([f["pitch"] for f in faced]))
        med["sharp"] = float(np.median([f["sharp"] for f in faced])) + 1e-6
    face_clip = len(faced) >= 0.3 * max(1, len(samples))
    raw = []
    for m in samples:
        if m["face"] and face_clip:
            s, why, parts = score_face(m["face"], med)
        elif face_clip:  # face clip, but nobody on screen here
            s, why, parts = 0.15 * score_plain(m, med), "sem rosto", {}
        else:
            s, why, parts = score_plain(m, med), "quadro nítido", {}
        raw.append({"t": m["t"], "s": s, "why": why, "parts": parts, "cut": m["cut"], "feat": m["face"] or {},
                    "face": m["face"]})
    # stability: you drag a slider in the app, so the neighbours must hold up too
    out = []
    for i, r in enumerate(raw):
        if r["t"] < EDGE_SKIP[0] or r["t"] > duration - EDGE_SKIP[1]:
            continue
        nb = [raw[j]["s"] for j in (i - 1, i + 1) if 0 <= j < len(raw)]
        stable = 0.6 * r["s"] + 0.4 * min(nb or [r["s"]])
        near_cut = r["cut"] or (i + 1 < len(raw) and raw[i + 1]["cut"])
        if near_cut:
            stable -= 0.05
        out.append({**r, "score": round(float(stable), 4)})
    return out


def _expr_vec(r: dict) -> np.ndarray:
    f = r["face"] or {}
    return np.array([f.get("smile", 0), f.get("brow", 0), f.get("jaw", 0), f.get("yaw", 0) / 30])


def pick(scored: list[dict], n: int = N_PICKS) -> list[dict]:
    """Greedy, best first, spread in time; a similar expression to one already chosen costs a bit."""
    chosen: list[dict] = []
    pool = sorted(scored, key=lambda r: -r["score"])[:200]
    while len(chosen) < n:
        best, best_v = None, -1e9
        for r in pool:
            if any(abs(r["t"] - c["t"]) < MIN_GAP for c in chosen):
                continue
            v = r["score"]
            if chosen:
                sim = min(float(np.linalg.norm(_expr_vec(r) - _expr_vec(c))) for c in chosen)
                v -= 0.06 * clip01(1 - sim / 0.4)
                if any(c["why"] == r["why"] for c in chosen):
                    v -= 0.02
            if v > best_v:
                best, best_v = r, v
        if best is None:
            break
        chosen.append(best)
    return chosen


# ------------------------------------------------------------------ io
def refine(src: Path, r: dict, half: float = 0.2) -> float:
    """Analysis runs at 6 fps; look at every real frame around the pick and keep the sharpest
    face (motion blur from talking/gesturing varies a lot frame to frame)."""
    f = r.get("feat") or {}
    t0 = max(0.0, r["t"] - half)
    w, h = 540, 960
    cmd = [ffmpeg_bin(), "-v", "error", "-ss", f"{t0:.3f}", "-t", f"{2 * half:.3f}", "-i", str(src), "-an",
           "-vf", f"scale={w}:{h}", "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=False).stdout
    n = len(raw) // (w * h)
    if n < 2:
        return r["t"]
    if f:
        x1, x2 = int(max(0, f["x1"]) * w), int(min(1, f["x2"]) * w)
        y1, y2 = int(max(0, f["y1"]) * h), int(min(1, f["bottom"]) * h)
    else:
        x1, y1, x2, y2 = w // 6, h // 6, w - w // 6, h - h // 3
    best_t, best_v = r["t"], -1.0
    for i in range(n):
        g = np.frombuffer(raw, np.uint8, w * h, i * w * h).reshape(h, w)[y1:y2, x1:x2]
        v = float(cv2.Laplacian(g, cv2.CV_64F).var()) if g.size else 0.0
        t = t0 + i / 30
        v *= 1 - 0.15 * abs(t - r["t"]) / half  # tie-break toward the analysed (scored) moment
        if v > best_v:
            best_t, best_v = t, v
    return best_t


def save_frame(src: Path, t: float, dst: Path) -> bool:
    dst.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run([ffmpeg_bin(), "-v", "error", "-y", "-ss", f"{t:.3f}", "-i", str(src),
                        "-frames:v", "1", "-q:v", "2", str(dst)], capture_output=True, check=False)
    return r.returncode == 0 and dst.exists()


def debug_sheet(src: Path, scored: list[dict], picks: list[dict], dst: Path, n: int = 12) -> None:
    """Top candidates + worst ones, labelled, to eyeball the scoring."""
    top = sorted(scored, key=lambda r: -r["score"])
    rows = []
    for title, group in (("melhores", top[:n]), ("piores", top[-4:])):
        tiles = []
        for r in sorted(group, key=lambda r: r["t"]):
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.parent / "_dbg.jpg"
            if not save_frame(src, r["t"], tmp):
                continue
            img = cv2.resize(cv2.imread(str(tmp)), (216, 384))
            tmp.unlink(missing_ok=True)
            mark = any(abs(p["t"] - r["t"]) < 1e-6 for p in picks)
            cv2.rectangle(img, (0, 0), (216, 58), (0, 0, 0), -1)
            if mark:
                cv2.rectangle(img, (0, 0), (215, 383), (47, 42, 196), 6)
            cv2.putText(img, f"{fmt_ts(r['t'])}  {r['score']:.2f}", (6, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
            f = r.get("feat") or {}
            pens = " ".join(k.split()[0] for k, v in r.get("parts", {}).items() if v < 0)
            info = f"{r['why']} e{max(f.get('down', 0), f.get('blink', 0) - 0.6 * f.get('smile', 0)):.2f} s{f.get('smile', 0):.2f} {pens}"
            cv2.putText(img, unicodedata.normalize("NFKD", info).encode("ascii", "ignore").decode()[:34], (6, 48), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (180, 220, 255), 1)
            tiles.append(img)
        while len(tiles) % 6:
            tiles.append(np.zeros((384, 216, 3), np.uint8))
        rows += [np.hstack(tiles[i:i + 6]) for i in range(0, len(tiles), 6)]
    if rows:
        cv2.imwrite(str(dst), np.vstack(rows), [cv2.IMWRITE_JPEG_QUALITY, 85])


def thumbs_for_clip(src: Path, out_dir: Path, cid: str, duration: float, debug: Path | None = None) -> list[dict]:
    with _quiet_stderr():
        mp, lm, hands = make_landmarker()
        samples, prev = [], None
        with lm, hands:
            for t, rgb in frames(src):
                m = measure(mp, lm, t, rgb, prev)
                prev = m.pop("small")
                samples.append(m)
            if not samples:
                return []
            duration = duration or samples[-1]["t"]
            idx = {m["t"]: i for i, m in enumerate(samples)}
            for _round in range(6):  # hands only lower scores: stop once every pick was checked
                scored = score_all(samples, duration)
                picks = pick(scored)
                todo = {idx[r["t"]] for r in picks} | {
                    idx[r["t"]] for r in sorted(scored, key=lambda r: -r["score"])[:HAND_TOP]}
                todo |= {j for i in todo for j in (i - 1, i + 1) if 0 <= j < len(samples)}
                todo = [i for i in sorted(todo) if "_jpg" in samples[i]]
                if not any("_jpg" in samples[idx[r["t"]]] for r in picks):
                    break
                for i in todo:
                    check_hands(mp, hands, samples[i])
    for m in samples:
        m.pop("_jpg", None)
        m.pop("_boxes", None)
    scored = score_all(samples, duration) or [
        {"t": duration / 2, "score": 0.0, "why": "meio do corte", "face": None, "parts": {}}]
    picks = sorted(pick(scored), key=lambda r: r["t"])
    cap = out_dir / "capas"
    for old in cap.glob(f"{int(cid):02d}_*.jpg"):
        old.unlink()
    res = []
    for k, r in enumerate(picks, 1):
        rel = f"capas/{int(cid):02d}_{k}.jpg"
        t = refine(src, r)
        if save_frame(src, t, out_dir / rel):
            res.append({"t": round(t, 2), "file": rel, "score": r["score"], "why": r["why"]})
    if debug:
        debug_sheet(src, scored, picks, debug / f"capas_debug_{int(cid):02d}.jpg")
    return res


LOCK = ".thumbs.lock"  # quem está gerando capas desta pasta (render ou galeria): nunca dois ao mesmo tempo


def run_source(out_dir: Path, only: set[str] | None = None, debug: bool = False) -> dict:
    lock = out_dir / LOCK
    lock.write_text(str(os.getpid()), encoding="utf-8")
    try:
        return _run_source(out_dir, only, debug)
    finally:
        lock.unlink(missing_ok=True)


def _run_source(out_dir: Path, only: set[str] | None, debug: bool) -> dict:
    ensure_model()
    results = load_json(out_dir / "results.json") if (out_dir / "results.json").exists() else {}
    tpath = out_dir / "thumbs.json"
    thumbs = load_json(tpath) if tpath.exists() else {}
    dbg = (out_dir.parent.parent / "work" / out_dir.name) if debug else None
    for cid, r in sorted(results.items(), key=lambda kv: int(kv[0])):
        if only and cid not in only:
            continue
        src = out_dir / Path(r.get("file", "")).name
        if not src.exists():
            continue
        thumbs[cid] = thumbs_for_clip(src, out_dir, cid, float(r.get("duration") or 0), dbg)
        print(f"  [capa {cid}] " + ", ".join(f"{fmt_ts(x['t'])} {x['why']} ({x['score']:.2f})" for x in thumbs[cid]), flush=True)
        save_json(tpath, thumbs)  # a galeria mostra as capas corte a corte
    thumbs = {k: v for k, v in thumbs.items() if k in results}  # drop clips that no longer exist
    save_json(tpath, thumbs)
    return thumbs


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("outdir", nargs="?", help="output/<id>")
    ap.add_argument("--only", default=None, help="ids separados por vírgula")
    ap.add_argument("--all", action="store_true", help="todos os vídeos em output/")
    ap.add_argument("--debug", action="store_true", help="salva work/<id>/capas_debug_NN.jpg com os candidatos")
    a = ap.parse_args()
    if a.all:
        dirs = [d for d in OUTPUT.iterdir() if d.is_dir() and not d.name.startswith(".")]
    elif a.outdir:
        dirs = [Path(a.outdir).resolve()]
    else:
        ap.error("informe output/<id> ou --all")
    only = {str(int(x)) for x in a.only.split(",")} if a.only else None
    for d in dirs:
        print(f"[{d.name}]")
        run_source(d, only, a.debug)


if __name__ == "__main__":
    main()
