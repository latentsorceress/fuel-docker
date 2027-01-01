"""Build /data/usda.db from the USDA FoodData Central bulk CSV zips.

Usage: python -m app.importer [--dl-dir DIR] [--out FILE] [--update]
--update: do nothing unless USDA has published newer files than the ones in the database (exit code 3 = up to date).
Downloads the zips into --dl-dir (skipped when present), then rebuilds the database
into a temp file and atomically swaps it in, so the running app is never left half-imported.
"""
import argparse
import csv
import fcntl
import io
import json
import os
import re
import sqlite3
import sys
import time
import urllib.request
import zipfile

from .nutrients import ID_TO_KEY, WANTED_IDS

BASE = "https://fdc.nal.usda.gov/fdc-datasets/"
# (source tag, file prefix, priority: lower = ranked higher)
DATASETS = [
    ("foundation", "FoodData_Central_foundation_food_csv_2026-10-29.zip", 0),
    ("sr_legacy",  "FoodData_Central_sr_legacy_food_csv_2018-04.zip", 1),
    ("survey",     "FoodData_Central_survey_food_csv_2024-10-31.zip", 2),
    ("branded",    "FoodData_Central_branded_food_csv_2026-10-29.zip", 3),
]

csv.field_size_limit(sys.maxsize)

SCHEMA = """
CREATE TABLE foods (
  fdc_id INTEGER PRIMARY KEY,
  source TEXT NOT NULL,
  prio INTEGER NOT NULL,
  description TEXT NOT NULL,
  brand TEXT,
  barcode TEXT,
  barcode_n TEXT,
  per100 TEXT NOT NULL,          -- JSON {nutrient key: amount per 100 g}
  servings TEXT NOT NULL         -- JSON [{"label":..., "grams":...}], first = default
);
CREATE INDEX foods_barcode_n ON foods(barcode_n);
CREATE VIRTUAL TABLE foods_fts USING fts5(description, brand, content='foods', content_rowid='fdc_id', tokenize='porter unicode61 remove_diacritics 2');
CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);
"""


PROGRESS = None         # file that holds the current step, for the web page


def progress(msg):
    if PROGRESS:
        with open(PROGRESS, "w") as f:
            f.write(msg)


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)
    progress(" ".join(str(x) for x in a))


def discover_latest(strict=False):
    """Look up current file names on the USDA download page; fall back to the pinned names on any failure (strict: raise)."""
    try:
        req = urllib.request.Request("https://fdc.nal.usda.gov/download-datasets", headers={"User-Agent": "fuel-importer"})
        html = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "replace")
    except Exception as e:
        if strict:
            raise RuntimeError(f"could not reach the USDA download page ({e})")
        log("could not read download page, using pinned files:", e)
        return DATASETS
    out = []
    for source, pinned, prio in DATASETS:
        prefix = re.sub(r"_\d{4}-\d{2}(-\d{2})?\.zip$", "", pinned)
        found = sorted(set(re.findall(re.escape(prefix) + r"_\d{4}-\d{2}(?:-\d{2})?\.zip", html)))
        if strict and not found:
            raise RuntimeError(f"the USDA download page no longer lists the {source} file")
        out.append((source, found[-1] if found else pinned, prio))
    return out


def installed_files(out, dl_dir):
    """{source: zip name} the current database was built from. Databases from before this was recorded: the zips on disk."""
    if not os.path.exists(out):
        return {}
    db = sqlite3.connect(f"file:{out}?mode=ro", uri=True)
    r = db.execute("SELECT v FROM meta WHERE k='files'").fetchone()
    db.close()
    if r:
        return json.loads(r[0])
    have = os.listdir(dl_dir) if os.path.isdir(dl_dir) else []
    res = {}
    for source, pinned, _ in DATASETS:
        prefix = re.sub(r"_\d{4}-\d{2}(-\d{2})?\.zip$", "", pinned)
        mine = sorted(n for n in have if n.startswith(prefix) and n.endswith(".zip"))
        if mine:
            res[source] = mine[-1]
    return res


