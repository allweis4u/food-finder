# Food Finder

[![Tests](https://github.com/allweis4u/food-finder/actions/workflows/tests.yml/badge.svg)](https://github.com/allweis4u/food-finder/actions/workflows/tests.yml)

[繁體中文](README.zh-TW.md)

Ask "noodles under 150 within 300 metres" and get shops you can trust: the model decides what to look up,
and ordinary code checks the answer before you see it.

- **Agent with limits.** Three read-only tools, also available over MCP. The model has no web, file or shell access.
- **Checked answers.** A shop it never looked up, or a price not in the data, sends the answer back. If it fails twice, the text is withheld.
- **Measured.** 35 questions scored by fixed rules; 18 were held out, and all 18 passed on the first run. [Results and caveats](#evaluation).

A local web app for finding lunch near work in Taiwan, built with Python, FastAPI, SQLite and plain JavaScript.

![Asking for noodles under NT$150 within 300 metres: the lookups it made, its answer and two shops](docs/assistant.png)

![Shops found in the area, sorted by rating and number of reviews](docs/results-en.png)

![Drawing the area to search on a map](docs/area-map-en.png)

All screenshots use made-up shops and ratings. The map shows the default example area in Taichung.

The interface comes in English and Traditional Chinese. It follows your browser, and the EN/中文 button switches
it. Shop names, addresses and menus stay as they are. Terms are kept consistent by [docs/glossary.md](docs/glossary.md).

## How an answer is made

```mermaid
flowchart TD
    Q[Question] --> M[Model chooses a lookup]
    M -->|search_shops, get_shop, catalog_overview| S[Site runs the tool and records the result]
    S --> M
    M --> A[Draft answer]
    A --> C{Every shop and price<br>in the recorded results?}
    C -->|Yes| OK[Show the text, with cards built from the database]
    C -->|No, first time| M
    C -->|No, again| D[Hide the text, show stored shop data only]
```

## The assistant

Ask at `/ask` in English or Chinese and it answers in the same language, for example "noodles under 150 within 300 metres", and follow up with "what else is
on that menu?". The model decides which lookups to make, and whether to loosen them and try again.
Code decides what reaches the screen:

- **Three read-only tools.** `search_shops`, `get_shop` and `catalog_overview`. The model has no
  web, file or shell access while answering.
- **The site runs the tools**, so it has its own record of what was looked up for each question.
  An answer that recommends a shop never returned, or states a price not in the data, is sent back
  once with the reasons. If it fails again, the wording is withheld and only the stored shop data
  is shown.
- **Names, prices and distances on the cards come from the database**, not from the model's text.
- **A budget applies to the dish you asked about.** A shop with NT$40 rice and NT$200 noodles is
  not a match for "noodles under 100".
- **MCP.** The same tools work in other MCP clients:
  `claude mcp add food -- python /path/to/food-finder/food_mcp.py`

The tool-calling loop itself is run by the Claude Code CLI. The tools, the MCP server, the
question queue, the answer checks and the evaluation are in this repo.

### Evaluation

35 questions over 25 made-up shops, scored by fixed rules rather than by another model.
18 of them were held out while the prompt and code were written.

| Model | Development | Held out, first run | Median time |
|---|---|---|---|
| Claude Sonnet 5.6 (default) | 17/17 | 18/18 | 6 s |
| Claude Haiku 5.5 | 15/16 | 18/18 | 5-6 s |

After the prompt was changed to answer in the language of the question, Sonnet was run again on
2026-12-28: 17/17 and 18/18, median 7 s. All 35 questions are in Chinese, so English is not measured.

A perfect score on a small set written by one author shows the basics work, not that every answer
will be good. Only shop ids and prices are checked; opinions such as "a bit special" are the
model's own. Trying it on a real list also exposed a fault this set had missed: it recommended
shops 5 km away, so it now stays inside the chosen area unless asked. Method, caveats and how to
rerun it: [evals/README.md](evals/README.md) (Chinese).

## Filling in prices

Lunch prices are mostly in photos of menus and in blog posts, so a crawler alone misses them.
A language model can read both, but it can also misread a digit or pick the wrong branch.
The model therefore only proposes, and ordinary code decides what gets saved:

1. **Search.** The model returns up to eight source URLs for one shop, in a fixed JSON schema.
2. **Fetch.** The app downloads those pages itself. A page is dropped unless its title carries
   the shop's name and its text carries the same city, road and door number. Each shop keeps
   a note of why pages were dropped.
3. **Read.** The model gets the fetched text and images, with web search and shell tools
   turned off, and returns dish names, prices and which page each came from.
4. **Check.** For prices read from text, the dish and its price must appear together on that
   page. Prices read from a photo are tied to that menu image, so a person can compare them.
5. **Keep the history.** Accepted data is stored as a new version with its source link. Manual
   edits always win over crawled or AI data.

New shops from OpenStreetMap often have coordinates but no address, so nothing can be checked
against them. For those the app looks for a door number first. It is accepted only when it sits on a
road within 45 metres (or the road of a shop next door), in a matching district, and fits the numbers
already known on that road. That last check is what catches another branch further down the same road.

Web pages are treated as untrusted input throughout. If the model is offline, not signed in or
fails, the crawler's results are kept and the shop is simply left without a price.

Known limit: a price misread from a photo cannot be caught by code, and there is no measured
accuracy figure for this part yet.

Where to look:

| File | What it does |
|---|---|
| `app/assistant.py`, `app/tools.py` | The assistant's answer checks and its lookup tools |
| `assistant_worker.py`, `food_mcp.py` | Calling the model, and the MCP server |
| `evals/` | Made-up shops, questions and the scoring script |
| `price_review_worker.py` | Prompts, schemas and the calls to the model |
| `app/evidence.py` | Fetching sources and checking the model's answers against them |
| `app/doorplate.py` | Finding a missing door number and checking it against the neighbours |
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

The assistant needs Python and the [Claude Code CLI](https://code.claude.com/docs/en/overview)
on your own machine, signed in. Keep this running while you use `/ask`:

```sh
python assistant_worker.py
```

It answers from your saved shop list, which starts empty. To try it with the 25 made-up shops
instead, follow the rerun steps in [evals/README.md](evals/README.md), then:

```sh
FOOD_API=http://127.0.0.1:18002 python assistant_worker.py     # PowerShell: $env:FOOD_API='http://127.0.0.1:18002'
```

and open http://127.0.0.1:18002/ask .

Filling in prices is optional too. With `claude` or `codex` signed in, this looks up one batch of
shops and exits:

```sh
python price_review_worker.py --once
```

Or run it in Docker with the [Codex CLI](https://developers.openai.com/codex/cli/) and your own login:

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
