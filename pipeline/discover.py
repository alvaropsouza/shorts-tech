"""Find trending long-form source videos worth cutting into Shorts.

Usage:
    python pipeline/discover.py                 # uses discover.json at project root
    python pipeline/discover.py --days 7 --top 30
    python pipeline/discover.py --theme tecnologia --theme financas   # só esses temas
    python pipeline/discover.py --query "teclado mecânico" --query "home office"
    python pipeline/discover.py --list-themes

Themes (discover.json "themes"): each one has its own searches and topic filter, so one
config serves several channels/niches. Without --theme, the themes with "on": true run.
Each ranked video carries "themes" (which selected themes it matched); the ranking keeps
the top N per theme so a busy niche doesn't crowd out the others.

How it ranks (no API key, yt-dlp only):
  1. Candidates from YouTube searches (each theme's "queries", recent uploads only) and
     from the latest uploads of monitored channels (config "channels", by theme).
     A theme with "only_channels": true skips the searches: only its hand-picked channels.
  2. Long videos only (>= min_duration): those are what yields cuts.
     Format (discover.json "format": "podcast"): searches get "podcast" appended when the
     query has no podcast word, and a search result only counts if it looks like a podcast
     (title/tags/description/channel: podcast, "cast", episode number, entrevista...).
     Monitored channels are trusted and skip the format check.
  3. Full metadata for each candidate (parallel): exact views, upload time, heatmap...
  4. heat = views per day since upload (lifetime average). vel = views per day *now*,
     measured between this run and an earlier one (work/discover/history.json; without
     history it is estimated from heat), so a video that peaked a week ago and died ranks
     below one that is still climbing. trend = vel / heat (>= 1 climbing, <= 0.25 cooling).
  5. outlier = views / what the channel's typical video has at this age (median of recent
     uploads, skipping the freshest ones, scaled by sqrt(age / 14 d)): a fresh video already
     above the channel's normal is the strongest trend signal there is. Without a usable
     baseline, views / subscribers stands in.
  6. Cuts channels ("Cortes do X", clips...) are dropped: cut the original, not a cut.
     But a cut that is getting views proves demand: its description usually links the full
     episode (or a long video of the source channel shares a title word), and that original
     joins the ranking (up to ORIG_MAX_DAYS old) with a "proven demand" bonus.
     At most per_channel (default 2) videos per channel per theme.
  6b. Wave: a title term (pair of words or one long word, not a stopword nor a word of the
     theme's own searches) showing up on >= 2 different channels at once = a topic riding a
     wave, bonus by number of channels.
  7. Product hint: title/description/tags mention setup, gadget, review...
     (affiliate potential for YouTube Shopping).

Outputs work/discover/<date>.md (ranked table + URLs) and .json.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import re
import statistics
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (BOT_CHECK, BOT_HELP, ROOT, WORK, channel_themes, discover_themes,  # noqa: E402
                    fmt_ts, ydl_auth)

WORKERS = 3          # parallel metadata requests (more = faster, but YouTube blocks sooner)
BOT_LIMIT = 3        # this many "not a bot" refusals → stop hammering and give up


class _Log:
    """yt-dlp logger: stays quiet but notes this request's anti-bot refusal / unavailable error.
    `bot` (class-wide) counts refusals that no fallback could get past."""
    bot = 0

    def __init__(self):
        self.saw_bot = self.saw_unavail = False

    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass

    def error(self, msg):
        if BOT_CHECK in msg:
            self.saw_bot = True
        elif re.search(r"indispon[ií]vel|unavailable|Tente de novo mais tarde|try again later", msg, re.I):
            self.saw_unavail = True


def blocked() -> bool:
    return _Log.bot >= BOT_LIMIT


# Public metadata doesn't need login, and a logged-in session YouTube has flagged answers
# "Vídeo indisponível. Tente de novo mais tarde" for every video. So: anonymous first, the
# cookies only when YouTube asks for login (then cookies first for the rest of the run).
_AUTH = {"prefer_cookies": False}


def _extract(url: str, **extra) -> dict | None:
    has_cookies = bool(ydl_auth())
    order = [True, False] if _AUTH["prefer_cookies"] else [False, True]
    if not has_cookies:
        order = [False]
    for use in order:
        lg = _Log()
        with _ydl(lg, use, **extra) as y:
            r = y.extract_info(url, download=False)
        if r:
            return r
        if not use and not lg.saw_bot:
            return None  # anonymous failed for a real reason (private, removed): cookies won't help
        if not use and lg.saw_bot:
            _AUTH["prefer_cookies"] = True
        if use and not lg.saw_bot and not lg.saw_unavail:
            return None
        if use and lg.saw_unavail and not _AUTH.get("warned"):
            _AUTH["warned"] = True
            log("[cookies] o YouTube recusou a sessão do cookies.txt (\"indisponível\") — "
                "seguindo sem login; exporte cookies novos se a busca pedir login")
    if lg.saw_bot:
        _Log.bot += 1
    return None

CONFIG = ROOT / "discover.json"
OUT_DIR = WORK / "discover"
HISTORY_FILE = OUT_DIR / "history.json"
HISTORY_DAYS = 35           # pontos mais velhos que isso saem do histórico
VEL_MIN_GAP = 2 * 3600      # intervalo mínimo entre duas leituras para medir velocidade
MATURE_DAYS = 14            # idade em que um vídeo "típico" do canal já fez a maior parte das views
MEDIAN_SKIP = 3             # uploads mais novos do canal: ainda não fizeram as views, puxam a mediana p/ baixo
MEDIAN_MIN = 5              # menos que isso de vídeos na base = mediana não confiável

# Canal de cortes (o vídeo já é recorte de outro): a fonte boa é o original.
CUTS_RE = re.compile(r"\b(cortes?|clipes?|clips?|melhores momentos|trechos?)\b", re.I)
CUTS_MAX = 10               # cortes (mais vistos) que vão atrás do original: 1 requisição cada
ORIG_MAX_DAYS = 60          # original achado por um corte pode ser mais velho que a janela da busca
# link para o episódio completo na descrição de um corte
YT_LINK_RE = re.compile(r"(?:youtu\.be/|youtube\.com/(?:watch\?(?:[^\s]*&)?v=|live/|embed/|shorts/))"
                        r"([A-Za-z0-9_-]{11})")

# Onda: palavras que não dizem o assunto (folded, sem acento)
STOP = set("""
a o as os um uma uns umas de do da dos das no na nos nas em ao aos para pra pro por pelo pela
com sem sobre entre ate apos e ou mas nem que se nao sim ja mais menos muito muita muitos tudo
todo toda todos todas nada isso isto esse essa esses essas este esta aquele aquela ele ela eles
elas eu voce voces nos meu minha seu sua seus suas nosso nossa dele dela quem qual quais quando
onde como porque porque pq ser estar ter foi era sao esta estao tem vai vou pode podem sera fez
faz fazer ficar ficou deu dar ver viu vem veio agora hoje ontem nunca sempre ainda depois antes
aqui ali la entao bem mal so tao quanto cada outro outra novo nova grande maior real reais
verdade revela revelou segredo segredos incrivel chocante historia historias caso casos
podcast podcasts episodio ep entrevista convidado convidada completo completa oficial live
ao vivo corte cortes parte react reagindo assista video videos canal mundo vida coisa coisas
atencao urgente alerta cuidado ninguem precisa precisam saber sabe ouvir descubra explica
inedito inedita assustador assustadora absurdo bizarro surreal exclusivo exclusiva
""".split())


def title_terms(title: str) -> dict[str, str]:
    """{folded term: display}: long single words + pairs of neighbouring content words."""
    toks = [(_fold(t), t.lower()) for t in re.findall(r"\w+", title)]
    content = [(f, o) for f, o in toks if f not in STOP and (len(f) >= 3 or f.isdigit())]
    out = {f: o for f, o in content if len(f) >= 5 and not f.isdigit()}
    for (f1, o1), (f2, o2) in zip(content, content[1:]):
        if not (f1.isdigit() and f2.isdigit()):
            out[f"{f1} {f2}"] = f"{o1} {o2}"
    return out


def find_waves(pool: list[dict], skip_words: set[str]) -> dict[str, dict]:
    """Terms on >= 2 channels' recent titles. Too common (> 40% of the pool) = generic."""
    chans: dict[str, set] = {}
    nvid: dict[str, int] = {}
    disp: dict[str, str] = {}
    pre = {w[:6] for w in skip_words if len(w) >= 6}  # espiritual → espirituais, espiritualidade

    def skip(w):
        return w in skip_words or w[:6] in pre
    for v in pool:
        for f, o in title_terms(v["title"]).items():
            if all(skip(w) for w in f.split()):
                continue
            chans.setdefault(f, set()).add(v.get("channel_id") or v["channel"])
            nvid[f] = nvid.get(f, 0) + 1
            disp.setdefault(f, o)
    cap = max(3, 0.4 * len(pool))
    return {f: {"term": disp[f], "channels": len(c)} for f, c in chans.items()
            if len(c) >= 2 and nvid[f] <= cap}