def check_counts(db, out):
    """Refuse a new database that lost a large part of a dataset (a broken or changed USDA file)."""
    if not os.path.exists(out):
        return
    old = sqlite3.connect(f"file:{out}?mode=ro", uri=True)
    before = dict(old.execute("SELECT source, COUNT(*) FROM foods GROUP BY source"))
    old.close()
    now = dict(db.execute("SELECT source, COUNT(*) FROM foods GROUP BY source"))
    for s, n in before.items():
        if now.get(s, 0) < n * 0.6:
            raise RuntimeError(f"the new {s} data has only {now.get(s, 0)} foods, was {n}; kept the current database")


def fetch(name, dl_dir):
    path = os.path.join(dl_dir, name)
    if os.path.exists(path) and os.path.getsize(path) > 0:
        return path
    os.makedirs(dl_dir, exist_ok=True)
    log("downloading", name)
    tmp = path + ".part"
    req = urllib.request.Request(BASE + name, headers={"User-Agent": "fuel-importer"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
            size, got, shown = int(r.headers.get("Content-Length") or 0), 0, 0
            while chunk := r.read(1 << 20):
                f.write(chunk)
                got += len(chunk)
                if size and time.time() - shown > 1:
                    shown = time.time()
                    progress(f"downloading {got * 100 // size}% of {size >> 20 or 1} MB")
        if size and got != size:
            raise RuntimeError(f"download of {name} was cut off")
        zipfile.ZipFile(tmp).close()                      # not a zip (an error page): fails here, before it is kept
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    os.replace(tmp, path)
    return path


def rows(zf, member_suffix):
    """Yield dict rows from the first CSV in the zip whose name ends with member_suffix."""
    for n in zf.namelist():
        if os.path.basename(n) == member_suffix:
            with zf.open(n) as raw:
                yield from csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8", newline=""))
            return
    return


def norm_barcode(code):
    return re.sub(r"\D", "", code or "").lstrip("0")


def fnum(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def fmt_amount(a):
    a = fnum(a)
    if a is None or a <= 0:
        return "1"
    if abs(a - round(a)) < 1e-6:
        return str(int(round(a)))
    return f"{a:.2f}".rstrip("0").rstrip(".")


def clean(s):
    return re.sub(r"\s+", " ", (s or "").strip())


def portion_rank(p):
    """Order portions so the most natural 'one of it' serving is the default."""
    l = p["label"].lower()
    if re.search(r"\b(medium|regular)\b", l):
        return 0
    if re.search(r"\b(each|item|piece|slice|unit|serving|egg|fruit|cookie|bar|patty|link|fillet|breast|thigh|can|bottle|packet|container)\b", l) and not re.search(r"\b(large|small|extra|mini|jumbo|big)\b", l):
        return 1
    if re.search(r"\b(cup|tbsp|tablespoon|tsp|teaspoon|oz|ounce|fl oz)\b", l):
        return 2
    return 3


def import_dataset(db, source, zip_path, prio):
    log(f"[{source}] reading", os.path.basename(zip_path))
    zf = zipfile.ZipFile(zip_path)
    branded = source == "branded"

    # 1. foods
    foods = {}
    for r in rows(zf, "food.csv"):
        if r["data_type"] not in ("foundation_food", "sr_legacy_food", "survey_fndds_food", "branded_food"):
            continue
        d = clean(r["description"])
        foods[int(r["fdc_id"])] = d.title() if d.isupper() else d
    log(f"[{source}] {len(foods)} foods")

    # 2. branded details
    brand, barcode, serving = {}, {}, {}
    if branded:
        for r in rows(zf, "branded_food.csv"):
            i = int(r["fdc_id"])
            if i not in foods:
                continue
            b = clean(r.get("brand_name") or r.get("brand_owner"))
            brand[i] = b.title() if b.isupper() else b
            barcode[i] = r.get("gtin_upc") or ""
            ss, su = fnum(r.get("serving_size")), (r.get("serving_size_unit") or "").lower()
            hh = clean(r.get("household_serving_fulltext"))
            if ss and ss > 0 and su in ("g", "grm", "ml", "mlt"):
                serving[i] = (ss, su, hh)

    # 3. nutrients -> temp table, then aggregate
    # (the survey/FNDDS file keys nutrients by the old nutrient_nbr, the others by nutrient id)
    nbr_to_id = {}
    if source == "survey":
        for r in rows(zf, "nutrient.csv"):
            nbr = (r.get("nutrient_nbr") or "").strip()
            if re.fullmatch(r"\d+", nbr):                    # ignore fractional numbers like 205.2
                nbr_to_id[int(nbr)] = int(r["id"])
    db.execute("CREATE TEMP TABLE fn(fdc_id INTEGER, nid INTEGER, amt REAL)")
    batch, n = [], 0
    for r in rows(zf, "food_nutrient.csv"):
        nid = int(r["nutrient_id"]) if r["nutrient_id"] else 0
        if nbr_to_id:
            nid = nbr_to_id.get(nid, 0)
        if nid not in WANTED_IDS:
            continue
        i = int(r["fdc_id"])
        if i not in foods:
            continue
        a = fnum(r["amount"])
        if a is None:
            continue
        batch.append((i, nid, a))
        if len(batch) >= 50000:
            db.executemany("INSERT INTO fn VALUES (?,?,?)", batch)
            n += len(batch)
            batch = []
    db.executemany("INSERT INTO fn VALUES (?,?,?)", batch)
    n += len(batch)
    log(f"[{source}] {n} nutrient rows")
    per100 = {}
    for i, nid, a in db.execute("SELECT fdc_id, nid, amt FROM fn"):
        d = per100.setdefault(i, {})
        key = ID_TO_KEY[nid]
        # energy fallback ids (Atwater) must not override a real kcal value
        if key == "kcal" and nid != 1008 and "kcal" in d and d.get("_kcal_id") == 1008:
            continue
        if key == "kcal":
            if nid == 1008 or "kcal" not in d:
                d["kcal"] = a
                d["_kcal_id"] = nid
        else:
            d[key] = a
    db.execute("DROP TABLE fn")

    # 4. portions (non-branded)
    portions = {}
    if not branded:
        units = {r["id"]: r["name"] for r in rows(zf, "measure_unit.csv")}
        for r in rows(zf, "food_portion.csv"):
            if not r.get("fdc_id"):
                continue
            i = int(r["fdc_id"])
            g = fnum(r.get("gram_weight"))
            if i not in foods or not g or g <= 0:
                continue
            amt = fnum(r.get("amount")) or 1
            unit = units.get(r.get("measure_unit_id"), "")
            if unit in ("undetermined", ""):
                unit = ""
            mod = clean(r.get("modifier"))
            if re.fullmatch(r"\d+", mod or ""):          # SR legacy: numeric modifier = measure unit id
                mod = units.get(mod, "")
            desc = clean(r.get("portion_description"))
            tail = " ".join(x for x in (unit, mod if mod != unit else "") if x) or desc
            if re.search(r"quantity not specified|not specified|undetermined", tail, re.I):
                tail = ""
            if not tail:
                label, grams = "1 serving", g / amt
            elif re.match(r"\d", tail):                  # description already carries its own number
                label, grams = tail, g
            else:                                          # normalise to a single unit
                label, grams = f"1 {tail}", g / amt
            portions.setdefault(i, []).append({"label": label, "grams": round(grams, 3)})

    # 5. write
    out = []
    for i, desc in foods.items():
        nutr = per100.get(i)
        if not nutr:
            continue
        nutr.pop("_kcal_id", None)
        if "kcal" not in nutr:
            macros = [nutr.get("protein"), nutr.get("carbs"), nutr.get("fat")]
            if all(m is None for m in macros):
                continue
            nutr["kcal"] = 4 * (nutr.get("protein") or 0) + 4 * (nutr.get("carbs") or 0) + 9 * (nutr.get("fat") or 0)
        if branded:
            sv = []
            if i in serving:
                ss, su, hh = serving[i]
                unit_lbl = "g" if su in ("g", "grm") else "mL"
                base = f"{fmt_amount(ss)} {unit_lbl}"
                hh = re.sub(r"\bMLT\b", "mL", hh, flags=re.I)
                hh = hh.lower() if hh.isupper() else hh
                if hh and re.search(r"\d\s*(g|gr|grams?|ml|oz|fl oz)\b", hh, re.I):
                    label = hh                      # already states the weight/volume
                elif hh and hh.lower() != base.lower():
                    label = f"{hh} ({base})"
                else:
                    label = base
                sv.append({"label": label, "grams": ss})
            sv.append({"label": "100 g", "grams": 100})
        else:
            sv = sorted(portions.get(i, []), key=portion_rank)
            seen = set()
            sv = [p for p in sv if not (p["label"] in seen or seen.add(p["label"]))]
            sv.append({"label": "100 g", "grams": 100})
        bc = barcode.get(i, "")
        out.append((i, source, prio, desc, brand.get(i), bc, norm_barcode(bc) or None,
                    json.dumps({k: round(v, 4) for k, v in nutr.items()}), json.dumps(sv)))
        if len(out) >= 20000:
            db.executemany("INSERT INTO foods VALUES (?,?,?,?,?,?,?,?,?)", out)
            out = []
    db.executemany("INSERT INTO foods VALUES (?,?,?,?,?,?,?,?,?)", out)
    db.commit()
    log(f"[{source}] done")


def main():
    global PROGRESS
    ap = argparse.ArgumentParser()
    ap.add_argument("--dl-dir", default=os.environ.get("FUEL_DL_DIR", "/data/dl"))
    ap.add_argument("--out", default=os.environ.get("FUEL_USDA_DB", "/data/usda.db"))
    ap.add_argument("--only", help="comma separated sources (foundation,sr_legacy,survey,branded)")
    ap.add_argument("--update", action="store_true", help="only import when USDA has newer files")
    a = ap.parse_args()

    lock = open(a.out + ".lock", "w")                     # held until exit; also how the app sees that an import is running
    for attempt in range(5):                              # the app looks at the lock for an instant now and then
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            time.sleep(1)
    else:
        print("another import is already running", flush=True)
        return 4
    PROGRESS = a.out + ".progress"
    if a.update:
        os.nice(10)
    tmp = a.out + ".new"
    try:
        return run(a, tmp)
    except Exception as e:
        log("failed:", e)
        return 1
    finally:
        for p in (tmp, PROGRESS):
            if os.path.exists(p):
                os.remove(p)


def run(a, tmp):
    only = set(a.only.split(",")) if a.only else None
    progress("checking for new USDA files")
    files = discover_latest(strict=a.update)
    if a.update:
        have = installed_files(a.out, a.dl_dir)
        # names carry the release date. never go back to an older one
        files = [(s, max(n, have.get(s, "")), p) for s, n, p in files]
        if all(have.get(s) == n for s, n, _ in files):
            log("up to date")
            return 3
    if os.path.exists(tmp):
        os.remove(tmp)
    db = sqlite3.connect(tmp)
    db.execute("PRAGMA journal_mode=OFF")
    db.execute("PRAGMA synchronous=OFF")
    db.executescript(SCHEMA)
    for source, name, prio in files:
        if only and source not in only:
            continue
        import_dataset(db, source, fetch(name, a.dl_dir), prio)
    if not only:
        check_counts(db, a.out)
    log("building search index")
    db.execute("INSERT INTO foods_fts(rowid, description, brand) SELECT fdc_id, description, COALESCE(brand,'') FROM foods")
    db.execute("INSERT INTO meta VALUES ('imported', ?)", (time.strftime("%Y-%m-%d %H:%M:%S"),))
    db.execute("INSERT INTO meta VALUES ('files', ?)", (json.dumps({s: n for s, n, _ in files if not only or s in only}),))
    db.commit()
    cnt = db.execute("SELECT COUNT(*) FROM foods").fetchone()[0]
    db.execute("VACUUM")
    db.close()
    os.replace(tmp, a.out)
    current = {n for _, n, _ in files}
    for n in os.listdir(a.dl_dir) if not only else []:    # zips of earlier releases
        if re.match(r"FoodData_Central_(foundation|sr_legacy|survey|branded)_food_csv_.*\.zip$", n) and n not in current:
            os.remove(os.path.join(a.dl_dir, n))
    log(f"imported {cnt} foods -> {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
