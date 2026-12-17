"""Local machine-translation server for Hachimi's auto translator.

Hachimi Edge sends story lines that UmaTL has not translated yet to a
Sugoi-compatible server: POST / with {"message": "translate sentences",
"content": [...]} and expects a bare JSON array of strings back. This server
answers that with DeepL (when an API key is set) or MyMemory (free, small daily
quota), and keeps every result in a cache so a line is only translated once.

Settings: %APPDATA%\\UmaPS\\mt.json
    {"engine": "auto" | "deepl" | "mymemory",
     "deepl_key": "",            # DeepL API key (Free keys end in ":fx")
     "mymemory_email": ""}       # raises MyMemory's quota from 5k to 50k chars/day
Extra name glossary: %APPDATA%\\UmaPS\\mt_glossary.json  {"日本語": "English"}
Cache: %APPDATA%\\UmaPS\\mt_cache.sqlite3
Log:   %APPDATA%\\UmaPS\\mt_server.log
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests

PORT = 14366
HOME = Path(os.environ.get("APPDATA", Path.home())) / "UmaPS"
CONFIG = HOME / "mt.json"
GLOSSARY = HOME / "mt_glossary.json"
CACHE = HOME / "mt_cache.sqlite3"
LOG = HOME / "mt_server.log"

GAME = Path(r"C:\Program Files (x86)\Steam\steamapps\common\UmamusumePrettyDerby_Jpn")
MASTER = GAME / "UmamusumePrettyDerby_Jpn_Data" / "Persistent" / "master" / "master.mdb"
UMATL_TEXT = GAME / "hachimi" / "localized_data_1" / "text_data_dict.json"

# Names UmaTL has no English for yet (new characters).
DEFAULT_GLOSSARY = {
    "サムソンビッグ": "Samson Big",
}

HOME.mkdir(parents=True, exist_ok=True)
logging.basicConfig(filename=LOG, level=logging.INFO, encoding="utf-8",
                    format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("mt")


# ------------------------------------------------------------------ settings
def settings() -> dict:
    try:
        cfg = json.loads(CONFIG.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        cfg = {}
    if not CONFIG.exists():
        CONFIG.write_text(json.dumps({"engine": "auto", "deepl_key": "", "mymemory_email": ""},
                                     indent=2), encoding="utf-8")
    return cfg


def engine_name(cfg: dict) -> str:
    engine = (cfg.get("engine") or "auto").lower()
    if engine == "auto":
        return "deepl" if cfg.get("deepl_key") else "mymemory"
    return engine


# ------------------------------------------------------------------ glossary
def build_glossary() -> list[tuple[str, str]]:
    """Japanese character names -> UmaTL's English names, longest first, so a
    name is never translated literally (キセキ is "miracle" to a translator)."""
    names: dict[str, str] = {}
    try:
        en = json.loads(UMATL_TEXT.read_text(encoding="utf-8"))
        db = sqlite3.connect(f"file:{MASTER}?mode=ro", uri=True)
        for cat in (6, 170):
            for idx, jp in db.execute("SELECT [index], text FROM text_data WHERE category=?", (cat,)):
                name = (en.get(str(cat)) or {}).get(str(idx))
                if jp and name and len(jp) >= 2:
                    names.setdefault(jp, name)
        db.close()
    except Exception as ex:  # the server still works without the glossary
        log.warning("glossary from game data failed: %s", ex)
    names.update(DEFAULT_GLOSSARY)
    try:
        names.update(json.loads(GLOSSARY.read_text(encoding="utf-8-sig")))
    except (OSError, ValueError):
        if not GLOSSARY.exists():
            GLOSSARY.write_text(json.dumps(DEFAULT_GLOSSARY, ensure_ascii=False, indent=2),
                                encoding="utf-8")
    return sorted(names.items(), key=lambda kv: len(kv[0]), reverse=True)


GLOSS = build_glossary()
NAMES = dict(GLOSS)
TAG = re.compile(r"<[^<>]+>")
_NAME_MARK = re.compile("\x00(\\d+)\x01")
_TAG_MARK = re.compile("\x02(\\d+)\x03")


def name_only(text: str) -> str | None:
    """A line that is just a name (the speaker box) never reaches the
    translator: it would read a horse's name as words."""
    return NAMES.get(text.strip().strip("「」『』"))


def prepare(text: str, xml: bool) -> tuple[str, list[str]]:
    """Join the game's manual line breaks, lock names and park rich-text tags.

    Names are taken out of the translator's hands: with DeepL they travel
    inside <keep>..</keep>, an ignore_tag it must copy verbatim; with an
    engine that has no such switch they go in already in English."""
    tags: list[str] = []

    def park(m):
        tags.append(m.group(0))
        return f"\x02{len(tags) - 1}\x03"

    out = TAG.sub(park, text).replace("\r", "").replace("\n", "")
    used: list[str] = []
    for jp, en in GLOSS:
        if jp in out:
            used.append(en)
            out = out.replace(jp, f"\x00{len(used) - 1}\x01")
    if xml:
        out = out.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        out = _NAME_MARK.sub(lambda m: f"<keep>{used[int(m.group(1))]}</keep>", out)
        out = _TAG_MARK.sub(lambda m: f'<t i="{m.group(1)}"/>', out)
    else:
        out = _NAME_MARK.sub(lambda m: f" {used[int(m.group(1))]} ", out)
        out = _TAG_MARK.sub(lambda m: f"[{m.group(1)}]", out)
    return re.sub(r" {2,}", " ", out).strip(), tags


