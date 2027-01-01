"""AI helpers: turn a described/photographed meal into diary proposals, and read nutrition labels.

Design rule: the model only identifies foods and amounts. Every number shown comes from the local
USDA database (or the label itself for label scans), never from the model's memory.

One LLM call per request, no tool loop, so any of three backends works the same way:
  anthropic   Claude API via the official SDK (cheap small model, monthly spending cap)
  ollama      a local model, free
  claude_cli  the `claude` CLI on the host, reached through tools/claude-bridge.py (uses a Pro subscription)
"""
import json
import os
import re
import time
import urllib.error
import urllib.request

PROVIDERS = ("anthropic", "ollama", "claude_cli")

ANTHROPIC_MODEL = os.environ.get("FUEL_AI_MODEL", "claude-haiku-5-5")      # default; changeable in Settings
# list price per million tokens (in, out). Haiku's is for prompts up to 100K tokens, far above what Fuel sends.
ANTHROPIC_MODELS = {
    "claude-haiku-5-5": {"label": "Haiku 5.5, cheapest", "in": 0.10, "out": 0.50},
    "claude-sonnet-5-5": {"label": "Sonnet 5.5, better at photos", "in": 2.00, "out": 10.00},
    "claude-opus-5-5": {"label": "Opus 5.5, most capable", "in": 4.00, "out": 20.00},
}
CLI_MODELS = {"haiku": "Haiku, cheapest", "sonnet": "Sonnet", "opus": "Opus"}
MONTHLY_CAP = float(os.environ.get("FUEL_AI_MONTHLY_CAP_USD", "1.00"))

OLLAMA_URL = os.environ.get("FUEL_AI_OLLAMA_URL", "http://ollama:11434").rstrip("/")
OLLAMA_MODEL = os.environ.get("FUEL_AI_OLLAMA_MODEL", "qwen2.5:7b")
OLLAMA_VISION_MODEL = os.environ.get("FUEL_AI_OLLAMA_VISION_MODEL", "qwen2.5vl:7b")

BRIDGE_URL = os.environ.get("FUEL_AI_BRIDGE_URL", "").rstrip("/")
BRIDGE_TOKEN = os.environ.get("FUEL_AI_BRIDGE_TOKEN", "")
DEFAULT_CLI_MODEL = os.environ.get("FUEL_AI_CLI_MODEL", "haiku")


class AIError(Exception):
    def __init__(self, msg, status=502):
        super().__init__(msg)
        self.status = status


# ------------------------------------------------------------------ prompts and schemas
MEAL_SYSTEM = (
    "Turn food descriptions or photos into a list of foods eaten. Names and amounts only, never nutrition.\n"
    "One item per food. query: 1-4 plain words a food database matches (e.g. 'egg scrambled', 'bread white toasted'); brand only for packaged products. "
    "amount + unit as the person said it (g, oz, ml, cup, tbsp, tsp, slice, or a count noun like egg or bar); "
    "grams: your estimate of total grams eaten (0 if unknown). Photos: estimate portions conservatively.\n"
    "If a current list is given, apply the message to it and return the full updated list. "
    "ref = index of the current item an entry keeps or changes, else -1. Copy untouched items unchanged.\n"
    "If a list of past foods is given, prefer it: past = number of the past food this most likely is, "
    "even if the person's words are shorter or vaguer (their usual one). If several fit, take the earliest. "
    "past = -1 if none is the same kind of food, or they name a different brand, variety or preparation. Still fill in query.\n"
    "note: only to ask something or flag real doubt, max 10 words; otherwise empty."
)
MEAL_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "ref": {"type": "integer"},
                    "past": {"type": "integer"},
                    "query": {"type": "string"},
                    "brand": {"type": "string"},
                    "amount": {"type": "number"},
                    "unit": {"type": "string"},
                    "grams": {"type": "number"},
                },
                "required": ["ref", "past", "query", "brand", "amount", "unit", "grams"],
                "additionalProperties": False,
            },
        },
        "note": {"type": "string"},
    },
    "required": ["items", "note"],
    "additionalProperties": False,
}

