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
Serves only files inside output/ (localhost only).
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import shutil
import sys
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import OUTPUT, ROOT, WORK  # noqa: E402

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
    return {c.get("name", "").lower(): c.get("permission", "?") for c in cfg.get("channels", [])}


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
            "permission": perm.get(channel.lower(), "?"),
            "output_bytes": _size(out_dir),
            "work_bytes": _size(work) if work.is_dir() else 0,
            "clips": items,
        })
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


POST_ROUTES = {
    "/api/status": lambda d: set_status(d["source"], d["clip"], d["status"]),
    "/api/kind": lambda d: set_kind(d["source"], d["clip"], d["kind"]),
    "/api/delete": lambda d: delete(d["source"], d.get("clip")),
    "/api/restore": lambda d: restore(d["item"]),
    "/api/trash/empty": lambda d: trash_empty(),
    "/api/delete-work": lambda d: delete_work(d["source"]),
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
