"""Nutrient catalogue: USDA FoodData Central nutrient ids -> display info + default daily targets."""

# key, usda ids (first one found wins), label, unit, group, default daily target (None = no target)
NUTRIENTS = [
    ("kcal",     (1008, 2047, 2048), "Energy",            "kcal", "general", 2000),
    ("protein",  (1003,),            "Protein",           "g",    "general", 100),
    ("carbs",    (1005,),            "Carbs",             "g",    "general", 250),
    ("fat",      (1004,),            "Fat",               "g",    "general", 70),
    ("fiber",    (1079,),            "Fiber",             "g",    "carbs",   30),
    ("sugar",    (2000,),            "Sugars",            "g",    "carbs",   None),
    ("addsugar", (1235,),            "Added sugars",      "g",    "carbs",   50),
    ("satfat",   (1258,),            "Saturated fat",     "g",    "fats",    22),
    ("transfat", (1257,),            "Trans fat",         "g",    "fats",    None),
    ("monofat",  (1292,),            "Monounsaturated",   "g",    "fats",    None),
    ("polyfat",  (1293,),            "Polyunsaturated",   "g",    "fats",    None),
    ("chol",     (1253,),            "Cholesterol",       "mg",   "fats",    300),
    ("water",    (1051,),            "Water",             "g",    "general", None),
    ("caffeine", (1057,),            "Caffeine",          "mg",   "general", 400),
    ("sodium",   (1093,),            "Sodium",            "mg",   "minerals", 2300),
    ("potassium",(1092,),            "Potassium",         "mg",   "minerals", 3400),
    ("calcium",  (1087,),            "Calcium",           "mg",   "minerals", 1300),
    ("iron",     (1089,),            "Iron",              "mg",   "minerals", 18),
    ("magnesium",(1090,),            "Magnesium",         "mg",   "minerals", 420),
    ("phosphorus",(1091,),           "Phosphorus",        "mg",   "minerals", 1250),
    ("zinc",     (1095,),            "Zinc",              "mg",   "minerals", 11),
    ("copper",   (1098,),            "Copper",            "mg",   "minerals", 0.9),
    ("manganese",(1101,),            "Manganese",         "mg",   "minerals", 2.3),
    ("selenium", (1103,),            "Selenium",          "ug",   "minerals", 55),
    ("vita",     (1106,),            "Vitamin A",         "ug",   "vitamins", 900),
    ("vitc",     (1162,),            "Vitamin C",         "mg",   "vitamins", 90),
    ("vitd",     (1114,),            "Vitamin D",         "ug",   "vitamins", 20),
    ("vite",     (1109,),            "Vitamin E",         "mg",   "vitamins", 15),
    ("vitk",     (1185,),            "Vitamin K",         "ug",   "vitamins", 120),
    ("b1",       (1165,),            "Thiamin (B1)",      "mg",   "vitamins", 1.2),
    ("b2",       (1166,),            "Riboflavin (B2)",   "mg",   "vitamins", 1.3),
    ("b3",       (1167,),            "Niacin (B3)",       "mg",   "vitamins", 16),
    ("b6",       (1175,),            "Vitamin B6",        "mg",   "vitamins", 1.7),
    ("folate",   (1190,),            "Folate",            "ug",   "vitamins", 400),
    ("b12",      (1178,),            "Vitamin B12",       "ug",   "vitamins", 2.4),
    ("choline",  (1180,),            "Choline",           "mg",   "vitamins", 550),
]

KEYS = [n[0] for n in NUTRIENTS]
# usda nutrient id -> key (an id may map to a key; energy has fallbacks resolved at import time)
ID_TO_KEY = {}
for key, ids, *_ in NUTRIENTS:
    for i in ids:
        ID_TO_KEY.setdefault(i, key)
WANTED_IDS = set(ID_TO_KEY)


def meta():
    return [
        {"key": k, "label": l, "unit": u, "group": g, "target": t}
        for k, _ids, l, u, g, t in NUTRIENTS
    ]


def default_targets():
    return {k: t for k, _ids, _l, _u, _g, t in NUTRIENTS if t is not None}