LABEL_SYSTEM = (
    "Transcribe this Nutrition Facts label exactly, numbers per ONE serving as printed; never estimate or convert. "
    "serving_label: the printed household serving ('2/3 cup'). serving_grams: grams or mL in parentheses, 0 if absent. "
    "-1 for anything not printed. Sodium, cholesterol, calcium, iron, potassium in mg."
)
LABEL_FIELDS = ["kcal", "protein", "carbs", "fat", "fiber", "sugar", "addsugar", "satfat", "transfat",
                "chol", "sodium", "potassium", "calcium", "iron"]
LABEL_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "brand": {"type": "string"},
        "serving_label": {"type": "string"},
        "serving_grams": {"type": "number"},
        **{k: {"type": "number"} for k in LABEL_FIELDS},
    },
    "required": ["name", "brand", "serving_label", "serving_grams"] + LABEL_FIELDS,
    "additionalProperties": False,
}


# ------------------------------------------------------------------ providers
def _json_from_text(text):
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except ValueError:
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            return json.loads(m.group(0))
        raise AIError("model did not return JSON")


def _post(url, payload, headers=None, timeout=120):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise AIError(f"{url.split('/')[2]} returned {e.code}: {e.read()[:200].decode('utf-8', 'replace')}")
    except Exception as e:
        raise AIError(f"cannot reach {url.split('/')[2]}: {e}")


def call_anthropic(system, text, images, schema, model=None, vision=None):
    model = model if model in ANTHROPIC_MODELS else ANTHROPIC_MODEL
    price = ANTHROPIC_MODELS.get(model, ANTHROPIC_MODELS['claude-haiku-5-5'])
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise AIError("ANTHROPIC_API_KEY is not set", 503)
    try:
        import anthropic
    except ImportError:
        raise AIError("the anthropic package is not installed in this image", 503)
    client = anthropic.Anthropic(api_key=key, max_retries=1, timeout=60.0)
    content = [{"type": "image", "source": {"type": "base64", "media_type": i["mime"], "data": i["data"]}} for i in images]
    content.append({"type": "text", "text": text or "Identify the food in the image."})
    extra = {}                                          # plain extraction: switch reasoning off where the model allows it
    if "haiku" in model:
        extra["thinking"] = {"type": "disabled"}
    elif "sonnet" in model:
        extra["thinking"] = {"type": "between_tools"}
    try:                                                # Opus always thinks; effort "low" keeps that small
        r = client.messages.create(
            model=model, max_tokens=2000, system=system,
            messages=[{"role": "user", "content": content}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}}, **extra,
        )
    except anthropic.APIStatusError as e:
        raise AIError(f"Anthropic API error {e.status_code}: {getattr(e, 'message', e)}")
    except anthropic.APIConnectionError as e:
        raise AIError(f"cannot reach the Anthropic API: {e}")
    if r.stop_reason == "refusal":
        raise AIError("the model declined this request")
    out = "".join(b.text for b in r.content if getattr(b, "type", "") == "text")
    cost = r.usage.input_tokens * price['in'] / 1e6 + r.usage.output_tokens * price['out'] / 1e6
    return _json_from_text(out), {"in": r.usage.input_tokens, "out": r.usage.output_tokens, "cost": cost}


def call_ollama(system, text, images, schema, model=None, vision=None):
    model = (vision or OLLAMA_VISION_MODEL) if images else (model or OLLAMA_MODEL)
    msg = {"role": "user", "content": text or "Identify the food in the image."}
    if images:
        msg["images"] = [i["data"] for i in images]
    r = _post(f"{OLLAMA_URL}/api/chat", {
        "model": model, "stream": False, "format": schema,
        "options": {"temperature": 0},
        "messages": [{"role": "system", "content": system}, msg],
    }, timeout=300)
    out = (r.get("message") or {}).get("content", "")
    return _json_from_text(out), {"in": r.get("prompt_eval_count", 0), "out": r.get("eval_count", 0), "cost": 0.0}


