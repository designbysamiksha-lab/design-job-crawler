# Design job crawler

A free helper for Sam's job scans. It checks company job boards on Greenhouse, Lever, Ashby,
Workday, SmartRecruiters, Workable, Recruitee, Eightfold (Microsoft, Netflix) and Amazon Jobs for
new design roles in the US, India and abroad. It pre-screens each role with plain code (fit score,
years asked for, salary, visa red flags, India city) so the Claude scans only open the promising ones.

## What runs when

| Job | When | What it does |
|---|---|---|
| Refresh sponsors and boards (`discover.yml`) | Mondays, 1am Pacific | Refreshes the UK and Dutch sponsor registers, downloads the US Department of Labor H-1B file, counts each employer's filings (and how many were design roles), then finds the job board for every company that sponsored a designer, plus everything in `seed_companies.txt`. |
| Crawl job boards (`crawl.yml`) | Every 2 hours | Checks every known board, keeps new design roles from the last 7 days, and opens a GitHub issue (an email and phone alert) listing strong new matches. |

Both run on GitHub Actions, so no Claude usage is involved.

## Results

- `output/latest.json` lists US roles first seen in the last 30 hours. The US Claude scan reads this one.
- `output/latest_intl.json` lists roles in Canada, the UK, Europe, Australia, New Zealand, Japan, Singapore and the UAE, tagged against the UK licensed sponsor register and the Dutch IND register. The international scan reads this one.
- `output/latest_india.json` lists roles in India (Sam is an Indian citizen, so no visa tags).
- `output/emerging_titles.md` tracks adjacent and emerging titles (Creative Technologist, Product Engineer, roles whose descriptions mention Figma and prototyping) so new AI-era titles are easy to spot.
- `output/latest.md` is the same list as a table you can read on GitHub.
- Every role carries `fit` (0 to 100), `years_min`, `salary_usd` or `salary_lpa`, `keyword_hits`, `big_tech`,
  `no_sponsorship_text` and `citizen_or_clearance`. India roles also carry `india_city` and `india_tier`
  (1 Bangalore, 2 Pune and Mumbai, 3 Hyderabad, 4 rest of India, 5 Delhi NCR) and `below_min_lpa`.
- Alerts: strong new roles become an issue labeled `alert`. Turn off with `"alerts": false` in `config.json`.
- `output/run_log.md` has one line per run, including how many boards failed.
- `state/companies.json` holds every board being tracked.

## Changing what it looks for

- **Companies:** add names to `seed_companies.txt`. Pin a board with `Name | greenhouse:slug`, or give the
  website with `Name | domain:example.com` and discovery reads the careers page to find the board.
- **Titles:** edit `include_title_patterns`, `adjacent_title_patterns` and `exclude_title_patterns` in `config.json`. `jd_signal_patterns` and `jd_signal_min_hits` control matching on job descriptions.
- **How far back:** `lookback_days` in `config.json`.

## First-time setup

1. Go to the **Actions** tab and turn on workflows if GitHub asks.
2. Run **Refresh sponsors and boards** once by hand (**Run workflow** button). It takes 20 to 60 minutes.
3. Then run **Crawl job boards** by hand once to check the output.

## Limits

- Fully custom career pages (Google, Apple, Meta, Flipkart and some Indian startups) and LinkedIn or Naukri
  aren't read. The Claude scans still check those through search.
- "No H-1B filings found" can mean the company files under a different legal name. Treat it as "check", not "no".
- Greenhouse sometimes only gives an "updated" date, which can be a repost. Those roles are labeled.
- Tests: `python tests/test_logic.py` (no internet needed).
