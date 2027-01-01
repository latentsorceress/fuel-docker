import base64
import collections
import difflib
import fcntl
import hmac
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import urllib.request
from datetime import date, datetime, timedelta
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.middleware.gzip import GZipMiddleware
import time
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import nutrients as N
from . import targets as T
from . import ai as AI
from . import users as U
from . import colors as COL
import contextvars

DATA = os.environ.get("FUEL_DATA", "/data")
USDA_DB = os.environ.get("FUEL_USDA_DB", os.path.join(DATA, "usda.db"))
USER_DB = os.environ.get("FUEL_USER_DB", os.path.join(DATA, "fuel.db"))
PASSWORD = os.environ.get("FUEL_PASSWORD", "")          # bootstraps the first account if none exist yet
ADMIN_USER = os.environ.get("FUEL_ADMIN_USER", "admin")
CURRENT = contextvars.ContextVar("fuel_user", default=None)
OFF_FALLBACK = os.environ.get("FUEL_OFF_FALLBACK", "true").lower() in ("1", "true", "yes")
MEALS = ["breakfast", "lunch", "dinner", "snacks"]


@asynccontextmanager
async def lifespan(_app):
    threading.Thread(target=usda_scheduler, daemon=True).start()
    yield


app = FastAPI(title="Fuel", lifespan=lifespan)


# ---------------------------------------------------------------- db
_inited = set()


def user_db():
    path = U.db_path(U.get(CURRENT.get()), USER_DB)
    if path not in _inited:
        init_user_db(path)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    return db