def finish(text: str, tags: list[str], xml: bool) -> str:
    if xml:
        text = re.sub(r"</?keep>", "", text)
        text = re.sub(r'<t i="(\d+)"\s*/>', lambda m: tags[int(m.group(1))], text)
        text = (text.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"')
                .replace("&apos;", "'").replace("&amp;", "&"))
    else:
        for i, tag in enumerate(tags):
            text = text.replace(f"[{i}]", tag)
    return re.sub(r" {2,}", " ", text).strip()


# --------------------------------------------------------------------- cache
_db_lock = threading.Lock()
_db = sqlite3.connect(CACHE, check_same_thread=False)
_db.execute("CREATE TABLE IF NOT EXISTS mt (src TEXT PRIMARY KEY, dst TEXT, engine TEXT, ts INTEGER)")
_db.commit()


def cached(src: str, engine: str) -> str | None:
    """DeepL redoes lines a weaker engine translated before the key was set."""
    with _db_lock:
        row = _db.execute("SELECT dst, engine FROM mt WHERE src=?", (src,)).fetchone()
    if not row or (engine == "deepl" and row[1] != "deepl"):
        return None
    return row[0]


def remember(pairs: list[tuple[str, str]], engine: str) -> None:
    now = int(time.time())
    with _db_lock:
        _db.executemany("INSERT OR REPLACE INTO mt VALUES (?,?,?,?)",
                        [(s, d, engine, now) for s, d in pairs])
        _db.commit()


# ------------------------------------------------------------------- engines
_http = requests.Session()


def deepl(texts: list[str], cfg: dict) -> list[str]:
    key = cfg.get("deepl_key") or ""
    host = "api-free.deepl.com" if key.endswith(":fx") else "api.deepl.com"
    r = _http.post(f"https://{host}/v2/translate", timeout=30,
                   headers={"Authorization": f"DeepL-Auth-Key {key}"},
                   data=[("text", t) for t in texts] + [("source_lang", "JA"),
                                                        ("target_lang", "EN-US"),
                                                        ("tag_handling", "xml"),
                                                        ("ignore_tags", "keep")])
    r.raise_for_status()
    return [t["text"] for t in r.json()["translations"]]


def mymemory_one(text: str, cfg: dict) -> str:
    params = {"q": text, "langpair": "ja|en"}
    if cfg.get("mymemory_email"):
        params["de"] = cfg["mymemory_email"]
    r = _http.get("https://api.mymemory.translated.net/get", params=params, timeout=30)
    r.raise_for_status()
    body = r.json()
    if body.get("quotaFinished") or int(body.get("responseStatus") or 0) != 200:
        raise RuntimeError(f"MyMemory: {body.get('responseDetails') or 'quota finished'}")
    return body["responseData"]["translatedText"]


_pool = ThreadPoolExecutor(max_workers=4)


def translate(texts: list[str]) -> list[str]:
    cfg = settings()
    engine = engine_name(cfg)
    out: list[str | None] = [name_only(t) or cached(t, engine) for t in texts]
    todo = [i for i, v in enumerate(out) if v is None]
    if not todo:
        return out  # type: ignore[return-value]
    xml = engine == "deepl"
    prepared = [prepare(texts[i], xml) for i in todo]
    sources = [p[0] for p in prepared]
    try:
        if engine == "deepl":
            done = []
            for k in range(0, len(sources), 50):
                done += deepl(sources[k:k + 50], cfg)
        else:
            done = list(_pool.map(lambda s: mymemory_one(s, cfg), sources))
    except Exception as ex:
        log.warning("%s failed for %d line(s): %s", engine, len(todo), ex)
        # Show the Japanese rather than nothing; nothing is cached, so the
        # line is retried the next time the game asks.
        return [v if v is not None else texts[i] for i, v in enumerate(out)]
    pairs = []
    for i, (_, tags), dst in zip(todo, prepared, done):
        out[i] = finish(dst, tags, xml)
        pairs.append((texts[i], out[i]))
    remember(pairs, engine)
    log.info("%s translated %d new line(s), %d from cache", engine, len(todo),
             len(texts) - len(todo))
    return out  # type: ignore[return-value]


# -------------------------------------------------------------------- server
class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body) -> None:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        cfg = settings()
        with _db_lock:
            n = _db.execute("SELECT COUNT(*) FROM mt").fetchone()[0]
        self._send(200, {"ok": True, "engine": engine_name(cfg), "cached_lines": n,
                         "glossary_names": len(GLOSS)})

    def do_POST(self):
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            content = body.get("content")
            if isinstance(content, str):
                content = [content]
            if body.get("message") != "translate sentences" or not isinstance(content, list):
                return self._send(400, {"error": "expected {message: 'translate sentences', content: [...]}"})
            self._send(200, translate([str(c) for c in content]))
        except Exception as ex:
            log.exception("request failed")
            self._send(500, {"error": str(ex)})

    def log_message(self, fmt, *args):
        pass


def main() -> None:
    settings()
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        log.info("port %d already in use; another copy is running", PORT)
        return
    log.info("listening on 127.0.0.1:%d, engine %s, %d glossary names",
             PORT, engine_name(settings()), len(GLOSS))
    server.serve_forever()


if __name__ == "__main__":
    main()