def cut_base(channel: str) -> str:
    """'Cortes do Inteligência [OFICIAL]' → 'inteligencia' (source channel's name, folded)."""
    t = re.sub(r"\[.*?\]|\(.*?\)", " ", _fold(channel))
    t = re.sub(r"\b(cortes?|clipes?|clips?|melhores momentos|trechos?|oficial|official|"
               r"do|da|de|dos|das|podcast)\b", " ", t)
    return " ".join(t.split())


def original_of(cut: dict, long_vids: list[dict]) -> str | None:
    """Full episode a cut came from: the link in its description, else the latest long video
    of the source channel (name minus "Cortes do") uploaded before it sharing a title word."""
    for vid in cut.get("links") or []:
        if vid != cut["id"]:
            return vid
    base = cut_base(cut["channel"])
    if len(base) < 3:
        return None
    words = {f for f in title_terms(cut["title"]) if " " not in f}
    best = None
    for v in long_vids:
        ch = _fold(v["channel"])
        if base not in ch or not v["timestamp"] or v["timestamp"] > (cut["timestamp"] or 0) + 3600:
            continue
        if words & {f for f in title_terms(v["title"]) if " " not in f}:
            if not best or v["timestamp"] > best["timestamp"]:
                best = v
    return best["id"] if best else None

# YouTube search filter params ("sp"): upload date window + type=video.
SP_BY_WINDOW = {1: "EgQIAhAB", 7: "EgQIAxAB", 31: "EgQIBBAB"}

PRODUCT_RE = re.compile(
    r"\b(setup|gadgets?|review|unboxing|teclado|mouse|fones?|headset|microfone|monitor|"
    r"notebook|laptop|celular|smartphone|tablet|c[aâ]mera|webcam|ilumina[cç][aã]o|"
    r"ring ?light|cadeira|mesa|home ?office|perif[eé]ricos?|achadinhos?|shopee|"
    r"mercado livre|produtividade|ferramentas?|kit)\b", re.I)


