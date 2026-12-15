# Design job crawler

A free helper for Sam's job scan. It checks thousands of company job boards
(Greenhouse, Lever and Ashby) for new US design roles and tags each role with the
company's H-1B history, so the Claude scan only has to read one short list.

## What runs when

| Job | When | What it does |
|---|---|---|
| Refresh sponsors and boards (`discover.yml`) | Mondays, 1am Pacific | Refreshes the UK and Dutch sponsor registers, downloads the US Department of Labor H-1B file, counts each employer's filings (and how many were design roles), then finds the job board for every company that sponsored a designer, plus everything in `seed_companies.txt`. |
| Crawl job boards (`crawl.yml`) | 7:05am, 11:05am, 3:05pm, 7:05pm Pacific | Checks every known board and keeps design titles in US locations posted in the last 3 days that it hasn't seen before. |

Both run on GitHub Actions, so no Claude usage is involved.

## Results

- `output/latest.json` lists US roles first seen in the last 30 hours. The US Claude scan reads this one.
- `output/latest_intl.json` lists roles in Canada, the UK, Europe and Australia, tagged against the UK licensed sponsor register and the Dutch IND register. The international scan reads this one.
- `output/latest_india.json` lists roles in India (Sam is an Indian citizen, so no visa tags).
- `output/emerging_titles.md` tracks adjacent and emerging titles (Creative Technologist, Product Engineer, roles whose descriptions mention Figma and prototyping) so new AI-era titles are easy to spot.
- `output/latest.md` is the same list as a table you can read on GitHub.
- `output/run_log.md` has one line per run, including how many boards failed.
- `state/companies.json` holds every board being tracked.

## Changing what it looks for

- **Companies:** add names to `seed_companies.txt`. You can pin a board with `Name | greenhouse:slug`.
- **Titles:** edit `include_title_patterns`, `adjacent_title_patterns` and `exclude_title_patterns` in `config.json`. `jd_signal_patterns` and `jd_signal_min_hits` control matching on job descriptions.
- **How far back:** `lookback_days` in `config.json`.

## First-time setup

1. Go to the **Actions** tab and turn on workflows if GitHub asks.
2. Run **Refresh sponsors and boards** once by hand (**Run workflow** button). It takes 20 to 60 minutes.
3. Then run **Crawl job boards** by hand once to check the output.

## Limits

- Workday sites (Microsoft, Amazon, Expedia, Zillow) and custom career pages aren't covered.
  The Claude scan still checks those.
- "No H-1B filings found" can mean the company files under a different legal name. Treat it as "check", not "no".
- Greenhouse sometimes only gives an "updated" date, which can be a repost. Those roles are labeled.
- Tests: `python tests/test_logic.py` (no internet needed).
