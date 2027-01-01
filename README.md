# Fuel

A self-hosted food and nutrition diary for the browser and your phone. Your data stays on your own server.

![Fuel's diary and weekly trends on a phone and a desktop](docs/hero.png)

I made Fuel because I wanted a simple food logger that wasn't a pain to use, and didn't charge for not being a pain.

The food data is the public domain [USDA FoodData Central](https://fdc.nal.usda.gov/), about 1.9 million foods, stored on your server. Searches don't leave it.

There is also an [Android app](https://github.com/latentsorceress/fuel-android) with a fast barcode scanner and step counting. Fuel works fully without it.

*All screenshots show invented data.*

## Features

**Logging**

- Search, scan a barcode, or tap **+** on a food you eat often to log it as you did last time. Search helps with misspelled words.
- Build meals from several foods and log them as one item. Poured 195 g today instead of 200 g? Change it for that entry only; the saved meal and your other days stay as they were. Duplicate a meal to make a variation.
- Copy one item to any day and meal, or copy all of yesterday.
- Add your own foods, or just calories.
- Track water, steps, sleep, measurements and anything else you want to count, with your own one-tap amounts.

![Searching for a food, changing the amounts in a meal, and the nutrient page](docs/logging.png)

**Understanding**

- Calories, macros and about 35 nutrients against your targets. Tap a nutrient to see which foods it came from.
- Trends by week or month for calories, every nutrient, your metrics and weight, compared with the period before.
- A target calculator: Mifflin-St Jeor or Katch-McArdle, your activity and goal, and eight diet styles. Targets can follow your weight as you log it.

![The target calculator in the settings](docs/settings.png)

![Monthly trends, saved meals and the color picker](docs/more.png)

**Living with it**

- Several people on one server, each with their own diary, targets and color.
- 11 colors in light and dark. The icon changes too.
- Installs to your home screen from the browser.
- Optional AI logging: describe or photograph a meal, or photograph a nutrition label. Off by default.

## Install

You need Docker or Podman with Compose, about 2 GB of disk space, and for the first import about 4 GB of free memory.

```bash
git clone https://github.com/latentsorceress/fuel-docker.git
cd fuel-docker
cp env.example .env        # then set FUEL_PASSWORD and your time zone (TZ)
docker compose up -d --build
```

Open <http://localhost:8421> and sign in as `admin` with that password. Without `FUEL_PASSWORD` there is no sign-in, so set it if anyone else can reach the server.

The first start downloads about 450 MB from USDA and builds the food database in the background, which takes about 5 to 15 minutes. Follow it with `docker compose logs -f fuel`. You can already use the diary and your own foods; search works once the import is done.

### Update Fuel

```bash
git pull
./rebuild.sh
```

`rebuild.sh` builds first and only then replaces the running container, so a failed build leaves the old one running.

### Add people

In **Settings → Account** as an admin, or on the server:

```bash
docker compose exec fuel python -m app.users add alice
```

### HTTPS

Put Fuel behind your reverse proxy before you use it outside your network. It speaks plain HTTP on port 8420 inside the container, 8421 on the host. Browsers also allow the camera and microphone only over HTTPS.

If your proxy runs in a container, see [compose.gate.yaml](compose.gate.yaml) for sharing a network with it.

## Your data

Everything is in `./data`:

| Path | What it is |
| --- | --- |
| `fuel.db`, `users/`, `auth.db` | **Back these up.** The first person's diary, everyone else's, and the accounts |
| `usda.db` | The food database. Can be rebuilt |
| `dl/` | USDA downloads. Safe to delete after the import |

The simplest backup is a copy of the whole `data` folder, made while Fuel is stopped.

### Food database updates

USDA publishes new data a few times a year. Fuel checks every Sunday at 4:00 and imports only when there is something new. Change the day, turn it off or update now in **Settings → Database**. The old data stays in use until the new import is complete, and it is kept if anything goes wrong.

### What leaves your server

- Downloads of the USDA data.
- Barcodes that neither USDA nor your own foods know are looked up at [Open Food Facts](https://world.openfoodfacts.org/). Only the barcode is sent. Turn it off with `FUEL_OFF_FALLBACK=false`.
- With AI logging on, what you type or photograph, and the names of your 40 most logged foods, go to the service you chose. With a local model they stay on your server.

## AI logging

Describe a meal, then refine it: "make it 3 eggs", "no butter". The model only recognizes foods and amounts. The nutrition numbers come from the food database, or from the label you photographed, and nothing is saved until you tap **Add**.

Set up one of these, then choose it in **Settings → Preferences**:

| Service | Cost | Setup |
| --- | --- | --- |
| Local model with Ollama | Free | `docker compose --profile ollama up -d`, then `docker compose exec ollama ollama pull qwen2.5:7b` (and `qwen2.5vl:7b` for photos) |
| Claude API | Pay per use, with a monthly cap (`FUEL_AI_MONTHLY_CAP_USD`, $1 by default) | Set `ANTHROPIC_API_KEY` in `.env` |
| Your own Claude plan | Uses your plan's limits | Set `FUEL_AI_BRIDGE_TOKEN` (any long random text) and `FUEL_CLAUDE_DIR` (your signed-in `.claude` folder) in `.env`, then run `./rebuild.sh` |

The last one runs the `claude` command in a separate container that only Fuel can reach. It gets read and write access to that folder so it can renew your sign-in, but your past sessions and memory are hidden from it.

## Android app

[Fuel for Android](https://github.com/latentsorceress/fuel-android) is optional. Download it from its [releases page](https://github.com/latentsorceress/fuel-android/releases); **Settings → Preferences** links there too, and shows the version on the phone.

## Good to know

- Branded foods list only what is on their label, so vitamins and minerals come out too low for them.
- USDA gives no density for drinks and other foods sold by volume, so 1 mL counts as 1 g. That is fine for most drinks and rough for oils.
- Fuel is a diary, not medical advice.

## Development

A FastAPI and SQLite server in `app/`, and a web page in plain JavaScript in `app/static/` with no build step. The JSON API is under `/api`; FastAPI lists it at `/docs`.

Colors live in `app/colors.py`. After adding one, run `icons.py` in the Android repository and build a new APK, because Android can only switch between icons that are built into an app.

## Credits

Food data: U.S. Department of Agriculture, Agricultural Research Service, [FoodData Central](https://fdc.nal.usda.gov/). Barcode fallback: [Open Food Facts](https://world.openfoodfacts.org/), available under the [Open Database License](https://opendatacommons.org/licenses/odbl/1-0/). Fuel is not affiliated with either.

## License

[MIT](LICENSE).

## Support

If Fuel is useful to you, you can [buy me a coffee on Ko-fi](https://ko-fi.com/latentsorceress).
