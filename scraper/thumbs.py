"""Miniaturas propias: la foto principal de cada figura se baja una vez, se achica a 400 px y se guarda en AVIF y WebP
junto a una vista previa ThumbHash. Se publican con el sitio (docs/t/), así las tarjetas no dependen de los servidores
de cada tienda.

- thumbs/<ab>/<clave>.avif y .webp: se guardan en la rama "datos" entre corridas.
- cache/thumbs.json: {url de la imagen: {"k": clave, "h": thumbhash, "d": fecha, "u": último uso, "f": fallas, "t": último intento}}
- Cada corrida trabaja con un tope de tiempo y sigue en la siguiente; lo que falla se reintenta cada pocos días.
"""
import hashlib
import io
import json
import os
import threading
import time
import urllib.robotparser
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlparse, urlencode, parse_qsl, urlunparse

import requests
from PIL import Image

from .http import USER_AGENT
from .thumbhash import image_to_thumbhash

ROOT = Path(__file__).resolve().parent.parent
THUMBS = Path(os.environ.get("FIGURATODO_THUMBS", ROOT / "thumbs"))
INDEX = ROOT / "cache" / "thumbs.json"
SIZE = 400
MAX_BYTES = 15 * 1024 * 1024
RETRY_DAYS = 3          # una imagen que falló se vuelve a intentar después de estos días
MAX_FAILS = 6           # ...hasta este número de fallas seguidas
FORGET_DAYS = 30        # miniaturas que ninguna figura usa hace este tiempo se borran
PER_HOST = 3            # descargas simultáneas por tienda (para no cargarles el servidor)

Image.MAX_IMAGE_PIXELS = 60_000_000


def key_of(url):
    return hashlib.sha1(url.encode()).hexdigest()[:14]


def path_of(key, ext):
    return THUMBS / key[:2] / f"{key}.{ext}"


def source_url(url):
    """Pide a Shopify una versión ya achicada (la original puede pesar varios MB)."""
    u = urlparse(url)
    if u.hostname == "cdn.shopify.com" or "/cdn/shop/" in u.path:
        q = [(k, v) for k, v in parse_qsl(u.query) if k != "width"] + [("width", "800")]
        return urlunparse(u._replace(query=urlencode(q)))
    return url


_robots, _robots_lock = {}, threading.Lock()


def allowed(url):
    """Respeta el robots.txt de cada sitio, igual que el lector de precios."""
    u = urlparse(url)
    base = f"{u.scheme}://{u.netloc}"
    with _robots_lock:
        rp = _robots.get(base)
        if rp is None:
            rp = urllib.robotparser.RobotFileParser()
            try:
                r = requests.get(base + "/robots.txt", timeout=10, headers={"User-Agent": USER_AGENT})
                rp.parse(r.text.splitlines() if r.ok else [])
            except requests.RequestException:
                rp.parse([])
            _robots[base] = rp
    return rp.can_fetch(USER_AGENT, url)


def make_one(url, session):
    if not allowed(url):
        raise PermissionError("robots.txt")
    r = session.get(source_url(url), timeout=25, stream=True, headers={"Accept": "image/avif,image/webp,image/*"})
    r.raise_for_status()
    data = r.raw.read(MAX_BYTES + 1, decode_content=True)
    if len(data) > MAX_BYTES:
        raise ValueError("imagen demasiado grande")
    im = Image.open(io.BytesIO(data))
    im.seek(0)          # GIF/WebP animados: el primer cuadro
    im.load()
    transparent = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
    im = im.convert("RGBA" if transparent else "RGB")
    im.thumbnail((SIZE, SIZE), Image.LANCZOS)
    key = key_of(url)
    p_avif, p_webp = path_of(key, "avif"), path_of(key, "webp")
    p_avif.parent.mkdir(parents=True, exist_ok=True)
    im.save(p_webp, "WEBP", quality=74, method=5)
    im.save(p_avif, "AVIF", quality=55, speed=6)
    return key, image_to_thumbhash(im)


def make_thumbs(products, budget_s):
    """Crea las miniaturas que falten (con tope de tiempo) y deja p["tb"] / p["th"] en cada figura que ya tenga."""
    index = {}
    try:
        index = json.loads(INDEX.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    today = date.today().isoformat()
    retry_before = (date.today() - timedelta(days=RETRY_DAYS)).isoformat()

    wanted = []
    for p in products:                  # el orden de la lista: primero lo que se ve primero en el sitio
        u = p.get("image")
        if u and u not in wanted:
            wanted.append(u)
    wset = set(wanted)
    for u in wanted:
        index.setdefault(u, {})["u"] = today

    def pending(u):
        e = index[u]
        if e.get("k") and path_of(e["k"], "webp").exists() and path_of(e["k"], "avif").exists():
            return False
        return e.get("f", 0) < MAX_FAILS and e.get("t", "") <= retry_before if e.get("f") else True

    todo = [u for u in wanted if pending(u)]
    done = errors = 0
    if todo and budget_s > 0:
        t_end = time.time() + budget_s
        host_lock = defaultdict(lambda: threading.Semaphore(PER_HOST))
        local = threading.local()

        def work(u):
            if time.time() > t_end:
                return u, None, "tiempo"
            s = getattr(local, "s", None)
            if s is None:
                s = local.s = requests.Session()
                s.headers["User-Agent"] = USER_AGENT
            with host_lock[urlparse(u).hostname]:
                if time.time() > t_end:
                    return u, None, "tiempo"
                try:
                    return u, make_one(u, s), None
                except Exception as e:      # una imagen rota no corta el resto
                    return u, None, type(e).__name__

        with ThreadPoolExecutor(max_workers=12) as ex:
            for f in as_completed([ex.submit(work, u) for u in todo]):
                u, res, err = f.result()
                e = index[u]
                if res:
                    e.update(k=res[0], h=res[1], d=today)
                    e.pop("f", None)
                    e.pop("t", None)
                    done += 1
                elif err != "tiempo":
                    e["f"] = e.get("f", 0) + 1
                    e["t"] = today
                    errors += 1

    # miniaturas que ya nadie usa
    forget = (date.today() - timedelta(days=FORGET_DAYS)).isoformat()
    for u in [u for u, e in index.items() if u not in wset and e.get("u", "") < forget]:
        k = index.pop(u).get("k")
        if k:
            for ext in ("avif", "webp"):
                path_of(k, ext).unlink(missing_ok=True)

    have = 0
    for p in products:
        e = index.get(p.get("image") or "", {})
        if e.get("k") and e.get("h"):
            p["tb"], p["th"] = e["k"], e["h"]
            have += 1
    INDEX.parent.mkdir(exist_ok=True)
    INDEX.write_text(json.dumps(index, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    left = sum(1 for u in wanted if pending(u))
    print(f"miniaturas: {done} nuevas, {errors} fallaron, {have}/{len(products)} figuras con miniatura, {left} pendientes",
          flush=True)
