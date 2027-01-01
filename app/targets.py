"""Daily target calculator.

Energy: Mifflin-St Jeor BMR (or Katch-McArdle when body fat is given) x activity factor = TDEE,
then a goal adjustment (7700 kcal per kg of body weight change), clamped to sane limits.
Macros: protein by g/kg, fat as a share of calories, carbohydrate takes the rest, unless a diet style (keto,
low carb, paleo, low fat, ...) sets its own split.
Micronutrients: US/Canada DRI (RDA or AI) by sex and age band.
These are estimates for healthy adults, not medical advice.
"""

ACTIVITY = {
    "sedentary": (1.2, "Little or no exercise, desk job"),
    "light": (1.375, "Light exercise 1-3 days a week"),
    "moderate": (1.55, "Moderate exercise 3-5 days a week"),
    "very": (1.725, "Hard exercise 6-7 days a week"),
    "extra": (1.9, "Very hard exercise plus a physical job"),
}
KCAL_PER_KG = 7700.0
DEFAULT_RATE = {"lose": 0.5, "gain": 0.25, "maintain": 0.0}          # kg per week
PROTEIN_G_PER_KG = {"lose": 2.0, "maintain": 1.6, "gain": 1.8}


def bmr(sex, kg, cm, age, body_fat=None):
    if body_fat:
        lean = kg * (1 - body_fat / 100.0)
        return 370 + 21.6 * lean, "Katch-McArdle"
    return 10 * kg + 6.25 * cm - 5 * age + (5 if sex == "male" else -161), "Mifflin-St Jeor"


def micros(sex, age):
    """RDA/AI per day. Keys match app.nutrients."""
    m = sex == "male"
    older = age >= 51
    return {
        "calcium": 1200 if (not m and older) or (m and age >= 71) else 1000,
        "iron": 8 if (m or older) else 18,
        "magnesium": (400 if age < 31 else 420) if m else (310 if age < 31 else 320),
        "phosphorus": 700,
        "zinc": 11 if m else 8,
        "copper": 0.9,
        "manganese": 2.3 if m else 1.8,
        "selenium": 55,
        "potassium": 3400 if m else 2600,
        "vita": 900 if m else 700,
        "vitc": 90 if m else 75,
        "vitd": 20 if age >= 71 else 15,
        "vite": 15,
        "vitk": 120 if m else 90,
        "b1": 1.2 if m else 1.1,
        "b2": 1.3 if m else 1.1,
        "b3": 16 if m else 14,
        "b6": (1.7 if m else 1.5) if older else 1.3,
        "folate": 400,
        "b12": 2.4,
        "choline": 550 if m else 425,
    }


# Diet styles. protein_ppk = g per kg body weight; carbs_g = fixed grams; carbs_pct / fat_pct = share of calories;
# split = (protein, carbs, fat) percent of calories. Anything left unset falls back to the balanced default.
DIETS = {
    "balanced": {"label": "Balanced", "desc": "Moderate protein, 28% fat, the rest carbs"},
    "high_protein": {"label": "High protein", "desc": "2 g/kg protein (2.2 when cutting), 25% fat", "protein_ppk": 2.0, "cut_ppk": 2.2, "fat_pct": 25},
    "low_carb": {"label": "Low carb", "desc": "About 25% of calories from carbs, around 100 to 130 g", "carbs_pct": 25, "protein_ppk": 1.8,
                 "satfat_pct": 10, "addsugar_pct": 3},
    "keto": {"label": "Keto", "desc": "25 g carbs, moderate protein, the rest fat", "carbs_g": 25, "protein_ppk": 1.6,
             "satfat_pct": 12, "addsugar_pct": 0.5,
             "note": "Keto sets total carbs at 25 g; subtract fiber for net carbs. Many people on keto need extra sodium, potassium and magnesium, so check with a clinician if you take medication or have kidney, liver or heart conditions."},
    "paleo": {"label": "Paleo", "desc": "30% protein, 30% carbs, 40% fat, no added sugar", "split": (30, 30, 40), "addsugar_pct": 2,
              "note": "Paleo excludes grains, legumes, dairy and refined sugar. Fuel sets the numbers but cannot tell which foods qualify."},
    "low_fat": {"label": "Low fat", "desc": "20% of calories from fat, carbs fill the rest", "fat_pct": 20, "satfat_pct": 7, "protein_ppk": 1.6},
    "mediterranean": {"label": "Mediterranean", "desc": "35% fat (mostly olive oil, fish, nuts), saturated fat under 8%", "fat_pct": 35, "satfat_pct": 8, "protein_ppk": 1.4},
    "high_carb": {"label": "High carb / endurance", "desc": "20% fat, 1.6 g/kg protein, lots of carbs", "fat_pct": 20, "protein_ppk": 1.6},
}