# Topic filter: generalist channels (big podcasts) post everything; keep only tech.
# Checked against title + tags + start of description (sponsor blurbs come later).
TOPIC_RE = re.compile(
    r"\b(intelig[eê]ncia artificial|tecnologia|tech|programa[cç][aã]o|"
    r"programador(es|a)?|dev(s|eloper)?|desenvolvedor(es|a)?|software|c[oó]digo|"
    r"chatgpt|openai|claude|gemini|llm|rob[oô]s?|automa[cç][aã]o|computador|"
    r"hackers?|ciberseguran[cç]a|startups?|big techs?|nvidia|apple|google|microsoft|"
    r"celular|smartphone|gadgets?|setup|internet|algoritmos?|cloud|"
    # ciência/espaço/energia: público geral curioso por tecnologia (ex.: Sérgio Sacani)
    r"ci[eê]ncia|cientistas?|espa[cç]o|nasa|spacex|astronomia|universo|sat[eé]lites?|foguetes?|"
    r"qu[aâ]ntic[oa]s?|f[ií]sica|carros? el[eé]tricos?|drones?|energia nuclear|apag[aã]o)\b", re.I)
# Conteúdo feito para quem programa: não é excluído, só perde posição no ranking
# (o canal mira tecnologia para o público geral). Peso em discover.json "dev_penalty".
DEV_RE = re.compile(
    r"\b(programa[cç][aã]o|programador(es|a)?|devs?|developers?|desenvolvedor(es|a)?|"
    r"carreira (em|de) (ti|tech|programa[cç][aã]o)|vagas? (de|em) ti|"
    r"javascript|typescript|python|java|react|node(js)?|backend|front-?end|full-?stack|"
    r"c[oó]digo|framework|linguagem de programa[cç][aã]o|git(hub)?|sql|leetcode|bootcamp)\b", re.I)
# "IA"/"AI" only in caps: lowercase "ia"/"ai" are common Portuguese words (eu ia, e aí).
TOPIC_CAPS_RE = re.compile(r"\b(I\.?A\.?s?|AI)\b")


# Formato podcast: conversa longa (o que rende corte). Título/tags/início da descrição/canal.
PODCAST_RE = re.compile(
    r"(podcasts?|\w+(?<!broad)cast\b|\bpod\b|\bep(is[oó]dio)?\.?\s*#?\d+|#\d{2,4}\b|"
    r"\bentrevist(a|as|ado|ada)\b|\bbate[- ]papo\b|\bconvidad[oa]s?\b|\bmesa redonda\b|"
    r"\bconversa (com|sobre)\b|\bresenha\b|\btalk show\b)", re.I)
PODCAST_Q_RE = re.compile(r"(podcast|\w+cast\b|entrevista|bate[- ]papo|mesa redonda|resenha)", re.I)


def is_podcast(text: str) -> bool:
    return bool(PODCAST_RE.search(text))


def format_query(q: str, fmt: str | None) -> str:
    """Search text actually sent to YouTube: with format podcast, "podcast" is appended
    unless the query already names the format."""
    if fmt == "podcast" and not PODCAST_Q_RE.search(q):
        return f"{q} podcast"
    return q


def is_tech(text: str) -> bool:
    return bool(TOPIC_RE.search(text) or TOPIC_CAPS_RE.search(text))


def _fold(text: str) -> str:
    import unicodedata

    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()


def theme_matcher(theme: dict):
    """Topic filter of a theme: built-in tech regex, its keywords (accent-insensitive,
    whole words), or nothing (the searches alone define the theme)."""
    if theme.get("filter") == "tech":
        return is_tech
    kws = [_fold(k) for k in theme.get("keywords", []) if k.strip()]
    if not kws:
        return lambda text: True
    rx = re.compile(r"\b(" + "|".join(re.escape(k) for k in kws) + r")\b")
    return lambda text: bool(rx.search(_fold(text)))


def log(msg: str) -> None:
    print(msg, flush=True)


def _ydl(logger, cookies: bool, **extra):
    import yt_dlp

    return yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True,
                             "ignoreerrors": True, "logger": logger,
                             "sleep_interval_requests": 0.5, **(ydl_auth() if cookies else {}),
                             **extra})


FAILS: list[str] = []  # requests that raised: logged and skipped, the run goes on


def _safe(what: str, fn, *args, default=None):
    """One search/channel/video failing (bad cookies, network blip, yt-dlp bug) must not kill
    the whole run: log it, skip that item, keep the rest."""
    try:
        return fn(*args)
    except Exception as e:
        FAILS.append(explain(e))
        if len(FAILS) <= 5:
            log(f"[aviso] {what}: pulado ({FAILS[-1]})")
        return default


def explain(e: BaseException | str) -> str:
    """Plain-Portuguese reason for an exception (shown in the gallery's task drawer)."""
    s = f"{type(e).__name__}: {e}" if isinstance(e, BaseException) else str(e)
    if "CookieLoadError" in s or "Netscape format" in s:
        return "cookies.txt ilegível — exporte de novo (formato Netscape)"
    if BOT_CHECK in s:
        return "o YouTube pediu login (anti-robô) — salve um cookies.txt novo ou espere algumas horas"
    if re.search(r"getaddrinfo|Name or service not known|NameResolution|No route to host|"
                 r"Network is unreachable|ConnectionError|ConnectionReset|RemoteDisconnected", s, re.I):
        return "sem conexão com o YouTube (internet caiu?)"
    if re.search(r"timed? ?out", s, re.I):
        return "o YouTube demorou demais para responder"
    if re.search(r"HTTP Error 429|Too Many Requests", s):
        return "muitas requisições seguidas (429) — espere um pouco"
    if re.search(r"HTTP Error 5\d\d", s):
        return "o YouTube está com erro no servidor — tente mais tarde"
    if "JSONDecodeError" in s and "discover.json" in s:
        return "discover.json com erro de sintaxe"
    return s.splitlines()[-1][:200] if s.strip() else "erro desconhecido"


