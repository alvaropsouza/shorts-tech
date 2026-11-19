"""Local gallery to review rendered Shorts: watch, copy title/description/hashtags,
see suggested products, mark as published.

Usage:
    python pipeline/gallery.py            # http://localhost:8765 (opens the browser)
    python pipeline/gallery.py --port 9000 --no-open

Reads output/<id>/results.json + work/<id>/clips.json + work/<id>/info.json on every
request, so freshly rendered clips show up on reload. "Publicado" flags are saved in
output/<id>/published.json. Serves only files inside output/ (localhost only).
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import sys
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import OUTPUT, WORK  # noqa: E402


def _load(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def collect() -> list[dict]:
    sources = []
    for out_dir in sorted(OUTPUT.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if not out_dir.is_dir():
            continue
        vid = out_dir.name
        results = _load(out_dir / "results.json", {})
        clips = {str(c["id"]): c for c in _load(WORK / vid / "clips.json", {}).get("clips", [])}
        info = _load(WORK / vid / "info.json", {})
        published = _load(out_dir / "published.json", {})
        items = []
        for cid, r in sorted(results.items(), key=lambda kv: int(kv[0])):
            f = out_dir / Path(r.get("file", "")).name
            if not f.exists():
                continue
            c = clips.get(cid, {})
            items.append({
                "id": int(cid), "file": f.name,
                "url": f"/video/{quote(vid)}/{quote(f.name)}",
                "duration": r.get("duration"), "title": c.get("title", f.stem),
                "description": c.get("description", ""), "hashtags": c.get("hashtags", []),
                "score": c.get("score"), "kind": c.get("kind", "conteudo"),
                "why": c.get("why", ""), "products": c.get("products", []),
                "music": c.get("music"), "published": bool(published.get(cid)),
                "mtime": f.stat().st_mtime,
            })
        if items:
            sources.append({"id": vid, "title": info.get("title") or vid,
                            "channel": info.get("channel") or "",
                            "url": info.get("webpage_url") or f"https://www.youtube.com/watch?v={vid}",
                            "clips": items})
    return sources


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

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/":
            return self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
        if path == "/api/shorts":
            body = json.dumps(collect(), ensure_ascii=False).encode("utf-8")
            return self._send(200, body, "application/json; charset=utf-8")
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
            except (ConnectionResetError, BrokenPipeError):
                pass  # browser cancelled (normal while seeking)

    def do_POST(self):
        if urlparse(self.path).path != "/api/published":
            return self._send(404, b"not found", "text/plain")
        try:
            data = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            out_dir = (OUTPUT / str(data["source"])).resolve()
            if out_dir.parent != OUTPUT.resolve() or not out_dir.is_dir():
                raise ValueError("source inválido")
            p = out_dir / "published.json"
            flags = _load(p, {})
            flags[str(int(data["clip"]))] = bool(data["value"])
            p.write_text(json.dumps(flags, indent=1), encoding="utf-8")
            self._send(200, b'{"ok":true}', "application/json")
        except (ValueError, KeyError, TypeError) as e:
            self._send(400, json.dumps({"error": str(e)}).encode(), "application/json")


PAGE = r"""<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Shorts — Galeria</title>
<style>
:root{--bg:#0f1115;--card:#171a21;--line:#262b36;--fg:#e8eaf0;--mut:#9aa3b2;--acc:#f5c518;--ok:#3ecf8e;--tag:#232836}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,Segoe UI,Roboto,sans-serif}
header{position:sticky;top:0;z-index:5;background:rgba(15,17,21,.92);backdrop-filter:blur(8px);border-bottom:1px solid var(--line);padding:12px 20px;display:flex;gap:14px;align-items:center;flex-wrap:wrap}
h1{font-size:18px;margin:0 8px 0 0}input[type=search]{flex:1;min-width:180px;max-width:360px;background:var(--card);border:1px solid var(--line);color:var(--fg);border-radius:8px;padding:8px 10px}
label.t{color:var(--mut);display:flex;gap:6px;align-items:center;cursor:pointer}
main{padding:20px;max-width:1500px;margin:0 auto}
.src{margin:8px 0 28px}.src h2{font-size:16px;margin:0 0 2px}.src .meta{color:var(--mut);font-size:13px;margin-bottom:12px}.src a{color:var(--mut)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(330px,1fr));gap:16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;overflow:hidden;display:flex;flex-direction:column}
.card.pub{opacity:.55}
video{width:100%;aspect-ratio:9/16;max-height:560px;background:#000;display:block}
.body{padding:12px 14px 14px;display:flex;flex-direction:column;gap:8px}
.title{font-weight:650;font-size:15.5px}
.chips{display:flex;gap:6px;flex-wrap:wrap}.chip{background:var(--tag);color:var(--mut);border-radius:99px;padding:2px 9px;font-size:12px}
.chip.prod{color:#111;background:var(--acc)}.chip.cont{color:#cfe3ff;background:#1d3557}
.desc{white-space:pre-wrap;color:#cfd4de;font-size:13.5px;max-height:7.5em;overflow:auto;border-left:2px solid var(--line);padding-left:8px}
.tags{color:#8ab4ff;font-size:13px}
.btns{display:flex;gap:6px;flex-wrap:wrap}
button{background:var(--tag);color:var(--fg);border:1px solid var(--line);border-radius:8px;padding:7px 10px;cursor:pointer;font-size:13px}
button:hover{border-color:#3a4252}button.main{background:var(--acc);color:#111;border-color:var(--acc);font-weight:600}
button.done{background:var(--ok);color:#06210f;border-color:var(--ok)}
details{color:var(--mut);font-size:13px}summary{cursor:pointer}
.prods{display:flex;flex-direction:column;gap:6px;margin-top:2px}.prod{background:var(--tag);border-radius:8px;padding:7px 9px;font-size:13px}
.prod a{color:var(--acc);margin-right:10px}.prod .w{color:var(--mut);font-size:12px}
.pubrow{display:flex;justify-content:space-between;align-items:center;border-top:1px solid var(--line);padding-top:8px;color:var(--mut);font-size:13px}
.empty{color:var(--mut);padding:40px;text-align:center}
#toast{position:fixed;bottom:20px;left:50%;transform:translateX(-50%);background:var(--ok);color:#06210f;padding:8px 16px;border-radius:99px;font-weight:600;opacity:0;transition:.2s;pointer-events:none}
#toast.on{opacity:1}
@media (max-width:420px){main{padding:12px}.grid{grid-template-columns:1fr}}
</style></head><body>
<header><h1>🎬 Shorts</h1>
<input type="search" id="q" placeholder="Buscar título, descrição, hashtag…">
<label class="t"><input type="checkbox" id="hidePub"> esconder publicados</label>
<button id="reload">↻ Atualizar</button></header>
<main id="app"><div class="empty">Carregando…</div></main>
<div id="toast"></div>
<script>
const $=s=>document.querySelector(s);let DATA=[];
const fmt=s=>{s=Math.round(s||0);return `${Math.floor(s/60)}:${String(s%60).padStart(2,'0')}`};
function toast(t){const e=$('#toast');e.textContent=t;e.classList.add('on');clearTimeout(e._t);e._t=setTimeout(()=>e.classList.remove('on'),1400)}
async function copy(text,what){
  try{await navigator.clipboard.writeText(text)}catch{const a=document.createElement('textarea');a.value=text;document.body.appendChild(a);a.select();document.execCommand('copy');a.remove()}
  toast(`${what} ✓`)}
const fullDesc=c=>c.description+(c.hashtags.length?'\n\n'+c.hashtags.join(' '):'');
const shopee=q=>'https://shopee.com.br/search?keyword='+encodeURIComponent(q);
const ml=q=>'https://lista.mercadolivre.com.br/'+encodeURIComponent(q.trim().replace(/\s+/g,'-'));
const esc=s=>String(s??'').replace(/[&<>"]/g,m=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[m]));
async function load(){DATA=await (await fetch('/api/shorts')).json();render()}
async function setPub(src,c,v){c.published=v;await fetch('/api/published',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({source:src.id,clip:c.id,value:v})});render();toast(v?'Marcado como publicado':'Desmarcado')}
function render(){
  const q=$('#q').value.toLowerCase(),hide=$('#hidePub').checked,app=$('#app');app.innerHTML='';let n=0;
  for(const s of DATA){
    const cl=s.clips.filter(c=>(!hide||!c.published)&&(!q||(c.title+' '+c.description+' '+c.hashtags.join(' ')).toLowerCase().includes(q)));
    if(!cl.length)continue;n+=cl.length;
    const sec=document.createElement('section');sec.className='src';
    sec.innerHTML=`<h2>${esc(s.title)}</h2><div class="meta">${esc(s.channel)} · ${s.clips.length} cortes · <a href="${esc(s.url)}" target="_blank">vídeo original ↗</a></div>`;
    const g=document.createElement('div');g.className='grid';sec.appendChild(g);
    for(const c of cl){
      const d=document.createElement('div');d.className='card'+(c.published?' pub':'');
      const prods=(c.products||[]).map(p=>`<div class="prod"><b>${esc(p.name)}</b><br><a href="${shopee(p.search||p.name)}" target="_blank">Shopee ↗</a><a href="${ml(p.search||p.name)}" target="_blank">Mercado Livre ↗</a><button data-a="term" data-t="${esc(p.search||p.name)}">copiar termo</button><div class="w">${esc(p.why||'')}</div></div>`).join('');
      d.innerHTML=`<video src="${c.url}#t=0.1" controls preload="metadata" playsinline></video>
      <div class="body">
        <div class="title">${String(c.id).padStart(2,'0')}. ${esc(c.title)}</div>
        <div class="chips"><span class="chip">${fmt(c.duration)}</span>${c.score?`<span class="chip">score ${c.score}</span>`:''}<span class="chip ${c.kind==='produto'?'prod':'cont'}">${esc(c.kind)}</span>${c.music?`<span class="chip">♪ ${esc(c.music.replace(/_/g,' '))}</span>`:''}</div>
        <div class="desc">${esc(c.description)}</div>
        <div class="tags">${esc(c.hashtags.join(' '))}</div>
        <div class="btns">
          <button class="main" data-a="title">Copiar título</button>
          <button class="main" data-a="desc">Copiar descrição</button>
          <button data-a="tags">Hashtags</button>
          <button data-a="all">Tudo</button>
          <a href="${c.url}" download="${esc(c.file)}"><button>⬇ Baixar</button></a>
        </div>
        ${prods?`<details open><summary>Produtos para marcar (${c.products.length})</summary><div class="prods">${prods}</div></details>`:''}
        ${c.why?`<details><summary>Por que esse corte</summary>${esc(c.why)}</details>`:''}
        <div class="pubrow"><span>${c.published?'✅ publicado':'não publicado'}</span><button class="${c.published?'done':''}" data-a="pub">${c.published?'Desmarcar':'Marcar publicado'}</button></div>
      </div>`;
      d.addEventListener('click',e=>{const b=e.target.closest('button');if(!b)return;const a=b.dataset.a;
        if(a==='title')copy(c.title,'Título copiado');
        else if(a==='desc')copy(fullDesc(c),'Descrição copiada');
        else if(a==='tags')copy(c.hashtags.join(' '),'Hashtags copiadas');
        else if(a==='all')copy(`${c.title}\n\n${fullDesc(c)}`,'Título e descrição copiados');
        else if(a==='term')copy(b.dataset.t,'Termo de busca copiado');
        else if(a==='pub')setPub(s,c,!c.published)});
      g.appendChild(d)}
    app.appendChild(sec)}
  if(!n)app.innerHTML='<div class="empty">Nenhum Short encontrado.</div>'}
$('#q').addEventListener('input',render);$('#hidePub').addEventListener('change',render);$('#reload').addEventListener('click',load);
load();
</script></body></html>"""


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