def usda_db():
    if not os.path.exists(USDA_DB):
        return None
    db = sqlite3.connect(f"file:{USDA_DB}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def init_user_db(path=None):
    path = path or USER_DB
    os.makedirs(os.path.dirname(path), exist_ok=True)
    _inited.add(path)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS entries (
          id INTEGER PRIMARY KEY, day TEXT NOT NULL, meal TEXT NOT NULL,
          food_id TEXT, name TEXT NOT NULL, brand TEXT,
          qty REAL NOT NULL, serving_label TEXT NOT NULL, serving_grams REAL NOT NULL,
          per100 TEXT NOT NULL, servings TEXT, created TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS entries_day ON entries(day);
        CREATE TABLE IF NOT EXISTS custom_foods (
          id INTEGER PRIMARY KEY, name TEXT NOT NULL, brand TEXT, barcode TEXT, barcode_n TEXT,
          per100 TEXT NOT NULL, servings TEXT NOT NULL, created TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS custom_barcode ON custom_foods(barcode_n);
        CREATE TABLE IF NOT EXISTS weights (day TEXT PRIMARY KEY, kg REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS track (
          id INTEGER PRIMARY KEY, day TEXT NOT NULL, key TEXT NOT NULL, value REAL NOT NULL, created TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS track_day ON track(day, key);
        CREATE TABLE IF NOT EXISTS settings (k TEXT PRIMARY KEY, v TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS ai_usage (
          id INTEGER PRIMARY KEY, day TEXT NOT NULL, provider TEXT NOT NULL, kind TEXT NOT NULL,
          tokens_in INTEGER, tokens_out INTEGER, cost REAL NOT NULL);
        """
    )
    if "recipe" not in [c["name"] for c in db.execute("PRAGMA table_info(custom_foods)")]:
        db.execute("ALTER TABLE custom_foods ADD COLUMN recipe TEXT")      # set = a meal made of other foods, see RecipeIn
    if "hidden" not in [c["name"] for c in db.execute("PRAGMA table_info(custom_foods)")]:
        db.execute("ALTER TABLE custom_foods ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0")    # deleted, but old entries still open
    if "recipe" not in [c["name"] for c in db.execute("PRAGMA table_info(entries)")]:
        db.execute("ALTER TABLE entries ADD COLUMN recipe TEXT")       # a logged meal's own parts, so later edits never change it
    db.commit()
    db.close()


init_user_db()


# ---------------------------------------------------------------- auth (HTTP basic, on once any account exists)
if U.count() == 0 and PASSWORD:
    U.add(ADMIN_USER, PASSWORD, admin=True, min_len=1)      # first start with FUEL_PASSWORD set: that becomes the admin login
COOKIE = "fuel_session"
COLOR_COOKIE = "fuel_color"      # the last color used in this browser, for the sign-in screen
REMEMBER_DAYS = 180
PUBLIC = ("/healthz", "/manifest.json", "/icon.svg", "/sw.js", "/login", "/api/login")
_sess_cache = {}
_fails = {}
app.add_middleware(GZipMiddleware, minimum_size=800)


def cookie_user(request):
    tok = request.cookies.get(COOKIE)
    if not tok:
        return None
    c = _sess_cache.get(tok)
    if c and c[1] > time.time():
        return c[0]
    name = U.session_user(tok)
    if name:
        if len(_sess_cache) > 500:
            _sess_cache.clear()
        _sess_cache[tok] = (name, time.time() + 60)
    return name


def set_cookie(request, resp, tok, remember):
    secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    resp.set_cookie(COOKIE, tok, max_age=REMEMBER_DAYS * 86400 if remember else None, httponly=True,
                    samesite="lax", secure=secure, path="/")


@app.middleware("http")
async def auth(request: Request, call_next):
    path = request.url.path
    if U.count() == 0:
        return await call_next(request)                       # no accounts yet: open, single diary
    if path in PUBLIC:
        return await call_next(request)
    user, issued = cookie_user(request), None
    h = request.headers.get("authorization", "")
    if not user and h.lower().startswith("basic "):           # the Android app and scripts: header in, session cookie out
        try:
            name, _, pw = base64.b64decode(h[6:]).decode().partition(":")
            u = await run_in_threadpool(U.verify, name, pw)
            if u:
                user = u["name"]
                issued = await run_in_threadpool(U.new_session, user, REMEMBER_DAYS)
        except Exception:
            user = None
    if not user:
        if path.startswith("/api/"):
            return JSONResponse({"detail": "Sign in required"}, status_code=401)
        return RedirectResponse("/login", status_code=302)
    CURRENT.set(user)
    resp = await call_next(request)
    if issued:
        set_cookie(request, resp, issued, True)
    return resp


class LoginIn(BaseModel):
    name: str
    password: str
    remember: bool = True


@app.post("/api/login")
def api_login(b: LoginIn, request: Request):
    if U.count() == 0:
        raise HTTPException(400, "No accounts yet")
    ip = (request.headers.get("x-forwarded-for") or (request.client.host if request.client else "")).split(",")[0].strip()
    key = (ip, b.name.lower())
    now = time.time()
    recent = [t for t in _fails.get(key, []) if now - t < 300]
    if len(recent) >= 8:
        raise HTTPException(429, "Too many attempts. Wait a few minutes.")
    u = U.verify(b.name.strip(), b.password)
    if not u:
        _fails[key] = recent + [now]
        raise HTTPException(401, "Wrong username or password")
    _fails.pop(key, None)
    resp = JSONResponse({"ok": True, "name": u["name"]})
    set_cookie(request, resp, U.new_session(u["name"], REMEMBER_DAYS if b.remember else 1), b.remember)
    return resp


@app.post("/api/logout")
def api_logout(request: Request):
    tok = request.cookies.get(COOKIE)
    if tok:
        U.end_session(tok)
        _sess_cache.pop(tok, None)
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE, path="/")
    return resp


@app.get("/login")
def login_page(request: Request):
    if U.count() == 0 or cookie_user(request):
        return RedirectResponse("/", status_code=302)
    html = open(os.path.join(os.path.dirname(__file__), "login.html"), encoding="utf-8").read()
    return Response(COL.page(html, request.cookies.get(COLOR_COOKIE)), media_type="text/html", headers={"Cache-Control": "no-store"})


def me():
    u = U.get(CURRENT.get())
    return {"name": u["name"], "admin": bool(u["admin"])} if u else {"name": None, "admin": True, "open": True}


def need_admin():
    if not me()["admin"]:
        raise HTTPException(403, "Admins only")


@app.get("/api/me")
def api_me():
    return me()


class PwIn(BaseModel):
    password: str


@app.put("/api/me/password")
def api_me_password(b: PwIn, request: Request):
    if not CURRENT.get():
        raise HTTPException(400, "Sign-in is not enabled")
    try:
        U.set_password(CURRENT.get(), b.password)
    except U.UserError as e:
        raise HTTPException(400, str(e))
    U.purge_sessions(CURRENT.get(), request.cookies.get(COOKIE))      # other devices sign in again
    _sess_cache.clear()
    return {"ok": True}


@app.get("/api/users")
def api_users():
    need_admin()
    return {"users": U.listing()}


class NewUser(BaseModel):
    name: str
    password: str
    admin: bool = False


@app.post("/api/users")
def api_user_add(b: NewUser):
    need_admin()
    try:
        U.add(b.name, b.password, admin=b.admin)
    except U.UserError as e:
        raise HTTPException(400, str(e))
    return {"users": U.listing()}


@app.put("/api/users/{name}/password")
def api_user_pw(name: str, b: PwIn):
    need_admin()
    try:
        U.set_password(name, b.password)
    except U.UserError as e:
        raise HTTPException(400, str(e))
    U.purge_sessions(name)
    _sess_cache.clear()
    return {"ok": True}


@app.delete("/api/users/{name}")
def api_user_del(name: str):
    need_admin()
    if name.lower() == (CURRENT.get() or "").lower():
        raise HTTPException(400, "You cannot delete yourself")
    try:
        U.delete(name)
    except U.UserError as e:
        raise HTTPException(400, str(e))
    _sess_cache.clear()
    return {"users": U.listing()}


@app.get("/healthz")
def healthz():
    return {"ok": True}


# ---------------------------------------------------------------- helpers
def norm_barcode(code):
    return re.sub(r"\D", "", code or "").lstrip("0")


def per_serving(per100, grams):
    return {k: round(v * grams / 100.0, 3) for k, v in per100.items()}


def clean_label(l):
    l = re.sub(r"\bonz\b", "oz", l, flags=re.I)
    l = re.sub(r"\bgrm\b", "g", l, flags=re.I)
    l = re.sub(r"\bmlt\b", "mL", l, flags=re.I)
    l = re.sub(r"^(\d+(?:\.\d+)?) g \(\1 g\)$", r"\1 g", l)      # "227 g (227 g)" -> "227 g"
    return l.strip()


def fix_servings(servings):
    out, seen = [], set()
    for sv in servings:
        lab = clean_label(sv["label"])
        if lab not in seen:
            seen.add(lab)
            out.append({"label": lab, "grams": sv["grams"]})
    # a bare "1 serving" (USDA 'quantity not specified') is a weak default: put real portions first
    if not any(x["label"] == "1 g" for x in out):
        out.append({"label": "1 g", "grams": 1})
    vague = [x for x in out if x["label"] == "1 serving"]
    rest = [x for x in out if x["label"] != "1 serving"]
    if vague and any(x["label"] != "100 g" for x in rest):
        i = next((n for n, x in enumerate(rest) if x["label"] == "100 g"), len(rest))
        rest[i:i] = vague
        return rest
    return out


def food_json(fid, name, brand, barcode, per100, servings, source):
    servings = fix_servings(servings)
    return {
        "id": fid, "name": name, "brand": brand, "barcode": barcode, "source": source,
        "per100": per100, "servings": servings,
        "default": servings[0] if servings else {"label": "100 g", "grams": 100},
    }


def custom_json(r):
    f = food_json(f"c:{r['id']}", r["name"], r["brand"], r["barcode"], json.loads(r["per100"]), json.loads(r["servings"]), "custom")
    f["hidden"] = bool(r["hidden"])
    if r["recipe"]:                                   # eaten by the gram; "all of it" is the sensible amount when none is given
        f["recipe"] = json.loads(r["recipe"])
        f["default"] = next(x for x in f["servings"] if x["label"].startswith("whole meal"))
    return f


def get_food(fid: str):
    kind, _, raw = fid.partition(":")
    if kind == "c":
        db = user_db()
        r = db.execute("SELECT * FROM custom_foods WHERE id=?", (raw,)).fetchone()
        db.close()
        if not r:
            return None
        return custom_json(r)
    if kind == "u":
        db = usda_db()
        r = None
        if db:
            r = db.execute("SELECT * FROM foods WHERE fdc_id=?", (raw,)).fetchone()
            db.close()
        if not r:
            return logged_food(fid)
        return food_json(fid, r["description"], r["brand"], r["barcode"], json.loads(r["per100"]),
                         json.loads(r["servings"]), r["source"])
    return None


def logged_food(fid):
    """A food that is no longer in the USDA data (new releases drop or renumber foods), from the user's own diary or meals."""
    db = user_db()
    r = db.execute("SELECT name, brand, per100, servings FROM entries WHERE food_id=? ORDER BY id DESC LIMIT 1", (fid,)).fetchone()
    recipes = [] if r else db.execute("SELECT recipe FROM custom_foods WHERE recipe IS NOT NULL ORDER BY id DESC").fetchall()
    db.close()
    if r:
        return food_json(fid, r["name"], r["brand"], None, json.loads(r["per100"]), json.loads(r["servings"] or "[]"), "logged")
    for rec in recipes:
        for i in json.loads(rec["recipe"])["items"]:
            if i["food_id"] == fid:
                return food_json(fid, i["name"], i["brand"], None, i["per100"], i["servings"], "logged")
    return None


def summarize(f):
    d = f["default"]
    p = per_serving(f["per100"], d["grams"])
    return {
        "id": f["id"], "name": f["name"], "brand": f["brand"], "source": f["source"],
        **({"qty": d["grams"], "serving": "1 g", "serving_grams": 1, "recipe": True} if f.get("recipe") else
           {"serving": d["label"], "serving_grams": d["grams"]}),
        "kcal": round(p.get("kcal", 0)), "protein": round(p.get("protein", 0), 1),
        "carbs": round(p.get("carbs", 0), 1), "fat": round(p.get("fat", 0), 1),
    }


def row_summary(r, source):
    per100 = json.loads(r["per100"])
    sv = fix_servings(json.loads(r["servings"]))
    d = sv[0] if sv else {"label": "100 g", "grams": 100}
    p = per_serving(per100, d["grams"])
    return {
        "id": f"u:{r['fdc_id']}", "name": r["description"], "brand": r["brand"], "source": source,
        "serving": d["label"], "serving_grams": d["grams"],
        "kcal": round(p.get("kcal", 0)), "protein": round(p.get("protein", 0), 1),
        "carbs": round(p.get("carbs", 0), 1), "fat": round(p.get("fat", 0), 1),
    }


# ---------------------------------------------------------------- search
SRC_BONUS = {"foundation": -6.0, "sr_legacy": -5.0, "survey": -2.0, "branded": 0.0}


def fts_query(q: str) -> Optional[str]:
    toks = re.findall(r"[\w']+", q.lower())
    toks = [t.replace("'", "") for t in toks if t.replace("'", "")]
    if not toks:
        return None
    return " AND ".join(f'"{t}"*' for t in toks)


_words = {}      # words of the generic USDA foods -> how many foods use them; rebuilt when the database file changes


def food_words():
    key = os.stat(USDA_DB).st_mtime_ns
    if _words.get("key") != key:
        ud = usda_db()
        n = collections.Counter(w for (d,) in ud.execute("SELECT description FROM foods WHERE prio < 3")
                                for w in set(re.findall(r"[^\W\d_]{3,}", d.lower())))
        ud.close()
        _words.update(key=key, n=n)
    return _words["n"]


def respell(q: str) -> Optional[str]:
    """The query with misspelled words corrected, or None. Brand names are left alone: a word many foods have is not a typo."""
    ud = usda_db()
    if not ud:
        return None
    known, out, changed = food_words(), [], False
    db = user_db()
    own = " ".join(r["t"] for r in db.execute("SELECT lower(name || ' ' || COALESCE(brand,'')) AS t FROM custom_foods WHERE hidden=0"))
    db.close()
    for w in q.lower().split()[:8]:
        fix = None
        if re.fullmatch(r"[^\W\d_]{4,30}", w) and w not in own and not any(k.startswith(w) for k in known):
            hits = ud.execute("SELECT COUNT(*) FROM (SELECT 1 FROM foods_fts WHERE foods_fts MATCH ? LIMIT 100)", (fts_query(w),)).fetchone()[0]
            if hits < 100:
                fix = next(iter(difflib.get_close_matches(w, known, 1, 0.75)), None)
        out.append(fix or w)
        changed = changed or bool(fix)
    ud.close()
    return " ".join(out) if changed else None


@app.get("/api/search")
def search_foods(q: str, limit: int = 30):
    return {**search(q, limit), "suggest": respell(q)}


def search(q: str, limit: int = 30):
    q = q.strip()
    out = []
    # custom foods first (always)
    db = user_db()
    like = f"%{q.lower()}%"
    for r in db.execute(
        "SELECT * FROM custom_foods WHERE hidden=0 AND (lower(name) LIKE ? OR lower(COALESCE(brand,'')) LIKE ?) ORDER BY id DESC LIMIT 10",
        (like, like),
    ):
        out.append(summarize(custom_json(r)))
    db.close()
    ud = usda_db()
    fq = fts_query(q)
    if ud and fq and len(q) > 1:                    # one letter matches hundreds of thousands of foods and takes ages
        sql = ("SELECT f.*, bm25(foods_fts, 4.0, 1.0) AS bm FROM foods_fts JOIN foods f ON f.fdc_id = foods_fts.rowid "
               "WHERE foods_fts MATCH ? AND f.prio {op} 3 ORDER BY bm LIMIT {n}")
        # generic foods and packaged products are ranked separately so thousands of branded
        # entries can never bury "Bananas, raw"
        rows = ud.execute(sql.format(op="<", n=500), (fq,)).fetchall() + ud.execute(sql.format(op=">=", n=200), (fq,)).fetchall()
        ql = q.lower()
        scored = []
        for r in rows:
            d = r["description"].lower()
            s = r["bm"] + SRC_BONUS.get(r["source"], 0) + len(d) / 40.0 + d.count(",") * 0.6
            for w in ("dried", "dehydrated", "powder", "imitation", "babyfood", "infant", "substitute", "canned", "frozen", "fast foods", "restaurant"):
                if w in d and w not in ql:
                    s += 2.0
            if ", raw" in d or d.endswith(" raw") or ", fresh" in d:
                s -= 1.0
            head = d.split(",")[0].strip()
            if d == ql or head == ql or (len(ql) > 3 and head.rstrip("s") == ql.rstrip("s")):
                s -= 5
            elif d.startswith(ql):
                s -= 2
            scored.append((s, r))
        scored.sort(key=lambda x: x[0])
        seen = set()
        for _s, r in scored:
            key = (r["description"].lower(), (r["brand"] or "").lower(), r["servings"])
            if key in seen:
                continue
            seen.add(key)
            out.append(row_summary(r, r["source"]))
            if len(out) >= limit:
                break
        ud.close()
    return {"results": out[:limit]}


def off_lookup(code: str):
    """Optional fallback: Open Food Facts by barcode. Cached into custom foods on success."""
    try:
        req = urllib.request.Request(
            f"https://world.openfoodfacts.org/api/v2/product/{code}.json?fields=product_name,brands,nutriments,serving_size,serving_quantity",
            headers={"User-Agent": "fuel-selfhosted"})
        with urllib.request.urlopen(req, timeout=6) as r:
            j = json.load(r)
    except Exception:
        return None
    if j.get("status") != 1:
        return None
    p = j["product"]
    nm = p.get("nutriments", {})
    if "energy-kcal_100g" not in nm:
        return None
    mp = {"kcal": "energy-kcal_100g", "protein": "proteins_100g", "carbs": "carbohydrates_100g",
          "fat": "fat_100g", "fiber": "fiber_100g", "sugar": "sugars_100g", "satfat": "saturated-fat_100g"}
    per100 = {k: float(nm[v]) for k, v in mp.items() if v in nm and nm[v] is not None}
    if "sodium_100g" in nm:
        per100["sodium"] = float(nm["sodium_100g"]) * 1000
    servings = []
    sq = p.get("serving_quantity")
    try:
        if sq and float(sq) > 0:
            servings.append({"label": p.get("serving_size") or f"{float(sq):g} g", "grams": float(sq)})
    except (TypeError, ValueError):
        pass
    servings.append({"label": "100 g", "grams": 100})
    db = user_db()
    cur = db.execute(
        "INSERT INTO custom_foods(name,brand,barcode,barcode_n,per100,servings,created) VALUES (?,?,?,?,?,?,?)",
        (p.get("product_name") or code, p.get("brands"), code, norm_barcode(code), json.dumps(per100),
         json.dumps(servings), datetime.now().isoformat()))
    db.commit()
    fid = f"c:{cur.lastrowid}"
    db.close()
    return get_food(fid)


@app.get("/api/barcode/{code}")
def barcode(code: str):
    n = norm_barcode(code)
    if not n:
        raise HTTPException(400, "bad barcode")
    db = user_db()
    r = db.execute("SELECT id FROM custom_foods WHERE barcode_n=? AND hidden=0 ORDER BY id DESC LIMIT 1", (n,)).fetchone()
    db.close()
    if r:
        return get_food(f"c:{r['id']}")
    ud = usda_db()
    if ud:
        r = ud.execute("SELECT fdc_id FROM foods WHERE barcode_n=? LIMIT 1", (n,)).fetchone()
        ud.close()
        if r:
            return get_food(f"u:{r['fdc_id']}")
    if OFF_FALLBACK:
        f = off_lookup(code)
        if f:
            return f
    raise HTTPException(404, "not found")


@app.get("/api/food/{fid}")
def food(fid: str):
    f = get_food(fid)
    if not f:
        raise HTTPException(404, "not found")
    return f


# ---------------------------------------------------------------- diary
class RecipeItem(BaseModel):
    food_id: str
    qty: float
    serving_label: str = "1 g"
    serving_grams: float = 1
    entry: Optional[int] = None              # the diary entry it comes from, when entries are combined into a meal


def day_recipe(name, items, total_grams, old):
    """One entry's own version of a meal -> (per100, servings, recipe)."""
    if not old:
        raise HTTPException(400, "Only a meal has parts to change")
    return build_recipe(RecipeIn(name=name, items=items, total_grams=total_grams), old=old)[1:]


def entry_recipe(r):
    if r["recipe"]:
        return json.loads(r["recipe"])
    return (get_food(r["food_id"] or "") or {}).get("recipe")      # logged before entries kept their own copy


def logged_as(it):
    """The nutrients of a meal as it was logged in one diary entry."""
    if it.entry is None:
        return None
    db = user_db()
    r = db.execute("SELECT * FROM entries WHERE id=? AND food_id=? AND recipe IS NOT NULL", (it.entry, it.food_id)).fetchone()
    db.close()
    return {"name": r["name"], "brand": r["brand"], "per100": json.loads(r["per100"]), "servings": json.loads(r["servings"])} if r else None


class EntryIn(BaseModel):
    day: str
    meal: str
    food_id: str
    qty: float = 1
    serving_label: Optional[str] = None
    serving_grams: Optional[float] = None
    items: Optional[list["RecipeItem"]] = None      # a meal with other amounts, for this entry only (the saved meal stays)
    total_grams: Optional[float] = None
    replace: Optional[list[int]] = None      # entries of the same day this one takes the place of (combined into a meal)


class QuickIn(BaseModel):
    day: str
    meal: str
    name: str = "Quick add"
    kcal: float = 0
    protein: float = 0
    carbs: float = 0
    fat: float = 0


class EntryPatch(BaseModel):
    qty: Optional[float] = None
    serving_label: Optional[str] = None
    serving_grams: Optional[float] = None
    meal: Optional[str] = None
    items: Optional[list["RecipeItem"]] = None      # see EntryIn
    total_grams: Optional[float] = None
    food_id: Optional[str] = None      # change what the entry is; everything not given is kept or taken from the new food


def check_day(d):
    try:
        date.fromisoformat(d)
    except ValueError:
        raise HTTPException(400, "bad date")
    return d


def entry_out(r):
    per100 = json.loads(r["per100"])
    grams = r["qty"] * r["serving_grams"]
    return {
        "id": r["id"], "day": r["day"], "meal": r["meal"], "food_id": r["food_id"], "name": r["name"],
        "brand": r["brand"], "qty": r["qty"], "serving_label": r["serving_label"],
        "serving_grams": r["serving_grams"], "servings": json.loads(r["servings"] or "[]"), "per100": per100,
        "nutrients": per_serving(per100, grams), "recipe": json.loads(r["recipe"]) if r["recipe"] else None,
    }


@app.get("/api/diary")
def diary(day: str):
    check_day(day)
    db = user_db()
    rows = db.execute("SELECT * FROM entries WHERE day=? ORDER BY id", (day,)).fetchall()
    w = db.execute("SELECT day, kg FROM weights WHERE day<=? ORDER BY day DESC LIMIT 1", (day,)).fetchone()   # this day's, or the last before it
    db.close()
    entries = [entry_out(r) for r in rows]
    totals = {}
    for e in entries:
        for k, v in e["nutrients"].items():
            totals[k] = round(totals.get(k, 0) + v, 3)
    return {"day": day, "entries": entries, "totals": totals, "track": track_day(day),
            "weight": dict(w) if w else None}


@app.post("/api/diary")
def add_entry(e: EntryIn):
    check_day(e.day)
    if e.meal not in MEALS:
        raise HTTPException(400, "bad meal")
    f = get_food(e.food_id)
    if not f:
        raise HTTPException(404, "food not found")
    if e.items and f.get("recipe"):
        f["per100"], f["servings"], f["recipe"] = day_recipe(f["name"], e.items, e.total_grams, f["recipe"])
        f["default"] = f["servings"][1]
    d = f["default"]
    label = e.serving_label or d["label"]
    grams = e.serving_grams or d["grams"]
    db = user_db()
    cur = db.execute(
        "INSERT INTO entries(day,meal,food_id,name,brand,qty,serving_label,serving_grams,per100,servings,created,recipe)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (e.day, e.meal, e.food_id, f["name"], f["brand"], e.qty, label, grams,
         json.dumps(f["per100"]), json.dumps(f["servings"]), datetime.now().isoformat(),
         json.dumps(f["recipe"]) if f.get("recipe") else None))
    for i in e.replace or []:
        db.execute("DELETE FROM entries WHERE id=? AND day=?", (i, e.day))
    db.commit()
    r = db.execute("SELECT * FROM entries WHERE id=?", (cur.lastrowid,)).fetchone()
    db.close()
    return entry_out(r)


@app.post("/api/diary/quick")
def quick_add(q: QuickIn):
    check_day(q.day)
    if q.meal not in MEALS:
        raise HTTPException(400, "bad meal")
    per100 = {"kcal": q.kcal, "protein": q.protein, "carbs": q.carbs, "fat": q.fat}
    db = user_db()
    cur = db.execute(
        "INSERT INTO entries(day,meal,food_id,name,brand,qty,serving_label,serving_grams,per100,servings,created)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (q.day, q.meal, None, q.name, None, 1, "1 serving", 100, json.dumps(per100),
         json.dumps([{"label": "1 serving", "grams": 100}]), datetime.now().isoformat()))
    db.commit()
    r = db.execute("SELECT * FROM entries WHERE id=?", (cur.lastrowid,)).fetchone()
    db.close()
    return entry_out(r)


@app.patch("/api/diary/{eid}")
def patch_entry(eid: int, p: EntryPatch):
    f = None
    if p.food_id:
        f = get_food(p.food_id)
        if not f:
            raise HTTPException(404, "food not found")
        if not (p.serving_label and p.serving_grams):      # the old serving may not exist on the new food
            p.serving_label, p.serving_grams = f["default"]["label"], f["default"]["grams"]
    db = user_db()
    r = db.execute("SELECT * FROM entries WHERE id=?", (eid,)).fetchone()
    if not r:
        raise HTTPException(404, "not found")
    qty = p.qty if p.qty is not None else r["qty"]
    label = p.serving_label or r["serving_label"]
    grams = p.serving_grams or r["serving_grams"]
    meal = p.meal or r["meal"]
    if meal not in MEALS:
        raise HTTPException(400, "bad meal")
    new = day_recipe(f["name"] if f else r["name"], p.items, p.total_grams, f.get("recipe") if f else entry_recipe(r)) if p.items else None
    db.execute("UPDATE entries SET qty=?, serving_label=?, serving_grams=?, meal=? WHERE id=?",
               (qty, label, grams, meal, eid))
    if f:
        db.execute("UPDATE entries SET food_id=?, name=?, brand=?, per100=?, servings=? WHERE id=?",
                   (p.food_id, f["name"], f["brand"], json.dumps(f["per100"]), json.dumps(f["servings"]), eid))
        db.execute("UPDATE entries SET recipe=? WHERE id=?", (json.dumps(f["recipe"]) if f.get("recipe") else None, eid))
    if new:
        db.execute("UPDATE entries SET per100=?, servings=?, recipe=? WHERE id=?", (*map(json.dumps, new), eid))
    db.commit()
    r = db.execute("SELECT * FROM entries WHERE id=?", (eid,)).fetchone()
    db.close()
    return entry_out(r)


@app.delete("/api/diary/{eid}")
def del_entry(eid: int):
    db = user_db()
    db.execute("DELETE FROM entries WHERE id=?", (eid,))
    db.commit()
    db.close()
    return {"ok": True}


class CopyIn(BaseModel):
    src: str
    dst: str
    meal: Optional[str] = None


@app.post("/api/diary/copy")
def copy_day(c: CopyIn):
    check_day(c.src), check_day(c.dst)
    db = user_db()
    q = "SELECT * FROM entries WHERE day=?" + (" AND meal=?" if c.meal else "") + " ORDER BY id"
    rows = db.execute(q, (c.src, c.meal) if c.meal else (c.src,)).fetchall()
    for r in rows:
        db.execute(
            "INSERT INTO entries(day,meal,food_id,name,brand,qty,serving_label,serving_grams,per100,servings,created,recipe)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (c.dst, r["meal"], r["food_id"], r["name"], r["brand"], r["qty"], r["serving_label"],
             r["serving_grams"], r["per100"], r["servings"], datetime.now().isoformat(), r["recipe"]))
    db.commit()
    db.close()
    return {"copied": len(rows)}


class EntryCopyIn(BaseModel):
    day: str
    meal: Optional[str] = None             # anything not given stays as in the original
    qty: Optional[float] = None
    serving_label: Optional[str] = None
    serving_grams: Optional[float] = None
    items: Optional[list["RecipeItem"]] = None      # see EntryIn
    total_grams: Optional[float] = None


@app.post("/api/diary/{eid}/copy")
def copy_entry(eid: int, c: EntryCopyIn):
    """Copy one entry to another day and/or meal, optionally with a different amount. The original is not touched."""
    check_day(c.day)
    if c.meal and c.meal not in MEALS:
        raise HTTPException(400, "bad meal")
    if c.qty is not None and not c.qty > 0:
        raise HTTPException(400, "bad amount")
    db = user_db()
    r = db.execute("SELECT * FROM entries WHERE id=?", (eid,)).fetchone()
    if not r:
        db.close()
        raise HTTPException(404, "not found")
    per100, servings, recipe = r["per100"], r["servings"], r["recipe"]
    if c.items:
        per100, servings, recipe = map(json.dumps, day_recipe(r["name"], c.items, c.total_grams, entry_recipe(r)))
    cur = db.execute(
        "INSERT INTO entries(day,meal,food_id,name,brand,qty,serving_label,serving_grams,per100,servings,created,recipe)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (c.day, c.meal or r["meal"], r["food_id"], r["name"], r["brand"], c.qty or r["qty"],
         c.serving_label or r["serving_label"], c.serving_grams or r["serving_grams"],
         per100, servings, datetime.now().isoformat(), recipe))
    db.commit()
    r = db.execute("SELECT * FROM entries WHERE id=?", (cur.lastrowid,)).fetchone()
    db.close()
    return entry_out(r)


NOT_DELETED = " AND food_id NOT IN (SELECT 'c:' || id FROM custom_foods WHERE hidden=1)"


@app.get("/api/recent")
def recent(meal: Optional[str] = None, limit: int = 40):
    """Foods you log most/last, with the serving + quantity you used last time (one tap to re-log)."""
    db = user_db()
    rows = db.execute(
        "SELECT food_id, name, brand, qty, serving_label, serving_grams, per100, MAX(id) AS last_id, COUNT(*) AS n "
        "FROM entries WHERE food_id IS NOT NULL" + NOT_DELETED + (" AND meal=?" if meal else "") +
        " GROUP BY food_id ORDER BY n DESC, last_id DESC LIMIT ?",
        ((meal, limit) if meal else (limit,))).fetchall()
    out = []
    for r in rows:
        last = db.execute("SELECT qty, serving_label, serving_grams FROM entries WHERE id=?", (r["last_id"],)).fetchone()
        last, per100 = dict(last), json.loads(r["per100"])
        f = get_food(r["food_id"]) if r["food_id"].startswith("c:") else None
        if f and f.get("recipe"):                         # one day's changes to a meal stay on that day: offer the saved meal
            per100 = f["per100"]
            if last["serving_label"].startswith("whole meal"):
                last["serving_label"], last["serving_grams"] = f["default"]["label"], f["default"]["grams"]
        p = per_serving(per100, last["qty"] * last["serving_grams"])
        out.append({
            "id": r["food_id"], "name": r["name"], "brand": r["brand"], "count": r["n"],
            "qty": last["qty"], "serving": last["serving_label"], "serving_grams": last["serving_grams"],
            "kcal": round(p.get("kcal", 0)), "protein": round(p.get("protein", 0), 1),
            "carbs": round(p.get("carbs", 0), 1), "fat": round(p.get("fat", 0), 1),
        })
    db.close()
    return {"results": out}


# ---------------------------------------------------------------- custom foods
class CustomIn(BaseModel):
    name: str
    brand: Optional[str] = None
    barcode: Optional[str] = None
    serving_label: str = "1 serving"
    serving_grams: Optional[float] = None     # grams (or ml) per serving; blank = unknown
    nutrients: dict                           # per ONE serving: {kcal, protein, carbs, fat, ...}


@app.post("/api/custom")
def create_custom(c: CustomIn):
    grams = c.serving_grams if c.serving_grams and c.serving_grams > 0 else 100.0
    per100 = {k: float(v) * 100.0 / grams for k, v in c.nutrients.items()
              if k in N.KEYS and v not in (None, "")}
    per100.setdefault("kcal", 0.0)
    servings = [{"label": c.serving_label or "1 serving", "grams": grams}]
    if grams != 100.0:
        servings.append({"label": "100 g", "grams": 100})
    db = user_db()
    cur = db.execute(
        "INSERT INTO custom_foods(name,brand,barcode,barcode_n,per100,servings,created) VALUES (?,?,?,?,?,?,?)",
        (c.name.strip(), c.brand, c.barcode, norm_barcode(c.barcode) or None, json.dumps(per100),
         json.dumps(servings), datetime.now().isoformat()))
    db.commit()
    fid = f"c:{cur.lastrowid}"
    db.close()
    return get_food(fid)


@app.get("/api/custom")
def list_custom():
    db = user_db()
    rows = db.execute("SELECT * FROM custom_foods WHERE hidden=0 ORDER BY id DESC").fetchall()
    db.close()
    return {"results": [summarize(custom_json(r)) for r in rows]}


@app.delete("/api/custom/{cid}")
def delete_custom(cid: int, undo: bool = False):
    """Hides it from search and the usual foods. The row stays, so diary entries made with it keep working."""
    db = user_db()
    db.execute("UPDATE custom_foods SET hidden=? WHERE id=?", (0 if undo else 1, cid))
    db.commit()
    db.close()
    return {"ok": True}


# ---------------------------------------------------------------- meals: several foods mixed together, logged by the gram
class RecipeIn(BaseModel):
    name: str
    items: list[RecipeItem]
    total_grams: Optional[float] = None      # finished weight, when water was added or cooked off; blank = sum of the items
    copy_of: Optional[str] = None            # the meal this one was duplicated from: its foods keep the numbers they have there


def build_recipe(b: RecipeIn, fid=None, old=None):
    """-> (name, per100, servings, recipe). Items keep a copy of their nutrients, so a meal survives a deleted food."""
    name = " ".join(b.name.split())
    if not name or not b.items or len(b.items) > 60:
        raise HTTPException(400, "A meal needs a name and at least one food")
    kept = {i["food_id"]: i for i in (old or {}).get("items", [])}
    items, total, weight = [], {}, 0.0
    for it in b.items:
        g = it.qty * it.serving_grams
        if not (it.qty > 0 and it.serving_grams > 0 and g < 100000):
            raise HTTPException(400, "Every food needs an amount")
        if fid and it.food_id == fid:
            raise HTTPException(400, "A meal cannot contain itself")
        # what is already in the meal keeps its numbers, as shown on screen; a logged meal counts as it was that day
        f = kept.get(it.food_id) or logged_as(it) or get_food(it.food_id)
        if not f:
            raise HTTPException(404, "food not found")
        weight += g
        for k, v in f["per100"].items():
            total[k] = total.get(k, 0) + v * g / 100.0
        items.append({"food_id": it.food_id, "name": f["name"], "brand": f["brand"], "qty": it.qty,
                      "serving_label": it.serving_label, "serving_grams": it.serving_grams,
                      "per100": f["per100"], "servings": f["servings"]})
    if b.total_grams is not None and not 0 < b.total_grams < 100000:
        raise HTTPException(400, "bad total weight")
    grams = round(b.total_grams or weight, 1)
    if grams <= 0:
        raise HTTPException(400, "Every food needs an amount")
    per100 = {k: round(v * 100.0 / grams, 5) for k, v in total.items()}
    per100.setdefault("kcal", 0.0)
    servings = [{"label": "1 g", "grams": 1}, {"label": f"whole meal ({grams:g} g)", "grams": grams}]
    return name, per100, servings, {"items": items, "total_grams": b.total_grams, "sum_grams": round(weight, 1)}


@app.get("/api/recipe")
def list_recipes():
    """The user's meals, for the Meals tab. Nutrients are for the whole meal."""
    db = user_db()
    rows = db.execute("SELECT * FROM custom_foods WHERE hidden=0 AND recipe IS NOT NULL ORDER BY lower(name), id").fetchall()
    db.close()
    out = []
    for r in rows:
        f = custom_json(r)
        g = f["default"]["grams"]
        out.append({"id": f["id"], "name": f["name"], "grams": g, "items": [i["name"] for i in f["recipe"]["items"]], "recipe": f["recipe"],
                    "servings": f["servings"], "nutrients": per_serving(f["per100"], g)})
    return {"results": out}


@app.post("/api/recipe")
def create_recipe(b: RecipeIn):
    name, per100, servings, rec = build_recipe(b, old=(get_food(b.copy_of) or {}).get("recipe") if b.copy_of else None)
    db = user_db()
    cur = db.execute("INSERT INTO custom_foods(name,per100,servings,recipe,created) VALUES (?,?,?,?,?)",
                     (name, json.dumps(per100), json.dumps(servings), json.dumps(rec), datetime.now().isoformat()))
    db.commit()
    db.close()
    return get_food(f"c:{cur.lastrowid}")


@app.put("/api/recipe/{cid}")
def update_recipe(cid: int, b: RecipeIn):
    """Diary entries hold their own copy of the nutrients, so what was already logged does not change."""
    f = get_food(f"c:{cid}")
    if not f or not f.get("recipe"):
        raise HTTPException(404, "not found")
    name, per100, servings, rec = build_recipe(b, f"c:{cid}", f["recipe"])
    db = user_db()
    db.execute("UPDATE custom_foods SET name=?, per100=?, servings=?, recipe=? WHERE id=?",
               (name, json.dumps(per100), json.dumps(servings), json.dumps(rec), cid))
    db.commit()
    db.close()
    return get_food(f"c:{cid}")


# ---------------------------------------------------------------- manual trackers (water, steps, body measurements, custom)
# agg "sum": every log adds up over the day.  agg "last": one reading per day, a new one replaces it.
TRACKERS = [
    # key, label, unit, agg, default target, quick step, group
    ("water_in", "Water intake",    "fl oz", "sum",  64,    8,     "daily"),
    ("steps",    "Steps",            "steps", "last", 10000, 1000,  "daily"),   # steps = a day's total; the Android app fills it from the phone
    ("exercise", "Exercise",         "kcal",  "sum",  None,  100,   "daily"),
    ("sleep",    "Sleep",            "h",     "last", 8,     0.5,   "daily"),
    ("waist",    "Waist",            "in",    "last", None,  0.5,   "body"),
    ("hips",     "Hips",             "in",    "last", None,  0.5,   "body"),
    ("bodyfat",  "Body fat",         "%",     "last", None,  0.5,   "body"),
    ("bp_sys",   "Blood pressure (top)",    "mmHg", "last", None, 1, "body"),
    ("bp_dia",   "Blood pressure (bottom)", "mmHg", "last", None, 1, "body"),
    ("rhr",      "Resting heart rate", "bpm", "last", None,  1,     "body"),
]
DEFAULT_PINS = ["water_in", "caffeine"]


def tracker_defs(s):
    """Built-in trackers with the user's overrides (target/unit/label) plus their own custom ones."""
    over = (s.get("trackers") or {}).get("over", {})
    out = []
    for k, l, u, a, t, st, g in TRACKERS:
        o = over.get(k, {})
        out.append({"key": k, "label": o.get("label", l), "unit": o.get("unit", u), "agg": a,
                    "target": o["target"] if "target" in o else t, "step": st, "group": g, "builtin": True})
    for c in (s.get("trackers") or {}).get("custom", []):
        out.append({**c, "builtin": False, "group": "custom"})
    amounts = (s.get("trackers") or {}).get("amounts", {})
    for d in out:                                        # the quick-add buttons, for trackers that add up
        if d["agg"] == "sum":
            d["amounts"] = amounts.get(d["key"]) or [d["step"] * m for m in (1, 2, 5)]
    return out


def load_settings(db):
    return {r["k"]: json.loads(r["v"]) for r in db.execute("SELECT * FROM settings")}


def track_day(day):
    db = user_db()
    rows = db.execute("SELECT id, key, value FROM track WHERE day=? ORDER BY id", (day,)).fetchall()
    defs = {d["key"]: d for d in tracker_defs(load_settings(db))}
    db.close()
    out = {}
    for r in rows:
        d = defs.get(r["key"])
        if not d:
            continue
        o = out.setdefault(r["key"], {"v": 0, "entries": []})
        o["entries"].append({"id": r["id"], "v": r["value"]})
        o["v"] = round(o["v"] + r["value"], 3) if d["agg"] == "sum" else r["value"]
    fw = food_water_floz(day)
    if fw > 0 and "water_in" in defs:
        o = out.setdefault("water_in", {"v": 0, "entries": []})
        o["food"] = round(fw, 1)
        o["v"] = round(o["v"] + fw, 3)
    return out


DRINK_RE = re.compile(r"\b(fl ?oz|ml|milliliter|liter|litre|bottle|cup)\b", re.I)
GRAMS_PER_FLOZ = 29.5735


def food_water_floz(day):
    """Water from drinks logged in the diary, in fl oz: foods named 'Beverages…' or served by volume.
    Moisture in solid food (soup, fruit...) is not counted, so the total stays a drinking figure."""
    db = user_db()
    rows = db.execute("SELECT name, qty, serving_label, serving_grams, per100 FROM entries WHERE day=?", (day,)).fetchall()
    db.close()
    g = 0.0
    for r in rows:
        if not (r["name"].lower().startswith("beverages") or DRINK_RE.search(r["serving_label"] or "")):
            continue
        w = json.loads(r["per100"]).get("water")
        if w:
            g += w * r["qty"] * r["serving_grams"] / 100.0
    return g / GRAMS_PER_FLOZ


class TrackIn(BaseModel):
    day: str
    key: str
    value: float


@app.post("/api/track")
def track_add(t: TrackIn):
    check_day(t.day)
    db = user_db()
    d = {x["key"]: x for x in tracker_defs(load_settings(db))}.get(t.key)
    if not d:
        db.close(); raise HTTPException(400, "unknown tracker")
    if not (-1e7 < t.value < 1e7):
        db.close(); raise HTTPException(400, "bad value")
    if d["agg"] == "last":
        db.execute("DELETE FROM track WHERE day=? AND key=?", (t.day, t.key))
    db.execute("INSERT INTO track (day, key, value, created) VALUES (?,?,?,?)", (t.day, t.key, t.value, datetime.now().isoformat()))
    db.commit(); db.close()
    return {"track": track_day(t.day)}


class TrackPatch(BaseModel):
    value: float


@app.patch("/api/track/{tid}")
def track_edit(tid: int, b: TrackPatch):
    db = user_db()
    r = db.execute("SELECT day FROM track WHERE id=?", (tid,)).fetchone()
    if not r:
        db.close(); raise HTTPException(404, "no such entry")
    db.execute("UPDATE track SET value=? WHERE id=?", (b.value, tid))
    db.commit(); db.close()
    return {"track": track_day(r["day"])}


@app.delete("/api/track/{tid}")
def track_del(tid: int):
    db = user_db()
    r = db.execute("SELECT day FROM track WHERE id=?", (tid,)).fetchone()
    db.execute("DELETE FROM track WHERE id=?", (tid,))
    db.commit(); db.close()
    return {"track": track_day(r["day"]) if r else {}}


def day_range(days, end):
    """First and last day of a stretch of `days` days that ends on `end` (default: today)."""
    last = date.fromisoformat(check_day(end)) if end else date.today()
    try:
        return last - timedelta(days=max(1, min(days, 730)) - 1), last
    except OverflowError:
        raise HTTPException(400, "bad date")


@app.get("/api/track/series")
def track_series(key: str, days: int = 30, end: Optional[str] = None):
    first, last = day_range(days, end)
    db = user_db()
    d = {x["key"]: x for x in tracker_defs(load_settings(db))}.get(key)
    if not d:
        db.close(); raise HTTPException(400, "unknown tracker")
    rows = db.execute("SELECT day, value FROM track WHERE key=? AND day BETWEEN ? AND ? ORDER BY id",
                      (key, first.isoformat(), last.isoformat())).fetchall()
    db.close()
    by = {}
    for r in rows:
        by[r["day"]] = round(by.get(r["day"], 0) + r["value"], 3) if d["agg"] == "sum" else r["value"]
    if key == "water_in":                                  # drinks logged as food count too, same as the Diary card
        for i in range((last - first).days + 1):
            day = (first + timedelta(days=i)).isoformat()
            fw = food_water_floz(day)
            if fw > 0:
                by[day] = round(by.get(day, 0) + fw, 3)
    return {"def": d, "days": [{"day": k, "v": v} for k, v in sorted(by.items())]}


class TrackersIn(BaseModel):
    pins: Optional[list] = None
    layout: Optional[list] = None        # [{title, keys:[...]}] - ordered sections of pinned metrics
    over: Optional[dict] = None          # {key: {target, unit, label}} for built-ins
    custom: Optional[list] = None        # [{key?, label, unit, agg, target, step}]


@app.put("/api/trackers")
def put_trackers(b: TrackersIn):
    import re
    db = user_db()
    s = load_settings(db)
    cur = s.get("trackers") or {}
    if b.over is not None:
        over = {}
        for k, o in b.over.items():
            if k not in {t[0] for t in TRACKERS} or not isinstance(o, dict):
                continue
            c = {}
            if o.get("target") in (None, ""):
                c["target"] = None
            else:
                c["target"] = float(o["target"])
            if str(o.get("unit", "")).strip():
                c["unit"] = str(o["unit"]).strip()[:12]
            over[k] = c
        cur["over"] = over
    if b.custom is not None:
        keys, custom = set(), []
        for c in b.custom[:30]:
            label = str(c.get("label", "")).strip()[:40]
            if not label:
                continue
            key = c.get("key") or "c_" + re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:24]
            if key in keys or key in {t[0] for t in TRACKERS}:
                continue
            keys.add(key)
            tgt = c.get("target")
            custom.append({"key": key, "label": label, "unit": str(c.get("unit", "")).strip()[:12],
                           "agg": "last" if c.get("agg") == "last" else "sum",
                           "target": float(tgt) if tgt not in (None, "") else None,
                           "step": float(c.get("step") or 1)})
        cur["custom"] = custom
    db.execute("INSERT OR REPLACE INTO settings VALUES ('trackers', ?)", (json.dumps(cur),))
    valid = set(N.KEYS) | {d["key"] for d in tracker_defs({"trackers": cur})}
    if b.layout is not None:
        seen, lay = set(), []
        for sec in b.layout[:12]:
            if not isinstance(sec, dict):
                continue
            keys = []
            for k in sec.get("keys", []):
                if isinstance(k, str) and k in valid and k not in seen:
                    seen.add(k); keys.append(k)
            lay.append({"title": str(sec.get("title", "")).strip()[:40], "keys": keys})
        if not lay:
            lay = [{"title": "Metrics", "keys": []}]
        db.execute("INSERT OR REPLACE INTO settings VALUES ('layout', ?)", (json.dumps(lay),))
        db.execute("INSERT OR REPLACE INTO settings VALUES ('pins', ?)", (json.dumps([k for sec in lay for k in sec["keys"]]),))
    elif b.pins is not None:
        db.execute("DELETE FROM settings WHERE k='layout'")        # flat list given: back to one section
    if b.pins is not None and b.layout is None:
        pins = [p for p in b.pins if isinstance(p, str) and p in valid][:12]
        db.execute("INSERT OR REPLACE INTO settings VALUES ('pins', ?)", (json.dumps(pins),))
    db.commit(); db.close()
    return meta()


class AmountsIn(BaseModel):
    amounts: list[float]                 # empty = back to the defaults


@app.put("/api/trackers/{key}/amounts")
def put_amounts(key: str, b: AmountsIn):
    """The user's own quick-add amounts for one tracker, in that tracker's unit."""
    if not all(0 < a < 1e6 for a in b.amounts):
        raise HTTPException(400, "amounts must be above zero")
    db = user_db()
    s = load_settings(db)
    if key not in {d["key"] for d in tracker_defs(s) if d["agg"] == "sum"}:
        db.close()
        raise HTTPException(404, "no such tracker")
    cur = s.get("trackers") or {}
    am = cur.setdefault("amounts", {})
    am[key] = list(dict.fromkeys(b.amounts))[:6]
    if not am[key]:
        del am[key]
    db.execute("INSERT OR REPLACE INTO settings VALUES ('trackers', ?)", (json.dumps(cur),))
    db.commit(); db.close()
    return meta()


# ---------------------------------------------------------------- settings, weight, summary
@app.get("/api/meta")
def meta():
    db = user_db()
    s = {r["k"]: json.loads(r["v"]) for r in db.execute("SELECT * FROM settings")}
    db.close()
    targets = N.default_targets()
    targets.update(s.get("targets", {}))
    ud = usda_db()
    imported, count = None, 0
    if ud:
        imported = (ud.execute("SELECT v FROM meta WHERE k='imported'").fetchone() or [None])[0]
        count = ud.execute("SELECT COUNT(*) FROM foods").fetchone()[0]
        ud.close()
    return {"nutrients": N.meta(), "targets": targets, "profile": s.get("profile"), "activity": {k: v[1] for k, v in T.ACTIVITY.items()}, "diets": {k: {"label": v["label"], "desc": v["desc"]} for k, v in T.DIETS.items()}, "meals": MEALS,
            "color": COL.get(s.get("color"))["key"], "colors": list(COL.ALL.values()), "weight_unit": s.get("weight_unit", "lb"), "auto_targets": s.get("auto_targets", True), "usda_imported": imported, "usda_foods": count,
            "trackers": tracker_defs(s), "pins": s.get("pins", DEFAULT_PINS),
            "layout": s.get("layout") or [{"title": "Metrics", "keys": s.get("pins", DEFAULT_PINS)}]}


class SettingsIn(BaseModel):
    targets: Optional[dict] = None
    weight_unit: Optional[str] = None
    color: Optional[str] = None          # see app/colors.py
    profile: Optional[dict] = None
    auto_targets: Optional[bool] = None  # recalculate targets when a new weight is logged


@app.post("/api/targets/calc")
def targets_calc(profile: dict):
    """Pure calculation, nothing is saved. See app/targets.py for the formulas."""
    try:
        return T.calc(profile)
    except (KeyError, ValueError, TypeError) as e:
        raise HTTPException(400, f"invalid profile: {e}")


def apply_weight(db, kg):
    """Bring the profile weight and calculated targets in line with a weigh-in, unless the user turned that off.
    Returns what happened, for the message in the UI."""
    s = {r["k"]: json.loads(r["v"]) for r in db.execute("SELECT * FROM settings WHERE k IN ('targets','profile','auto_targets')")}
    if not s.get("auto_targets", True):
        return {"status": "off"}
    if not s.get("profile"):
        return {"status": "no_profile"}
    current = {**N.default_targets(), **s.get("targets", {})}
    try:
        profile, changed, manual = T.reweigh(s["profile"], current, kg)
    except (KeyError, ValueError, TypeError):
        return {"status": "invalid"}
    db.execute("INSERT OR REPLACE INTO settings VALUES ('profile', ?)", (json.dumps(profile),))
    if changed:
        db.execute("INSERT OR REPLACE INTO settings VALUES ('targets', ?)", (json.dumps({**s.get("targets", {}), **changed}),))
    return {"status": "manual" if manual else "updated" if changed else "same",
            "changes": {k: [current.get(k), v] for k, v in changed.items()}}


@app.put("/api/settings")
def put_settings(s: SettingsIn, resp: Response):
    if s.color is not None and s.color not in COL.ALL:
        raise HTTPException(400, "unknown color")
    db = user_db()
    if s.color is not None:
        db.execute("INSERT OR REPLACE INTO settings VALUES ('color', ?)", (json.dumps(s.color),))
        color_cookie(resp, s.color)
    if s.targets is not None:
        t = {k: float(v) for k, v in s.targets.items() if k in N.KEYS and v not in (None, "")}
        db.execute("INSERT OR REPLACE INTO settings VALUES ('targets', ?)", (json.dumps(t),))
    if s.profile is not None:
        db.execute("INSERT OR REPLACE INTO settings VALUES ('profile', ?)", (json.dumps(s.profile),))
    if s.weight_unit in ("kg", "lb"):
        db.execute("INSERT OR REPLACE INTO settings VALUES ('weight_unit', ?)", (json.dumps(s.weight_unit),))
    if s.auto_targets is not None:
        db.execute("INSERT OR REPLACE INTO settings VALUES ('auto_targets', ?)", (json.dumps(s.auto_targets),))
        last = db.execute("SELECT kg FROM weights ORDER BY day DESC LIMIT 1").fetchone()
        if s.auto_targets and last:
            apply_weight(db, last["kg"])          # catch up on weigh-ins logged while it was off
    db.commit()
    db.close()
    return meta()


class WeightIn(BaseModel):
    day: str
    kg: float


@app.get("/api/weight")
def weights(days: int = 180, end: Optional[str] = None):
    first, last = day_range(days, end)
    db = user_db()
    rows = db.execute("SELECT day, kg FROM weights WHERE day BETWEEN ? AND ? ORDER BY day",
                      (first.isoformat(), last.isoformat())).fetchall()
    db.close()
    return {"weights": [dict(r) for r in rows]}


@app.post("/api/weight")
def add_weight(w: WeightIn):
    check_day(w.day)
    db = user_db()
    db.execute("INSERT OR REPLACE INTO weights VALUES (?,?)", (w.day, w.kg))
    newer = db.execute("SELECT 1 FROM weights WHERE day>?", (w.day,)).fetchone()
    res = {"status": "old"} if newer else apply_weight(db, w.kg)      # filling in a past day doesn't move today's targets
    db.commit()
    db.close()
    return {"ok": True, "targets": res, "meta": meta()}


@app.delete("/api/weight/{day}")
def del_weight(day: str):
    db = user_db()
    db.execute("DELETE FROM weights WHERE day=?", (day,))
    db.commit()
    db.close()
    return {"ok": True}


@app.get("/api/summary")
def summary(days: int = 14, end: Optional[str] = None, keys: Optional[str] = None):
    """Totals per day. `n` is how many foods were logged, so an empty day can be told from a day of zeros."""
    start, end_d = day_range(days, end)
    want = list(dict.fromkeys(["kcal", "protein", "carbs", "fat", *[x for x in (keys or "").split(",") if x in N.KEYS]]))
    db = user_db()
    rows = db.execute("SELECT * FROM entries WHERE day BETWEEN ? AND ?", (start.isoformat(), end_d.isoformat())).fetchall()
    db.close()
    byday = {}
    for r in rows:
        p = per_serving(json.loads(r["per100"]), r["qty"] * r["serving_grams"])
        d = byday.setdefault(r["day"], {"n": 0})
        d["n"] += 1
        for k, v in p.items():
            d[k] = d.get(k, 0) + v
    out = []
    for i in range((end_d - start).days + 1):
        day = (start + timedelta(days=i)).isoformat()
        t = byday.get(day, {})
        out.append({"day": day, "n": t.get("n", 0), **{k: round(t.get(k, 0), 3) for k in want}})
    return {"days": out}


# ---------------------------------------------------------------- AI (optional, see app/ai.py)
def ai_provider():
    db = user_db()
    r = db.execute("SELECT v FROM settings WHERE k='ai_provider'").fetchone()
    db.close()
    return (json.loads(r["v"]) if r else os.environ.get("FUEL_AI_PROVIDER", "")) or ""


def ai_month():
    db = user_db()
    r = db.execute("SELECT COALESCE(SUM(cost),0) c, COUNT(*) n, COALESCE(SUM(tokens_in),0) ti, COALESCE(SUM(tokens_out),0) "
                   "[to] FROM ai_usage WHERE day >= ?", (AI.month_start(),)).fetchone()
    db.close()
    return {"cost": round(r["c"], 4), "calls": r["n"], "tokens_in": r["ti"], "tokens_out": r["to"], "cap": AI.MONTHLY_CAP}


def ai_models():
    db = user_db()
    r = db.execute("SELECT v FROM settings WHERE k='ai_models'").fetchone()
    db.close()
    return json.loads(r["v"]) if r else {}


@app.get("/api/ai/status")
def ai_status():
    sel = ai_models()
    inst = AI.ollama_installed()
    return {"provider": ai_provider(), "available": AI.available(), "month": ai_month(),
            "selected": {"anthropic": sel.get("anthropic") or AI.ANTHROPIC_MODEL,
                         "claude_cli": sel.get("claude_cli") or AI.DEFAULT_CLI_MODEL,
                         "ollama": sel.get("ollama") or AI.OLLAMA_MODEL,
                         "ollama_vision": sel.get("ollama_vision") or AI.OLLAMA_VISION_MODEL},
            "choices": {"anthropic": [{"id": k, **v} for k, v in AI.ANTHROPIC_MODELS.items()],
                        "claude_cli": [{"id": k, "label": v} for k, v in AI.CLI_MODELS.items()],
                        "ollama": inst}}


class AIModelIn(BaseModel):
    slot: str          # anthropic | claude_cli | ollama | ollama_vision
    model: str


@app.put("/api/ai/model")
def ai_set_model(b: AIModelIn):
    if b.slot not in ("anthropic", "claude_cli", "ollama", "ollama_vision"):
        raise HTTPException(400, "unknown slot")
    if b.slot == "anthropic" and b.model not in AI.ANTHROPIC_MODELS:
        raise HTTPException(400, "unknown model")
    if b.slot == "claude_cli" and b.model not in AI.CLI_MODELS:
        raise HTTPException(400, "unknown model")
    sel = ai_models()
    sel[b.slot] = b.model[:80]
    db = user_db()
    db.execute("INSERT OR REPLACE INTO settings VALUES ('ai_models', ?)", (json.dumps(sel),))
    db.commit()
    db.close()
    return ai_status()


class AIProviderIn(BaseModel):
    provider: str


@app.put("/api/ai/provider")
def ai_set_provider(p: AIProviderIn):
    if p.provider not in AI.PROVIDERS and p.provider != "":
        raise HTTPException(400, "unknown provider")
    db = user_db()
    db.execute("INSERT OR REPLACE INTO settings VALUES ('ai_provider', ?)", (json.dumps(p.provider),))
    db.commit()
    db.close()
    return ai_status()


class AIIn(BaseModel):
    text: str = ""
    images: list = []
    current: list = []      # the list built so far in this conversation (chat refinement)


def ai_run(kind, system, text, images, schema):
    provider = ai_provider()
    if not provider:
        raise HTTPException(503, "No AI provider selected. Choose one in Settings.")
    text = (text or "").strip()[:2000]
    images = [i for i in (images or [])[:3] if isinstance(i, dict) and i.get("data")]
    if not text and not images:
        raise HTTPException(400, "Nothing to analyse")
    for i in images:
        i["mime"] = i.get("mime") if i.get("mime") in ("image/jpeg", "image/png", "image/webp", "image/gif") else "image/jpeg"
        if len(i["data"]) > 6_000_000:
            raise HTTPException(413, "Image too large")
    if provider == "anthropic":
        m = ai_month()
        if AI.MONTHLY_CAP > 0 and m["cost"] >= AI.MONTHLY_CAP:
            raise HTTPException(402, f"Monthly AI spending cap reached (${m['cost']:.2f} of ${AI.MONTHLY_CAP:.2f}). "
                                     "Raise FUEL_AI_MONTHLY_CAP_USD or switch provider in Settings.")
    try:
        sel = ai_models()
        data, usage = AI.complete(provider, system, text, images, schema,
                                  model=sel.get({"ollama": "ollama"}.get(provider, provider)),
                                  vision=sel.get("ollama_vision"))
    except AI.AIError as e:
        raise HTTPException(e.status, str(e))
    db = user_db()
    db.execute("INSERT INTO ai_usage(day,provider,kind,tokens_in,tokens_out,cost) VALUES (?,?,?,?,?,?)",
               (date.today().isoformat(), provider, kind, usage["in"], usage["out"], usage["cost"]))
    db.commit()
    db.close()
    return data


def past_foods(limit=40):
    """Foods logged before, most logged first, then most recent: [(food_id, label)]."""
    db = user_db()
    rows = db.execute("SELECT food_id, name, brand, MAX(id) AS last_id, COUNT(*) AS n FROM entries WHERE food_id IS NOT NULL" + NOT_DELETED +
                      " GROUP BY food_id ORDER BY n DESC, last_id DESC LIMIT ?", (limit,)).fetchall()
    db.close()
    return [(r["food_id"], " ".join(f"{r['name']} ({r['brand']})".split() if r["brand"] else r["name"].split())[:90]) for r in rows]


@app.post("/api/ai/parse")
def ai_parse(b: AIIn):
    """Describe or photograph a meal -> proposed diary entries grounded in the food database. Saves nothing."""
    text = b.text
    if b.current:
        cur = [{"ref": i, "query": str(c.get("query", ""))[:80], "amount": c.get("amount"), "unit": str(c.get("unit", ""))[:30],
                "grams": c.get("grams")} for i, c in enumerate(b.current[:15]) if isinstance(c, dict)]
        text = f"Current list: {json.dumps(cur)}\nMessage: {b.text or '(photo)'}"
    past = past_foods()
    # Goes in the system prompt: ai_run caps the message length, and a photo-only message must stay empty.
    system = AI.MEAL_SYSTEM + ("\nPast foods, most logged first:\n" + "\n".join(f"{i}: {n}" for i, (_, n) in enumerate(past)) if past else "")
    data = ai_run("meal", system, text, b.images, AI.MEAL_SCHEMA)
    items = AI.ground_items(data.get("items", []), lambda q: search(q=q, limit=10), get_food, [f for f, _ in past])
    return {"items": items, "note": (data.get("note") or "")[:120]}


@app.post("/api/ai/label")
def ai_label(b: AIIn):
    """Photo of a nutrition label -> draft custom food for you to review. Saves nothing."""
    if not b.images:
        raise HTTPException(400, "Send a photo of the label")
    data = ai_run("label", AI.LABEL_SYSTEM, b.text or "Transcribe this nutrition label.", b.images, AI.LABEL_SCHEMA)
    return AI.clean_label(data)


# ---------------------------------------------------------------- USDA updates: a button and a weekly check
# The work happens in app/importer.py as a separate process: it swaps the new database in when it is complete.
USDA_STATE = os.path.join(DATA, "usda_update.json")      # {day: 0 (Monday)..6 or null = off, tried, since, ok, result}
USDA_HOUR = 4
_usda_lock = threading.Lock()
_usda_running = False


def usda_state(**change):
    with _usda_lock:
        try:
            s = json.load(open(USDA_STATE))
        except (OSError, ValueError):
            s = {"day": 6, "since": time.time()}             # new install: the first check is next Sunday
            change = change or {"day": 6}
        if change:
            s.update(change)
            with open(USDA_STATE + ".tmp", "w") as f:
                json.dump(s, f)
            os.replace(USDA_STATE + ".tmp", USDA_STATE)
        return s


def usda_importing():
    """True while any import runs, also the one entrypoint.sh starts on a new install."""
    if _usda_running:
        return True
    try:
        with open(USDA_DB + ".lock") as f:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return False
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True


def usda_update():
    """Start an update in the background. False = one is already running."""
    global _usda_running
    with _usda_lock:
        if _usda_running:
            return False
        _usda_running = True

    def work():
        global _usda_running
        ok, result = False, "The update did not run."
        try:
            p = subprocess.run([sys.executable, "-m", "app.importer", "--update", "--dl-dir", os.path.join(DATA, "dl"), "--out", USDA_DB],
                               cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            print(p.stdout, flush=True)
            last = (p.stdout.strip().splitlines() or [""])[-1]
            last = re.sub(r"^\d\d:\d\d:\d\d ", "", last)
            ok = p.returncode in (0, 3)
            result = {0: "Updated to the newest USDA data.", 3: "Already up to date."}.get(
                p.returncode, "Update failed: " + last.removeprefix("failed: ")[:200])
        except Exception as e:
            result = f"Update failed: {e}"
        finally:
            try:
                usda_state(tried=time.time(), ok=ok, result=result)
            finally:
                _usda_running = False
    threading.Thread(target=work, daemon=True).start()
    return True


def usda_slot(day, now, step):
    """The latest (step -1) or next (step 1) scheduled time, seen from now."""
    t = now.replace(hour=USDA_HOUR, minute=0, second=0, microsecond=0)
    if step > 0 and t <= now:
        t += timedelta(days=1)
    if step < 0 and t > now:
        t -= timedelta(days=1)
    while t.weekday() != day:
        t += timedelta(days=step)
    return t


def usda_due(s, now):
    if s.get("day") is None:
        return False
    last = max(s.get("tried") or 0, s.get("since") or 0)
    if s.get("tried") and not s.get("ok", True) and now.timestamp() - last > 6 * 3600:
        return True                                          # it failed (offline?): try again before next week
    return last < usda_slot(s["day"], now, -1).timestamp()   # also catches up when the server was off at that time


def usda_scheduler():
    while True:
        try:
            if usda_due(usda_state(), datetime.now()) and not usda_importing():
                usda_update()
        except Exception as e:
            print("USDA schedule:", e, flush=True)
        time.sleep(600)


@app.get("/api/usda")
def usda_status():
    s, busy = usda_state(), usda_importing()
    step = ""
    if busy:
        try:
            step = open(USDA_DB + ".progress").read()
        except OSError:
            step = "starting"
    iso = lambda t: datetime.fromtimestamp(t).isoformat(timespec="minutes") if t else None
    return {"running": busy, "step": step, "day": s.get("day"), "checked": iso(s.get("tried")), "ok": s.get("ok"), "result": s.get("result"),
            "next": usda_slot(s["day"], datetime.now(), 1).isoformat(timespec="minutes") if s.get("day") is not None else None,
            "can_edit": me()["admin"]}


@app.post("/api/usda/update")
def usda_update_now():
    need_admin()
    if usda_importing() or not usda_update():
        raise HTTPException(409, "An update is already running")
    return usda_status()


class UsdaDay(BaseModel):
    day: Optional[int] = None          # 0 = Monday .. 6 = Sunday, null = off


@app.put("/api/usda/schedule")
def usda_schedule(b: UsdaDay):
    need_admin()
    if b.day is not None and not 0 <= b.day <= 6:
        raise HTTPException(400, "bad day")
    usda_state(day=b.day, since=time.time())
    return usda_status()


STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")


def color_cookie(resp, key):
    resp.set_cookie(COLOR_COOKIE, key, max_age=REMEMBER_DAYS * 86400, samesite="lax", path="/")


def static_text(name):
    with open(os.path.join(STATIC_DIR, name), encoding="utf-8") as f:
        return f.read()


@app.get("/icon.svg")
def icon(c: Optional[str] = None):
    return Response(COL.icon(static_text("icon.svg"), c), media_type="image/svg+xml")


@app.get("/manifest.json")
def manifest(c: Optional[str] = None):
    return Response(COL.links(static_text("manifest.json"), c), media_type="application/manifest+json")


def static_version():
    return str(int(max(os.path.getmtime(os.path.join(STATIC_DIR, f)) for f in os.listdir(STATIC_DIR))))


@app.get("/")
@app.get("/index.html")
def index_page():
    """index.html with versioned asset URLs, so a stale cache (browser, WebView, old service worker) can never serve old JS/CSS."""
    db = user_db()
    color = COL.get(load_settings(db).get("color"))["key"]
    db.close()
    html = COL.page(static_text("index.html"), color)
    v = static_version()
    html = html.replace('/app.js"', f'/app.js?v={v}"').replace('/style.css"', f'/style.css?v={v}"')
    resp = Response(html, media_type="text/html", headers={"Cache-Control": "no-cache"})
    color_cookie(resp, color)
    return resp


@app.middleware("http")
async def revalidate_static(request: Request, call_next):
    resp = await call_next(request)
    p = request.url.path
    if request.method == "GET" and "Cache-Control" not in resp.headers and (p.endswith((".js", ".css", ".json", ".svg")) or p == "/sw.js"):
        resp.headers["Cache-Control"] = "no-cache"      # always revalidate (cheap 304), never heuristically cached
    return resp


app.mount("/", StaticFiles(directory=os.path.join(os.path.dirname(__file__), "static"), html=True), name="static")