def calc(p):
    """p: sex, age, height_cm, weight_kg, activity, goal, [rate_kg_week, body_fat, protein_g_per_kg, fat_pct]"""
    sex = p.get("sex", "male")
    if sex not in ("male", "female"):
        raise ValueError("sex must be male or female")
    age, cm, kg = float(p["age"]), float(p["height_cm"]), float(p["weight_kg"])
    if not (14 <= age <= 100 and 120 <= cm <= 230 and 30 <= kg <= 300):
        raise ValueError("age, height or weight out of range")
    activity = p.get("activity", "light")
    if activity not in ACTIVITY:
        raise ValueError("bad activity level")
    goal = p.get("goal", "maintain")
    if goal not in DEFAULT_RATE:
        raise ValueError("bad goal")
    bf = p.get("body_fat")
    bf = float(bf) if bf not in (None, "", 0) else None
    if bf is not None and not (3 <= bf <= 60):
        raise ValueError("body fat out of range")

    base, formula = bmr(sex, kg, cm, age, bf)
    factor = ACTIVITY[activity][0]
    tdee = base * factor
    notes = []

    rate = p.get("rate_kg_week")
    rate = float(rate) if rate not in (None, "") else DEFAULT_RATE[goal]
    adj = 0.0
    if goal == "lose":
        adj = -rate * KCAL_PER_KG / 7
        if rate > kg * 0.01:
            notes.append(f"Losing {rate:g} kg/week is more than 1% of body weight per week; slower is easier to sustain.")
        if -adj > tdee * 0.25:
            adj = -tdee * 0.25
            notes.append("Deficit capped at 25% of maintenance so you keep eating enough.")
    elif goal == "gain":
        adj = rate * KCAL_PER_KG / 7
        if adj > tdee * 0.15:
            adj = tdee * 0.15
            notes.append("Surplus capped at 15% of maintenance; faster gain is mostly fat.")
    kcal = tdee + adj
    floor = 1500 if sex == "male" else 1200
    if kcal < floor:
        kcal = floor
        notes.append(f"Raised to the {floor} kcal floor. Eating less than this needs medical supervision.")
    kcal = round(kcal / 10.0) * 10

    diet = p.get("diet") or "balanced"
    if diet not in DIETS:
        raise ValueError("bad diet")
    D = DIETS[diet]
    ppk = float(p.get("protein_g_per_kg") or (D.get("cut_ppk") if goal == "lose" and D.get("cut_ppk") else None)
                or D.get("protein_ppk") or PROTEIN_G_PER_KG[goal])
    fixed_macros = False
    if "split" in D:
        fixed_macros = True
        protein, carbs, fat = (kcal * x / 100.0 / (9.0 if i == 2 else 4.0) for i, x in enumerate(D["split"]))
        protein = max(protein, 0.8 * kg)
    elif "carbs_g" in D or "carbs_pct" in D:
        fixed_macros = True
        carbs = float(D["carbs_g"]) if "carbs_g" in D else kcal * D["carbs_pct"] / 100.0 / 4.0
        protein = ppk * kg
        fat = (kcal - protein * 4 - carbs * 4) / 9.0
        if fat < 0.6 * kg:                  # low calorie target: protein gives way before fat does
            fat = 0.6 * kg
            protein = max((kcal - fat * 9 - carbs * 4) / 4.0, 0.8 * kg)
            notes.append("Protein reduced slightly so fat stays at a healthy minimum at this calorie level.")
    else:
        protein = ppk * kg
        fat_pct = float(p.get("fat_pct") or D.get("fat_pct") or 28) / 100.0
        fat = max(kcal * fat_pct / 9.0, 0.6 * kg)
        carbs = (kcal - protein * 4 - fat * 9) / 4.0
        if carbs < 50:                     # very low calorie targets: trim protein before starving carbs
            carbs = 50.0
            protein = max((kcal - fat * 9 - carbs * 4) / 4.0, 0.8 * kg)
            notes.append("Protein reduced slightly to leave room for carbohydrate at this calorie level.")
    if D.get("note"):
        notes.append(D["note"])

    targets = {
        "kcal": kcal,
        "protein": round(protein),
        "carbs": round(carbs),
        "fat": round(fat),
        "fiber": round(14 * kcal / 1000),
        "satfat": round(D.get("satfat_pct", 10) / 100 * kcal / 9),
        "addsugar": round(D.get("addsugar_pct", 10) / 100 * kcal / 4),
        "chol": 300,
        "sodium": 2300,
        "caffeine": 400,
    }
    targets.update(micros(sex, age))
    return {
        "bmr": round(base), "formula": formula, "activity_factor": factor, "tdee": round(tdee),
        "diet": diet, "adjustment": round(adj), "rate_kg_week": rate if goal != "maintain" else 0.0,
        "macro_split": {"protein_pct": round(protein * 4 / kcal * 100), "carbs_pct": round(carbs * 4 / kcal * 100),
                        "fat_pct": round(fat * 9 / kcal * 100)},
        "targets": targets, "notes": notes,
    }


MACROS = ("kcal", "protein", "carbs", "fat")
FROM_ENERGY = ("fiber", "satfat", "addsugar")             # the other targets that move with body weight


def reweigh(profile, current, kg):
    """Recalculate for a new body weight. Returns (new profile, {key: new value} for what changed, kept by hand?).

    Targets that no longer match what the calculator gave for the old weight were typed in by the user, so they stay.
    Calories and macros have to add up, so one hand-set value there keeps all of them (and what follows from calories).
    Raises like calc() when the profile is incomplete or the weight is out of range."""
    new_profile = {**profile, "weight_kg": kg}
    old, new = calc(profile)["targets"], calc(new_profile)["targets"]
    own = {k for k in MACROS + FROM_ENERGY if current.get(k) != old[k]}
    if own & set(MACROS):
        return new_profile, {}, True
    return new_profile, {k: new[k] for k in MACROS + FROM_ENERGY if k not in own and new[k] != old[k]}, False