# ---------------------------------------------------------------- cache
# Metadata already fetched (views move, so it expires): a search re-run after a failure, or a
# second niche sharing videos, doesn't hit YouTube again for the same video/channel.
CACHE_FILE = OUT_DIR / "cache.json"
DETAILS_TTL = 3 * 3600      # views/dia muda rápido: 3 h
MEDIAN_TTL = 24 * 3600      # mediana do canal muda devagar: 1 dia
_cache: dict = {"details": {}, "medians": {}}


def cache_load() -> None:
    try:
        d = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return
    now = time.time()
    for k, ttl in (("details", DETAILS_TTL), ("medians", MEDIAN_TTL)):
        _cache[k] = {i: e for i, e in (d.get(k) or {}).items()
                     if isinstance(e, dict) and now - e.get("t", 0) < ttl}


def cache_save() -> None:
    try:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CACHE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(_cache, ensure_ascii=False), encoding="utf-8")
        tmp.replace(CACHE_FILE)
    except OSError:
        pass


def cached_details(vid: str) -> dict | None:
    hit = _cache["details"].get(vid)
    if hit:  # _seen = quando essas views foram lidas (velocidade usa o tempo real da leitura)
        return {**hit["v"], "_seen": hit["t"]}
    d = _safe(f"vídeo {vid}", details, vid)
    if d:  # copy: main() adds sets (_themes/_queries) to the returned dict
        t = time.time()
        _cache["details"][vid] = {"t": t, "v": dict(d)}
        d["_seen"] = t
    return d


def cached_median(url: str) -> float | None:
    hit = _cache["medians"].get(url)
    if hit and hit.get("v") == 2:
        return hit["m"]
    ups = _safe(f"canal {url}", channel_uploads, url, 15 + MEDIAN_SKIP, default=None)
    if ups is None:
        return None
    m = baseline(ups)
    if m:
        _cache["medians"][url] = {"t": time.time(), "m": m, "v": 2}
    return m


def baseline(ups: list[dict]) -> float | None:
    """Median views of a channel's recent uploads, without the freshest few (hours-old
    uploads with 20 views drag the median down and inflate every outlier)."""
    views = [u["views"] for u in ups[MEDIAN_SKIP:] if u.get("views")]
    return statistics.median(views) if len(views) >= MEDIAN_MIN else None


# ---------------------------------------------------------------- history (velocity)
def history_load() -> dict[str, list[list[float]]]:
    """{video id: [[unix time, views], ...]}. First run: seeded from the saved rankings."""
    try:
        return json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        pass
    except Exception:
        return {}
    h: dict[str, list[list[float]]] = {}
    for f in sorted(OUT_DIR.glob("20*_*.json")):
        try:
            t = datetime.strptime(f.stem, "%Y-%m-%d_%H%M").timestamp()
            for v in json.loads(f.read_text(encoding="utf-8")):
                if v.get("id") and v.get("views"):
                    h.setdefault(v["id"], []).append([t, v["views"]])
        except Exception:
            continue
    return h


def history_save(h: dict, now: float) -> None:
    keep = {}
    for vid, pts in h.items():
        pts = sorted(p for p in pts if now - p[0] <= HISTORY_DAYS * 86400)[-12:]
        if pts:
            keep[vid] = pts
    try:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        tmp = HISTORY_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(keep, separators=(",", ":")), encoding="utf-8")
        tmp.replace(HISTORY_FILE)
    except OSError:
        pass


def velocity(pts: list[list[float]], seen: float, views: int) -> float | None:
    """Views/day between the latest earlier reading at least VEL_MIN_GAP old and now."""
    prev = [p for p in pts if seen - p[0] >= VEL_MIN_GAP]
    if not prev:
        return None
    t0, v0 = max(prev)
    if views < v0:  # YouTube recontou para baixo: leitura não serve
        return None
    return (views - v0) / ((seen - t0) / 86400)


def _window(days: int) -> int:
    return next(w for w in sorted(SP_BY_WINDOW) if w >= min(days, 31))


# ---------------------------------------------------------------- candidates
def search(query: str, days: int, limit: int) -> list[dict]:
    url = ("https://www.youtube.com/results?search_query=" + urllib.parse.quote(query)
           + "&sp=" + SP_BY_WINDOW[_window(days)])
    r = _extract(url, extract_flat=True, playlistend=limit) or {}
    return [{"id": e["id"], "duration": e.get("duration"), "via": f"busca: {query}",
             "channel": e.get("channel") or "", "views": e.get("view_count") or 0}
            for e in (r.get("entries") or []) if e and e.get("id")]


def channel_uploads(url: str, limit: int) -> list[dict]:
    """Latest uploads (flat). No 'lang' here: view counts parse correctly in English."""
    url = url.rstrip("/")
    if not url.endswith("/videos"):
        url += "/videos"
    r = _extract(url, extract_flat=True, playlistend=limit) or {}
    return [{"id": e["id"], "duration": e.get("duration"), "views": e.get("view_count")}
            for e in (r.get("entries") or []) if e and e.get("id")]


