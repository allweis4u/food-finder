# Food Finder

[繁體中文](README.zh-TW.md)

A local web app for deciding where to eat near work in Taiwan. It keeps its own list of shops,
menus and prices, and uses an AI step to fill in what the crawler could not find.

FastAPI, Jinja2, plain JavaScript and SQLite. Runs on your own machine.

![Shops found in the area, sorted by rating and number of reviews](docs/results.png)

![Drawing the area to search on a map](docs/area-map.png)

Both screenshots are demo mode: the shops and ratings are made up, and the map shows the default example area in Taichung.

## The AI part

Lunch prices are mostly in photos of menus and in blog posts, so a crawler alone misses them.
A language model can read both, but it can also misread a digit or pick the wrong branch.
The model therefore only proposes, and ordinary code decides what gets saved:

1. **Search.** The model returns up to three source URLs for one shop, in a fixed JSON schema.
2. **Fetch.** The app downloads those pages itself. A page is dropped unless its title carries
   the shop's name and its text carries the same street address.
3. **Read.** The model gets the fetched text and images, with web search and shell tools
   turned off, and returns dish names, prices and which page each came from.
4. **Check.** For prices read from text, the dish and its price must appear together on that
   page. Prices read from a photo are tied to that menu image, so a person can compare them.
5. **Keep the history.** Accepted data is stored as a new version with its source link. Manual
   edits always win over crawled or AI data.

Web pages are treated as untrusted input throughout. If the model is offline, not signed in or
fails, the crawler's results are kept and the shop is simply left without a price.

Known limit: a price misread from a photo cannot be caught by code, and there is no measured
accuracy figure yet.

Where to look:

| File | What it does |
|---|---|
| `price_review_worker.py` | Prompts, schemas and the calls to the model |
| `app/evidence.py` | Fetching sources and checking the model's answers against them |
| `app/enrich.py`, `app/price_review.py` | Task queue, batch limits and failure handling |
| `app/scanner.py`, `app/geo.py` | Covering a drawn area with search circles, resumable |

## Run it

Needs Docker. No API key is required: without one it starts in demo mode with made-up shops.

```sh
docker compose up -d --build
```

Open http://127.0.0.1:8002 . The shop list starts empty; in demo mode the made-up shops are
in the sample area under *我的區域* (My areas).

For real shops, copy `.env.example` to `.env` and set `GOOGLE_PLACES_API_KEY`. Google may charge
for these requests; the app has its own request caps, described in the Chinese README.

The AI step is optional and uses the [Codex CLI](https://developers.openai.com/codex/cli/) with
your own login:

```sh
docker compose --profile ai up -d --build
docker compose exec ai codex login --device-auth
```

## Tests

```sh
pip install -r requirements-dev.txt
python -m pytest -q
```

The tests use mock APIs. They need no keys and send no paid requests.

## How it was built

Written with AI coding tools (Claude Code).

## License

[MIT](LICENSE). Leaflet, in `app/static/vendor/leaflet/`, has its own BSD 2-Clause license.
