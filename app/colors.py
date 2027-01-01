"""App colors: one place for the page, the sign-in screen, the web icon and (through the page) the Android app.

A new color also needs a launcher icon in the Android app: run icons.py in the fuel-android repository (it reads this file)
and build a new APK."""
import colorsys

DEFAULT = "green"
RED, ORANGE, ROSE = ("#b91c1c", "#f87171"), ("#a16207", "#fb923c"), ("#9f1239", "#fb7185")
# key: label, light mode accent + tint, dark mode accent + tint, icon background + flame, hue and strength of the grays,
# "over target" color for light + dark mode (not red where the accent is too close to it)
_C = {
    "green":    ("Green",    "#15803d", "#dcfce7", "#4ade80", "#14532d", "#14532d", "#86efac", None, 1,  RED),
    "teal":     ("Teal",     "#0f766e", "#ccfbf1", "#2dd4bf", "#134e4a", "#134e4a", "#5eead4", 175,  1,  RED),
    "blue":     ("Blue",     "#1d4ed8", "#dbeafe", "#60a5fa", "#1e3a8a", "#1e3a8a", "#93c5fd", 218,  1,  RED),
    "purple":   ("Purple",   "#7e22ce", "#f3e8ff", "#c084fc", "#581c87", "#581c87", "#d8b4fe", 272,  1,  RED),
    "pink":     ("Pink",     "#be185d", "#fce7f3", "#f472b6", "#831843", "#831843", "#f9a8d4", 330,  1,  ORANGE),
    "amber":    ("Amber",    "#b45309", "#fef3c7", "#fbbf24", "#78350f", "#78350f", "#fcd34d", 35,   1,  ROSE),
    "gray":     ("Gray",     "#475569", "#e2e8f0", "#cbd5e1", "#334155", "#334155", "#cbd5e1", 215,  .4, RED),
    "lavender": ("Lavender", "#6b5ca5", "#ece8f8", "#c3b5f0", "#3d3560", "#cdc2f2", "#4f4285", 255,  .8, RED),
    "sky":      ("Sky",      "#3b6f93", "#e1eff8", "#a5d0ec", "#24455c", "#b5dbf2", "#2b5876", 203,  .8, RED),
    "sage":     ("Sage",     "#55725a", "#e5eee5", "#b0cfb1", "#344a37", "#c0d8bf", "#3f5c43", 130,  .6, RED),
    "rose":     ("Rose",     "#9a5168", "#f8e6eb", "#edb4c4", "#5a3040", "#f3c6d2", "#7c3a50", 342,  .8, ORANGE),
}
_LIGHT = {"bg": "#f4f7f5", "ink": "#14231b", "mute": "#6b7c72", "line": "#dfe7e2"}
_DARK = {"bg": "#0f1a14", "card": "#17251d", "ink": "#e8f1ec", "mute": "#8da096", "line": "#25382d"}


def _tint(hexv, hue, strength):
    """The green theme's gray, moved to another hue."""
    if hue is None:
        return hexv
    _h, l, s = colorsys.rgb_to_hls(*(int(hexv[i:i + 2], 16) / 255 for i in (1, 3, 5)))
    return "#" + "".join(f"{round(c * 255):02x}" for c in colorsys.hls_to_rgb(hue / 360, l, s * strength))


def get(key):
    key = key if key in _C else DEFAULT
    label, acc, accbg, dacc, daccbg, back, flame, hue, st, over = _C[key]
    lv = {**{k: _tint(v, hue, st) for k, v in _LIGHT.items()}, "acc": acc, "accbg": accbg, "onacc": "#ffffff", "over": over[0]}
    dv = {**{k: _tint(v, hue, st) for k, v in _DARK.items()}, "acc": dacc, "accbg": daccbg, "onacc": _tint("#04210f", hue, st), "over": over[1]}
    css = lambda d: ";".join(f"--{k}:{v}" for k, v in d.items())
    return {"key": key, "label": label, "icon": [back, flame], "bar": daccbg, "light": lv, "dark": dv,
            "css": f":root{{{css(lv)}}}@media (prefers-color-scheme:dark){{:root{{{css(dv)}}}}}"}


ALL = {k: get(k) for k in _C}


def icon(svg, key):
    a, b = ALL[DEFAULT]["icon"], get(key)["icon"]
    return svg.replace(a[0], b[0]).replace(a[1], b[1])


def links(text, key):
    """Point a page or the manifest at this color's icon, and set the browser bar and splash colors."""
    c, base = get(key), ALL[DEFAULT]
    text = text.replace(base["bar"], c["bar"]).replace(base["dark"]["bg"], c["dark"]["bg"])
    return text.replace('"/icon.svg"', f'"/icon.svg?c={c["key"]}"').replace('"/manifest.json"', f'"/manifest.json?c={c["key"]}"')


def page(html, key):
    head, rest = html.split("</head>", 1)          # after the page's own styles, so these win
    return f'{links(head, key)}<style id="color">{get(key)["css"]}</style></head>{rest}'