def details(vid: str) -> dict | None:
    """Full metadata in original language (lang=pt avoids auto-translated titles)."""
    if blocked():
        return None
    time.sleep(random.uniform(0.3, 1.2))  # spread requests: a burst is what triggers the bot check
    e = _extract(f"https://www.youtube.com/watch?v={vid}", extractor_args={"youtube": {"lang": ["pt"]}})
    if not e:
        return None
    return {
        "id": vid, "url": f"https://www.youtube.com/watch?v={vid}",
        "title": e.get("title") or "", "channel": e.get("channel") or "",
        "channel_id": e.get("channel_id"), "channel_url": e.get("channel_url"),
        "views": e.get("view_count") or 0, "likes": e.get("like_count") or 0,
        "subs": e.get("channel_follower_count") or 0,
        "comments": e.get("comment_count") or 0,
        "timestamp": e.get("timestamp"), "upload_date": e.get("upload_date"),
        "duration": e.get("duration") or 0, "live": e.get("live_status"),
        "language": e.get("language"), "heatmap": bool(e.get("heatmap")),
        "chapters": len(e.get("chapters") or []),
        "links": _links(e.get("description") or ""),
        "_text": " ".join([e.get("title") or "", (e.get("description") or "")[:1500],
                           " ".join(e.get("tags") or [])]),
        "_topic": " ".join([e.get("title") or "", " ".join(e.get("tags") or []),
                            (e.get("description") or "")[:400]]),
        "_format": " ".join([e.get("title") or "", e.get("channel") or "",
                             " ".join(e.get("tags") or []), (e.get("description") or "")[:600]]),
    }


def _links(desc: str) -> list[str]:
    """Video ids linked in a description; the one next to "completo"/"episódio" first."""
    ids, best = [], []
    for m in YT_LINK_RE.finditer(desc):
        if m.group(1) in ids:
            continue
        ids.append(m.group(1))
        if re.search(r"complet|epis[oó]dio|integra|full", _fold(desc[max(0, m.start() - 80):m.start()])):
            best.append(m.group(1))
    return (best + [i for i in ids if i not in best])[:5]


# ---------------------------------------------------------------- scoring
def score(v: dict, chan_median: float | None, now: float, dev_penalty: float = 0,
          vel: float | None = None) -> dict:
    age_days = max((now - (v["timestamp"] or now)) / 86400, 0.25)
    heat = v["views"] / age_days
    # sem leitura anterior: views ~ idade^0,5 → ritmo atual ≈ metade da média (no 1º dia, a própria média)
    vel_now = vel if vel is not None else heat * (1 if age_days < 1 else 0.5)
    trend = round(vel / heat, 2) if vel is not None and heat else None
    # o típico do canal na mesma idade (base = vídeos maduros, ~MATURE_DAYS)
    expected = chan_median * min(1.0, math.sqrt(age_days / MATURE_DAYS)) if chan_median else None
    outlier = v["views"] / expected if expected else None
    reach = v["views"] / v["subs"] if v.get("subs") else None
    hits = sorted({m.lower() for m in PRODUCT_RE.findall(v["_text"])})
    # rank: log of current speed, boosted by outlier (capped) and a small product bonus
    rank = math.log10(vel_now + 1) * 10
    if outlier:
        rank += 6 * math.log2(min(max(outlier, 0.25), 8))
    elif reach:  # sem base do canal: views ÷ inscritos (~10% dos inscritos = normal)
        rank += 3 * math.log2(min(max(reach / 0.1, 0.25), 8))
    rank += 3 if hits else 0
    rank += 2 if v["heatmap"] else 0
    if v.get("from_cuts"):  # canais de cortes já tirando views dele = demanda provada
        rank += min(4 + len(v["from_cuts"]) - 1, 6)
    if v.get("wave"):  # o mesmo assunto em vários canais ao mesmo tempo
        rank += min(2 * (v["wave"]["channels"] - 1), 6)
    # dev: pelo título/tags (o que define o público), não por menção solta na descrição
    dev = bool(DEV_RE.search(v["_topic"][:400]))
    rank -= dev_penalty if dev else 0
    return {**v, "age_days": round(age_days, 1), "heat": round(heat),
            "vel": round(vel_now), "vel_measured": vel is not None, "trend": trend,
            "outlier": round(outlier, 2) if outlier else None,
            "reach": round(reach, 2) if reach else None,
            "like_rate": round(100 * v["likes"] / v["views"], 1) if v["views"] else 0,
            "product_hits": hits, "dev": dev, "rank": round(rank, 1)}


def _fmt_n(n: float) -> str:
    for div, suf in ((1e6, "mi"), (1e3, "mil")):
        if n >= div:
            return f"{n / div:.1f}".rstrip("0").rstrip(".") + f" {suf}"
    return str(int(n))