def call_bridge(system, text, images, schema, model=None, vision=None):
    if not BRIDGE_URL or not BRIDGE_TOKEN:
        raise AIError("FUEL_AI_BRIDGE_URL / FUEL_AI_BRIDGE_TOKEN are not set", 503)
    r = _post(f"{BRIDGE_URL}/complete", {"system": system, "text": text, "images": images, "schema": schema,
                                 "model": model if model in CLI_MODELS else DEFAULT_CLI_MODEL},
              headers={"X-Token": BRIDGE_TOKEN}, timeout=180)
    if "error" in r:
        raise AIError(r["error"])
    return _json_from_text(r["text"]), {"in": r.get("in", 0), "out": r.get("out", 0), "cost": 0.0}


CALLERS = {"anthropic": call_anthropic, "ollama": call_ollama, "claude_cli": call_bridge}


_avail = {"t": 0.0, "v": None}


def available():
    """Cheap config check per provider (no model calls). Probed in parallel, cached for 30 s."""
    import concurrent.futures
    if _avail["v"] and time.time() - _avail["t"] < 30:
        return _avail["v"]

    def ping(url, headers=None):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=0.8) as r:
                return r.status == 200
        except Exception:
            return False

    def done(f):                       # a slow DNS lookup must not hold the page up
        try:
            return f.result(timeout=1.2) if f else False
        except Exception:
            return False

    ex = concurrent.futures.ThreadPoolExecutor(2)
    o = ex.submit(ping, f"{OLLAMA_URL}/api/tags")
    c = ex.submit(ping, f"{BRIDGE_URL}/health", {"X-Token": BRIDGE_TOKEN}) if BRIDGE_URL and BRIDGE_TOKEN else None
    out = {"anthropic": bool(os.environ.get("ANTHROPIC_API_KEY")), "ollama": done(o), "claude_cli": done(c)}
    ex.shutdown(wait=False)
    _avail.update(t=time.time(), v=out)
    return out


def complete(provider, system, text, images, schema, model=None, vision=None):
    if provider not in CALLERS:
        raise AIError("no AI provider selected", 503)
    return CALLERS[provider](system, text, images, schema, model, vision)


def ollama_installed():
    if not available()["ollama"]:
        return []
    try:
        with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=1.5) as r:
            return sorted(m["name"] for m in json.load(r).get("models", []))
    except Exception:
        return []


# ------------------------------------------------------------------ grounding in the food database
UNIT_ALIASES = {
    "g": ("g",), "gram": ("g",), "grams": ("g",),
    "oz": ("oz",), "ounce": ("oz",), "ounces": ("oz",),
    "ml": ("ml",), "milliliter": ("ml",), "l": ("l",),
    "fl oz": ("floz",), "floz": ("floz",),
    "tbsp": ("tbsp", "tablespoon"), "tablespoon": ("tbsp", "tablespoon"), "tablespoons": ("tbsp", "tablespoon"),
    "tsp": ("tsp", "teaspoon"), "teaspoon": ("tsp", "teaspoon"), "teaspoons": ("tsp", "teaspoon"),
    "cup": ("cup",), "cups": ("cup",),
}
GENERIC_UNITS = {"serving", "servings", "portion", "piece", "pieces", "item", "items", "each", ""}


def _leading_number(label):
    m = re.match(r"\s*(\d+(?:\.\d+)?)(?:\s+(\d+)/(\d+))?|\s*(\d+)/(\d+)", label)
    if not m:
        return 1.0
    if m.group(4):
        return int(m.group(4)) / int(m.group(5))
    n = float(m.group(1))
    if m.group(2):
        n += int(m.group(2)) / int(m.group(3))
    return n or 1.0