# ---------------------------------------------------------------- main
def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(CONFIG))
    ap.add_argument("--days", type=int, help="só vídeos publicados nos últimos N dias")
    ap.add_argument("--top", type=int, help="quantos mostrar no ranking")
    ap.add_argument("--theme", action="append", help="id do tema (pode repetir); padrão: temas com \"on\"")
    ap.add_argument("--query", action="append",
                    help="busca avulsa (pode repetir): substitui as buscas configuradas, filtro do 1º tema")
    ap.add_argument("--no-channels", action="store_true")
    ap.add_argument("--list-themes", action="store_true")
    a = ap.parse_args()

    cfg = json.loads(Path(a.config).read_text(encoding="utf-8"))
    days = a.days or cfg.get("days", 14)
    top = a.top or cfg.get("top", 25)
    min_dur = cfg.get("min_duration", 600)
    per_query = cfg.get("per_query", 15)
    fmt = cfg.get("format")  # "podcast" = só conversas longas; ausente = qualquer vídeo
    all_themes = discover_themes(cfg)
    if a.list_themes:
        for t in all_themes:
            print(f"{t['id']:<20} {'on ' if t['on'] else 'off'} {t['name']}: {len(t['queries'])} buscas")
        return
    if a.theme:
        unknown = set(a.theme) - {t["id"] for t in all_themes}
        if unknown:
            sys.exit(f"tema desconhecido: {', '.join(sorted(unknown))} (veja --list-themes)")
        themes = [t for t in all_themes if t["id"] in a.theme]
    else:
        themes = [t for t in all_themes if t["on"]] or all_themes[:1]
    if not themes:
        sys.exit("nenhum tema configurado em discover.json")
    if a.query:  # busca avulsa: no lugar das buscas configuradas, filtro do 1º tema
        themes = [{**themes[0], "queries": a.query}]
    tids = [t["id"] for t in themes]
    match = {t["id"]: theme_matcher(t) for t in themes}
    log(f"[temas] {', '.join(t['name'] for t in themes)}" + (f" · formato: {fmt}" if fmt else ""))
    # (query, theme id): the same search text under two themes runs once
    queries: dict[str, list[str]] = {}
    for t in themes:
        if t.get("only_channels") and not a.query:  # nicho "só meus canais": sem busca no YouTube
            continue
        for q in t["queries"]:
            queries.setdefault(q, []).append(t["id"])
    all_channels = cfg.get("channels", [])
    # "monitor": false = canal só com permissão anotada (pela galeria), sem varrer uploads
    channels = [] if a.no_channels else [
        {**c, "_themes": [x for x in channel_themes(c, all_themes) if x in tids]}
        for c in all_channels if c.get("monitor", True) and c.get("url") and not c.get("block")]
    channels = [c for c in channels if c["_themes"]]
    for t in themes:
        if t.get("only_channels") and not a.query:
            n = sum(t["id"] in c["_themes"] for c in channels)
            log(f"[fontes] {t['name']}: só os canais escolhidos ({n}), sem buscas")
    if not queries and not channels:
        sys.exit("ERRO: nicho só com os seus canais, mas nenhum canal foi adicionado")
    # lista de bloqueio (galeria → "Bloquear canal"): nunca entram no ranking
    bl_chans = [c for c in all_channels if c.get("block")]
    bl_names = {c.get("name", "").strip().lower() for c in bl_chans if c.get("name")}
    bl_ids = {c.get("channel_id") for c in bl_chans if c.get("channel_id")}
    bl_urls = {c.get("url") for c in bl_chans if c.get("url")}
    perm = {c.get("name", "").strip().lower(): c.get("permission", "?") for c in all_channels}
    t0 = time.time()

    # 1. candidates
    cands: dict[str, dict] = {}
    qfound: dict[str, int] = {}
    for i, (q, qt) in enumerate(queries.items(), 1):
        found = _safe(f"busca '{q}'", search, format_query(q, fmt), days, per_query, default=[])
        qfound[q] = len(found)
        log(f"[busca {i}/{len(queries)}] '{q}': {len(found)} vídeos")
        for c in found:
            cd = cands.setdefault(c["id"], {**c, "themes": set()})
            cd["themes"].update(qt)
            cd.setdefault("queries", set()).add(q)
    medians: dict[str, float] = {}  # channel url/name -> median views of recent uploads
    for i, ch in enumerate(channels, 1):
        ups = _safe(f"canal {ch.get('name', ch['url'])}", channel_uploads, ch["url"],
                    15 + MEDIAN_SKIP, default=[])
        log(f"[canal {i}/{len(channels)}] {ch.get('name', ch['url'])}: {len(ups)} vídeos")
        m = baseline(ups)
        if m:
            medians[ch["url"]] = m
        for u in ups:
            cands.setdefault(u["id"], {**u, "via": f"canal: {ch.get('name', '')}", "themes": set()}
                             )["themes"].update(ch["_themes"])

    if not cands and FAILS:  # tudo falhou: não é "nada em alta", é erro
        raise RuntimeError(FAILS[-1])
    long_ids = [k for k, c in cands.items() if (c.get("duration") or min_dur) >= min_dur]
    log(f"[candidatos] {len(cands)} únicos, {len(long_ids)} longos (≥ {min_dur // 60} min)")

    # 2. full metadata (parallel)
    vids: list[dict] = []
    cache_load()
    hits = sum(1 for i in long_ids if i in _cache["details"])
    if hits:
        log(f"[cache] {hits}/{len(long_ids)} vídeos já consultados nas últimas {DETAILS_TTL // 3600} h")
    with ThreadPoolExecutor(WORKERS) as ex:
        for n, d in enumerate(ex.map(cached_details, long_ids), 1):
            if d:
                d["via"] = cands[d["id"]].get("via", "")
                d["_themes"] = cands[d["id"]]["themes"]
                d["_queries"] = cands[d["id"]].get("queries", set())
                vids.append(d)
            if n % 10 == 0 or n == len(long_ids):
                log(f"[detalhes] {n}/{len(long_ids)}")
    langs = tuple(cfg.get("languages", ["pt"]))
    min_views = cfg.get("min_views", 10000)

    # 2b. cortes em alta → episódio original (a demanda já está provada)
    cut_vids: list[dict] = []
    if cfg.get("skip_cuts_channels", True) and not blocked():
        cut_c = sorted((c for c in cands.values() if CUTS_RE.search(c.get("channel") or "")
                        and (c.get("views") or 0) >= min_views / 2), key=lambda c: -c["views"])[:CUTS_MAX]
        byid = {v["id"]: v for v in vids}
        with ThreadPoolExecutor(WORKERS) as ex:
            cut_vids = [{**d, "_themes": cands[d["id"]]["themes"]} for d in
                        ex.map(lambda c: byid.get(c["id"]) or cached_details(c["id"]), cut_c) if d]
        long_vids = [v for v in vids if v["duration"] >= min_dur and not CUTS_RE.search(v["channel"])]
        origs: dict[str, list[dict]] = {}
        for c in cut_vids:
            o = original_of(c, long_vids)
            if o:
                origs.setdefault(o, []).append(c)
        new = [o for o in origs if o not in byid]
        with ThreadPoolExecutor(WORKERS) as ex:
            for d in ex.map(cached_details, new):
                if d:
                    d["via"] = f"original de: {origs[d['id']][0]['channel']}"
                    d["_themes"], d["_queries"] = set(), set()
                    vids.append(d)
                    byid[d["id"]] = d
        for o, cs in origs.items():
            if o in byid:
                v = byid[o]
                v["from_cuts"] = [{"id": c["id"], "channel": c["channel"], "views": c["views"],
                                   "title": c["title"]} for c in cs]
                for c in cs:  # o corte diz o tema e o assunto (o original pode ser um papo amplo)
                    v["_themes"] = set(v["_themes"]) | set(c["_themes"])
                    v["_queries"] = set(v["_queries"]) | set(cands[c["id"]].get("queries", ()))
                    v["_topic"] += " " + c["_topic"]
        if cut_vids:
            log(f"[cortes] {len(cut_vids)} cortes em alta → {len(origs)} originais "
                f"({len(new)} novos no ranking)")

    cache_save()
    if blocked():
        sys.exit(f"[detalhes] ERRO: {BOT_HELP}")
    now = datetime.now(timezone.utc).timestamp()

    def _age_ok(v):
        return now - v["timestamp"] <= (ORIG_MAX_DAYS if v.get("from_cuts") else days) * 86400
    recent = [v for v in vids
              if v["timestamp"] and _age_ok(v)
              and v["live"] not in ("is_upcoming", "is_live") and v["duration"] >= min_dur]
    recent = [v for v in recent if v["channel"].strip().lower() not in bl_names
              and v.get("channel_id") not in bl_ids and v.get("channel_url") not in bl_urls]
    vids = [v for v in recent
            if (v["language"] or "pt").lower().startswith(langs) and v["views"] >= min_views]
    if fmt == "podcast":  # canal monitorado = escolhido a dedo, não passa pelo filtro de formato
        n0 = len(vids)
        mon = {c.get("name", "").strip().lower() for c in channels}
        vids = [v for v in vids if v["via"].startswith("canal:") or v.get("from_cuts")
                or v["channel"].strip().lower() in mon or is_podcast(v["_format"])]
        log(f"[formato] {n0 - len(vids)} vídeos não parecem podcast → fora")
    if cfg.get("skip_cuts_channels", True):  # canal monitorado = escolhido a dedo, fica
        n0 = len(vids)
        vids = [v for v in vids if v["via"].startswith("canal:") or not CUTS_RE.search(v["channel"])]
        if n0 - len(vids):
            log(f"[cortes] {n0 - len(vids)} vídeos de canais de cortes → fora (a fonte é o original)")
    eligible = vids  # recentes, longos, no idioma, com views: o que o filtro de assunto vai julgar
    for v in vids:  # each theme judges with its own topic filter
        v["themes"] = [t for t in tids if t in v["_themes"] and match[t](v["_topic"])]
    vids = [v for v in vids if v["themes"]]
    log(f"[recentes] {len(recent)} vídeos longos dos últimos {days} dias → "
        f"{len(vids)} em {'/'.join(langs)}, no tema, ≥ {_fmt_n(min_views)} views")

    # 3. channel baselines for channels we don't monitor (top candidates of each theme)
    def _heat(v):
        return v["views"] / max((now - v["timestamp"]) / 86400, .25)
    by_heat = {v["id"]: v for t in tids
               for v in sorted((v for v in vids if t in v["themes"]), key=_heat, reverse=True)[: top * 2]}
    need = {v["channel_url"] for v in by_heat.values() if v["channel_url"]} - set(medians)
    if need:
        log(f"[baseline] média de {len(need)} canais...")
        need = list(need)
        with ThreadPoolExecutor(WORKERS) as ex:
            for url, m in zip(need, ex.map(cached_median, need)):
                if m:
                    medians[url] = m
        cache_save()
    # monitored channels are keyed by their configured url; map by channel name too
    for ch in channels:
        for v in vids:
            if v["channel"].lower() == ch.get("name", "").lower() and ch["url"] in medians:
                medians.setdefault(v["channel_url"], medians[ch["url"]])

    hist = history_load()
    vels = {v["id"]: velocity(hist.get(v["id"], []), v.get("_seen") or now, v["views"]) for v in vids}
    for v in recent:  # todo vídeo lido entra no histórico (o de hoje pode subir amanhã)
        pts = hist.setdefault(v["id"], [])
        seen = v.get("_seen") or now
        if not any(abs(p[0] - seen) < 60 for p in pts):
            pts.append([seen, v["views"]])
    history_save(hist, now)
    nvel = sum(1 for x in vels.values() if x is not None)
    log(f"[velocidade] {nvel}/{len(vids)} vídeos com leitura anterior (views/dia medidas agora)")

    # onda: termos de título em >= 2 canais (longos recentes + cortes em alta, no idioma)
    pool = [v for v in recent + cut_vids if (v["language"] or "pt").lower().startswith(langs)]
    skip = {w for t in themes for q in t["queries"] + t.get("keywords", []) for w in _fold(q).split()}
    waves = find_waves(list({v["id"]: v for v in pool}.values()), skip)
    for v in vids:
        ts = [waves[f] for f in title_terms(v["title"]) if f in waves]
        if ts:
            v["wave"] = max(ts, key=lambda w: (w["channels"], " " in w["term"], len(w["term"])))
    nw = sum(1 for v in vids if v.get("wave"))
    if nw:
        top_w = sorted(waves.values(), key=lambda w: -w["channels"])[:5]
        log(f"[onda] {nw} vídeos em assunto de vários canais: "
            + ", ".join(f"{w['term']} ({w['channels']})" for w in top_w))

    pen = {t["id"]: float(t.get("dev_penalty", 0)) for t in themes}
    scored = [score(v, medians.get(v["channel_url"]), now, max(pen[t] for t in v["themes"]),
                    vels.get(v["id"]))
              for v in vids]
    per_chan = int(cfg.get("per_channel", 2))  # um canal não lota o ranking
    keep: dict[str, dict] = {}  # top N per theme, then one ranking
    for t in tids:
        cnt: dict[str, int] = {}
        n = 0
        for v in sorted((v for v in scored if t in v["themes"]), key=lambda v: v["rank"], reverse=True):
            ck = v.get("channel_id") or v["channel"]
            if n >= top or cnt.get(ck, 0) >= per_chan:
                continue
            cnt[ck] = cnt.get(ck, 0) + 1
            n += 1
            keep[v["id"]] = v
    ranked = sorted(keep.values(), key=lambda v: v["rank"], reverse=True)

    # 4. outputs
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    # rendimento de cada busca: achou → passou no básico → passou no filtro de assunto → no ranking
    def _n(lst, q, topic=False):
        return sum(1 for v in lst if q in v["_queries"]
                   and (not topic or any(t in v["themes"] for t in queries[q])))
    qstats = {q: {"found": qfound.get(q, 0), "eligible": _n(eligible, q),
                  "on_topic": _n(eligible, q, True), "ranked": _n(ranked, q, True),
                  "themes": queries[q]} for q in queries}
    (OUT_DIR / "stats").mkdir(exist_ok=True)
    (OUT_DIR / "stats" / f"{stamp}.json").write_text(json.dumps(qstats, ensure_ascii=False, indent=1),
                                                     encoding="utf-8")
    for v in ranked:
        v.pop("_text", None)
        v.pop("_topic", None)
        v.pop("_format", None)
        v.pop("_themes", None)
        v.pop("_queries", None)
        v.pop("_seen", None)
        v["permission"] = perm.get(v["channel"].strip().lower(), "?")
    (OUT_DIR / f"{stamp}.json").write_text(json.dumps(ranked, ensure_ascii=False, indent=1),
                                           encoding="utf-8")
    md = [f"# Descoberta — {datetime.now():%d/%m/%Y %H:%M}",
          f"Temas: {', '.join(t['name'] for t in themes)}",
          f"Últimos {days} dias · vídeos ≥ {min_dur // 60} min{' · só podcast' if fmt == 'podcast' else ''}"
          f" · {len(vids)} analisados",
          "", "heat = views/dia (média desde a publicação) · agora = views/dia medidas desde a última busca "
          "(~ = estimado) · tendência = agora ÷ heat · outlier = views ÷ típico do canal na mesma idade · "
          "perm = permissão de corte (config)", "",
          "| # | Vídeo | Canal | Tema | Idade | Views | Heat/dia | Agora/dia | Tendência | Outlier | Onda | Cortes | Likes% | Duração | Produto | Heatmap | Perm |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    tname = {t["id"]: t["name"] for t in themes}
    for i, v in enumerate(ranked, 1):
        title = v["title"].replace("|", "/").replace("[", "(").replace("]", ")")[:70]
        chan = v["channel"].replace("|", "/").strip()
        md.append(f"| {i} | [{title}]({v['url']}) | {chan} | "
                  f"{', '.join(tname[t] for t in v['themes'])} | {v['age_days']}d | "
                  f"{_fmt_n(v['views'])} | {_fmt_n(v['heat'])} | {'' if v['vel_measured'] else '~'}{_fmt_n(v['vel'])} | "
                  f"{v['trend'] if v['trend'] is not None else '-'} | {v['outlier'] or '-'} | "
                  f"{(v['wave']['term'] + ' (' + str(v['wave']['channels']) + ')') if v.get('wave') else '-'} | "
                  f"{len(v.get('from_cuts') or []) or '-'} | "
                  f"{v['like_rate']} | {fmt_ts(v['duration'])} | "
                  f"{', '.join(v['product_hits'][:3]) or '-'} | {'sim' if v['heatmap'] else '-'} | "
                  f"{v['permission']} |")
    md += ["", "## Buscas", "achou = resultados da busca · básico = recentes, longos, no idioma, com views"
           + (", formato podcast" if fmt == "podcast" else "") + " · "
           "filtro tirou = barrados pelo filtro de assunto", "",
           "| Busca | Achou | Básico | Filtro tirou | No ranking |", "|---|---|---|---|---|"]
    for q, st in qstats.items():
        md.append(f"| {q} | {st['found']} | {st['eligible']} | {st['eligible'] - st['on_topic']} | {st['ranked']} |")
    out = OUT_DIR / f"{stamp}.md"
    out.write_text("\n".join(md) + "\n", encoding="utf-8")
    if FAILS:
        log(f"[aviso] {len(FAILS)} consulta(s) falharam e foram puladas")
    log(f"\nPRONTO em {time.time() - t0:.0f}s: {out}")


if __name__ == "__main__":
    try:
        main()
    except (SystemExit, KeyboardInterrupt):
        raise
    except BaseException as e:  # traceback for the log, then one plain line the gallery shows
        import traceback
        traceback.print_exc()
        log(f"ERRO: {str(e) if type(e) is RuntimeError else explain(e)}")
        sys.exit(1)