def choose_serving(food, amount, unit, grams_est):
    """Pick (serving, qty) for the amount the model heard. Falls back to the food's default serving."""
    servings = food["servings"]
    default = food["default"]
    unit = (unit or "").lower().strip().rstrip(".")
    amount = amount if amount and amount > 0 else 1.0

    one_g = next((s for s in servings if s["label"] == "1 g"), {"label": "1 g", "grams": 1})
    if unit in ("g", "gram", "grams"):
        return one_g, round(amount, 1)
    if unit in ("oz", "ounce", "ounces") and not any(re.search(r"\boz\b", s["label"], re.I) for s in servings):
        return one_g, round(amount * 28.35)
    if unit in ("ml", "milliliter"):
        return one_g, round(amount)
    if unit in ("fl oz", "floz") and not any(re.search(r"fl oz", s["label"], re.I) for s in servings):
        return one_g, round(amount * 29.57)

    words = UNIT_ALIASES.get(unit, (unit,)) if unit not in GENERIC_UNITS else ()
    for w in words:
        if not w:
            continue
        pat = re.compile(r"\b" + re.escape(w) + r"s?\b", re.I)
        for s in servings:
            if s["label"] != "100 g" and pat.search(s["label"]):
                return s, round(amount / _leading_number(s["label"]), 3)

    if grams_est and grams_est > 0:                                  # no matching portion: log the weight estimate
        return one_g, round(grams_est)
    return default, round(amount, 3)


def ground_items(items, search_fn, get_food_fn, past=()):
    """items from the model -> proposals backed by real database entries.
    past: food ids logged before, numbered as they were shown to the model; its pick wins over the search."""
    out = []
    for it in items[:15]:
        q = (it.get("query") or "").strip()
        if not q:
            continue
        brand = (it.get("brand") or "").strip()
        results = []
        if brand:
            results = search_fn(f"{brand} {q}")["results"][:8]
        if not results:
            results = search_fn(q)["results"][:8]
        words = q.split()
        if not brand and len(words) > 2 and (not results or results[0].get("source") == "branded"):
            shorter = search_fn(" ".join(words[:2]))["results"][:8]      # "coffee brewed black" -> "coffee brewed"
            if shorter and shorter[0].get("source") != "branded":
                results = shorter
        prop = {"ref": it.get("ref", -1), "heard": q, "amount": it.get("amount"), "unit": it.get("unit"), "grams_est": it.get("grams")}
        food, n = None, it.get("past")
        if isinstance(n, int) and 0 <= n < len(past):
            food = get_food_fn(past[n])                                  # None if a custom food was deleted since
            if food:                                                     # search hits stay as alternatives
                others = [r for r in results if r["id"] != past[n]]
                if not others:
                    others = [r for r in search_fn(words[0])["results"][:8] if r["id"] != past[n]]
                results = [None] + others
        if not food and not results:
            prop["food"] = None
            out.append(prop)
            continue
        food = food or get_food_fn(results[0]["id"])
        serving, qty = choose_serving(food, it.get("amount"), it.get("unit"), it.get("grams"))
        prop.update({"food": food, "serving_label": serving["label"], "serving_grams": serving["grams"], "qty": qty,
                     "alternatives": results[1:8]})
        out.append(prop)
    return out


def clean_label(d):
    """Model output -> custom-food draft: -1 means 'not on the label' and becomes absent."""
    nutr = {k: float(d[k]) for k in LABEL_FIELDS if d.get(k) is not None and float(d[k]) >= 0}
    return {
        "name": (d.get("name") or "").strip(), "brand": (d.get("brand") or "").strip(),
        "serving_label": (d.get("serving_label") or "1 serving").strip(),
        "serving_grams": float(d["serving_grams"]) if d.get("serving_grams") and float(d["serving_grams"]) > 0 else None,
        "nutrients": nutr,
    }


def month_start():
    return time.strftime("%Y-%m-01")
