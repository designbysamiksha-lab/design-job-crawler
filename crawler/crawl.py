"""Runs a few times a day: checks every known job board and writes new design roles.

Outputs (committed to the repo so the Claude scans can read them):
  output/latest.json         US roles first seen in the last report_window_hours (US scan reads this)
  output/latest_intl.json    roles in Canada, the UK, Europe and Australia (international scan reads this)
  output/latest.md, output/latest_intl.md   the same lists as readable tables
  output/emerging_titles.md  adjacent titles seen in the last 90 days, newest first
  output/run_log.md          one line per run
"""
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta

from common import (STATE, OUTPUT, FETCHERS, load_config, load_json, save_json, now_utc, iso,
                    parse_date, normalize_name, is_us_location, make_classifier, intl_countries, is_india,
                    screen, india_city)


def name_lookup(employers):
    keys = list(employers.keys())

    def find(name):
        key = normalize_name(name)
        if not key:
            return None
        if key in employers:
            return employers[key]
        if len(key) >= 4:
            for k in keys:
                if k.startswith(key + " ") or key.startswith(k + " "):
                    return employers[k]
        return None
    return find


def us_sponsorship(sp):
    if sp and sp["design"] > 0:
        return f"H-1B sponsor ({sp['total']} filings, {sp['design']} design)"
    if sp and sp["total"] > 0:
        return f"H-1B sponsor ({sp['total']} filings, none for design)"
    return "No H-1B filings found under this name (check, may file under a legal name)"


def intl_sponsorship(countries, uk_find, nl_find, name):
    notes = []
    if "United Kingdom" in countries:
        notes.append("UK licensed sponsor" if uk_find(name) else "not found on the UK sponsor register (check)")
    if "Netherlands" in countries:
        notes.append("IND recognised sponsor" if nl_find(name) else "not found on the IND register (check)")
    if not notes:
        notes.append("no public sponsor list for this country; check the posting for visa or relocation support")
    return "; ".join(notes)


def write_table(path, title, rows, checked, total, extra_col=None):
    head = ["Fit", "Company", "Title", "Match", "Location", "Posted", "Sponsorship", "Link"]
    if extra_col:
        head.insert(4, extra_col)
    lines = [f"# {title}", f"Updated {iso(now_utc())}. {checked} of {total} boards checked. {len(rows)} roles.", "",
             "| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for r in rows:
        cells = [r.get("fit", ""), r["company"], r["title"], r["match"], r["location"], (r["posted"] or "")[:10],
                 r["sponsorship"], r["url"]]
        if extra_col:
            cells.insert(4, ", ".join(r.get("countries", [])))
        lines.append("| " + " | ".join(str(x).replace("|", "/") for x in cells) + " |")
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")


def write_alert(cfg, new_roles, find_uk, find_nl):
    """A short list of strong new roles; the workflow posts it as a GitHub issue so Sam gets a free alert."""
    path = os.path.join(OUTPUT, "alert.md")
    if os.path.exists(path):
        os.remove(path)
    if not cfg.get("alerts", True):
        return
    floor = cfg.get("alert_min_fit", 65)
    picks = []
    for r in new_roles:
        if r.get("citizen_or_clearance"):
            continue
        low_pay_india = r.get("india") and r.get("salary_lpa") and r["salary_lpa"][1] < cfg.get("india_min_lpa", 15)
        strong = (r.get("fit") or 0) >= floor
        india_pick = r.get("india") and (r.get("big_tech") or (r.get("fit") or 0) >= floor - 5)
        if (strong or india_pick) and not (low_pay_india and not r.get("us") and not r.get("countries")):
            picks.append(r)
    uniq, keys = [], set()
    for r in picks:  # the same job posted twice (for example two requisitions) shows once
        k = (normalize_name(r.get("company", "")), (r.get("title") or "").lower(), (r.get("location") or "").lower())
        if k not in keys:
            keys.add(k)
            uniq.append(r)
    picks = uniq
    if not picks:
        return
    groups = [("US", [r for r in picks if r.get("us")]),
              ("India", [r for r in picks if r.get("india")]),
              ("International", [r for r in picks if r.get("countries")])]
    lines = ["Strong new design roles from the crawler (first seen in the last couple of hours). "
             "Your Claude scans will give full verdicts; this is the early heads-up.", ""]
    for label, rows in groups:
        if not rows:
            continue
        lines.append(f"### {label}")
        for r in sorted(rows, key=lambda r: -(r.get("fit") or 0))[:15]:
            bits = [f"fit {r.get('fit')}"]
            if r.get("years_min") is not None:
                bits.append(f"{r['years_min']}+ yrs")
            if r.get("salary_usd"):
                bits.append(f"${r['salary_usd']}")
            if r.get("salary_lpa"):
                bits.append(f"{r['salary_lpa'][0]}-{r['salary_lpa'][1]} LPA")
            if label == "India":
                bits.append(r.get("india_city", ""))
            if label == "US":
                bits.append("H-1B sponsor" if r.get("h1b_filings") else "no H-1B record found")
            if r.get("no_sponsorship_text"):
                bits.append("posting says no sponsorship")
            if r.get("big_tech"):
                bits.append("big tech")
            where = ", ".join(r.get("countries", [])) if label == "International" else r.get("location", "")
            lines.append(f"- **{r['company']}**, {r['title']} ({where}): {'; '.join(b for b in bits if b)}. [Open]({r['url']})")
        lines.append("")
    if cfg.get("alert_mention"):
        lines.append(f"cc @{cfg['alert_mention']}")
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")


def main():
    cfg = load_config()
    companies = load_json(os.path.join(STATE, "companies.json"), {})
    from discover import read_seeds  # pinned boards in seed_companies.txt count right away
    for sd in read_seeds():
        if "ats" in sd:
            companies.setdefault(f"{sd['ats']}:{sd['slug']}",
                                 {"name": sd["name"], "ats": sd["ats"], "slug": sd["slug"], "source": "seed"})
    find_us = name_lookup(load_json(os.path.join(STATE, "sponsors.json"), {}).get("employers", {}))
    find_uk = name_lookup(load_json(os.path.join(STATE, "uk_sponsors.json"), {}).get("employers", {}))
    find_nl = name_lookup(load_json(os.path.join(STATE, "nl_sponsors.json"), {}).get("employers", {}))
    seen = load_json(os.path.join(STATE, "seen.json"), {})
    titles = load_json(os.path.join(STATE, "title_stats.json"), {})
    classify = make_classifier(cfg)

    now = now_utc()
    us_cutoff = now - timedelta(days=cfg["lookback_days"])
    intl_cutoff = now - timedelta(days=cfg.get("intl_lookback_days", cfg["lookback_days"]))
    failures, skipped, checked, matched = [], [], 0, []
    stats = {"jobs": 0, "design_any_date": 0, "adjacent_any_date": 0, "too_old": 0, "no_date": 0}

    import time as _time
    started = _time.monotonic()
    budget = cfg.get("workday_budget_seconds", 480)
    last_ok = load_json(os.path.join(STATE, "slow_boards.json"), {})

    # Workday limits GitHub's servers to a handful of requests, so each run checks only the few
    # Workday boards it tried least recently (about twice a day each at 12 runs a day).
    per_run = cfg.get("workday_per_run", 5)
    workday_keys = sorted([k for k, c in companies.items() if c["ats"] == "workday"], key=lambda k: last_ok.get(k, ""))
    this_run = set(workday_keys[:per_run])

    def work(item):
        key, c = item
        if c["ats"] == "workday" and (key not in this_run or _time.monotonic() - started > budget):
            return key, c, "skipped"
        if c["ats"] == "workday":
            last_ok[key] = iso(now_utc())  # last tried, success or not, so the rotation moves on
        return key, c, FETCHERS[c["ats"]](c["slug"], cfg["request_timeout"])

    # Workday boards share rate limits per data centre, so they run in a slow lane of their own.
    slow = sorted([it for it in companies.items() if it[1]["ats"] == "workday"],
                  key=lambda it: last_ok.get(it[0], ""))  # least recently checked first
    fast = [it for it in companies.items() if it[1]["ats"] != "workday"]
    with ThreadPoolExecutor(max_workers=cfg["max_workers"]) as pool, \
            ThreadPoolExecutor(max_workers=cfg.get("workday_workers", 2)) as slow_pool:
        futures = [pool.submit(work, item) for item in fast] + [slow_pool.submit(work, item) for item in slow]
        for fut in as_completed(futures):
            try:
                key, c, jobs = fut.result()
            except Exception:
                continue
            if jobs == "skipped":
                skipped.append(key)
                continue
            if jobs is None:
                failures.append(key)
                continue
            checked += 1
            for j in jobs:
                stats["jobs"] += 1
                if not j["url"]:
                    continue
                kind, reason = classify(j["title"], j.get("desc", ""))
                if not kind:
                    continue
                stats["design_any_date" if kind == "core" else "adjacent_any_date"] += 1
                if not j["posted"]:
                    stats["no_date"] += 1
                elif j["posted"] < min(us_cutoff, intl_cutoff):
                    stats["too_old"] += 1
                us = is_us_location(j)
                countries = intl_countries(j)
                if us and j["posted"] and j["posted"] < us_cutoff:
                    us = False
                if countries and j["posted"] and j["posted"] < intl_cutoff:
                    countries = []
                india = is_india(j) and not (j["posted"] and j["posted"] < intl_cutoff)
                if not us and not countries and not india:
                    continue
                matched.append((c, j, kind, reason, us, countries, india))

    new_count, new_urls = 0, []
    for c, j, kind, reason, us, countries, india in matched:
        if kind == "adjacent":
            t = re.sub(r"\s+", " ", re.sub(r"[\(\[].*?[\)\]]|,.*$| - .*$", "", j["title"])).strip().lower()
            st = titles.setdefault(t, {"count": 0, "first_seen": iso(now), "example": j["url"],
                                       "company": c["name"], "reason": reason})
            if j["url"] not in seen:
                st["count"] += 1
            st["last_seen"] = iso(now)
        if j["url"] in seen:
            continue
        sp = find_us(c["name"])
        seen[j["url"]] = {
            "first_seen": iso(now),
            "company": c["name"],
            "title": j["title"],
            "location": j["location"],
            "ats": c["ats"],
            "posted": iso(j["posted"]) if j["posted"] else "",
            "date_source": j["date_source"],
            "match": "core" if kind == "core" else f"adjacent: {reason}",
            "us": us,
            "countries": countries,
            "india": india,
            "h1b_filings": sp["total"] if sp else 0,
            "h1b_design_filings": sp["design"] if sp else 0,
        }
        seen[j["url"]].update(screen(j, c["name"]))
        if j.get("contract"):
            seen[j["url"]]["contract"] = True
        if india:
            tier, city = india_city(j["location"])
            seen[j["url"]].update({"india_city": city, "india_tier": tier})
        new_urls.append(j["url"])
        new_count += 1

    keep_after = now - timedelta(days=cfg["seen_retention_days"])
    seen = {u: v for u, v in seen.items() if (parse_date(v.get("first_seen")) or now) >= keep_after}
    save_json(os.path.join(STATE, "seen.json"), seen)
    save_json(os.path.join(STATE, "slow_boards.json"), last_ok)
    title_cut = now - timedelta(days=90)
    titles = {t: v for t, v in titles.items() if (parse_date(v.get("last_seen")) or now) >= title_cut}
    save_json(os.path.join(STATE, "title_stats.json"), titles)

    window = now - timedelta(hours=cfg["report_window_hours"])
    recent = [dict(url=u, **v) for u, v in seen.items() if parse_date(v["first_seen"]) >= window]
    recent.sort(key=lambda r: (r.get("match", "core") == "core", r["posted"] or r["first_seen"]), reverse=True)

    us_rows, intl_rows, india_rows = [], [], []
    for r in recent:
        r.setdefault("match", "core")
        if r.get("us", True) and not (r.get("india") and not r.get("us")):
            if r.get("contract"):
                sp_text = ("Contract role through a staffing supplier (the supplier is the employer): "
                           "only W-2 and 6+ months; ask the length and whether the supplier uses E-Verify")
            else:
                sp_text = us_sponsorship({"total": r["h1b_filings"], "design": r["h1b_design_filings"]})
            us_rows.append(dict(r, sponsorship=sp_text))
        if r.get("india"):
            row = dict(r, sponsorship="Indian citizen, no visa needed")
            lpa = r.get("salary_lpa")
            if lpa:
                row["below_min_lpa"] = lpa[1] < cfg.get("india_min_lpa", 15)
            india_rows.append(row)
        if r.get("countries"):
            intl_rows.append(dict(r, sponsorship=intl_sponsorship(r["countries"], find_uk, find_nl, r["company"])))

    def fit_key(r):
        return (-(r.get("fit") or 0), r.get("posted") or r["first_seen"])
    us_rows.sort(key=fit_key)
    intl_rows.sort(key=fit_key)
    india_rows.sort(key=lambda r: (not r.get("big_tech"), r.get("india_tier", 4), -(r.get("fit") or 0)))

    write_alert(cfg, [seen[u] | {"url": u} for u in new_urls], find_uk, find_nl)

    meta = {"generated_at": iso(now), "window_hours": cfg["report_window_hours"],
            "boards_tracked": len(companies), "boards_checked": checked, "boards_failed": len(failures)}
    save_json(os.path.join(OUTPUT, "latest.json"), dict(meta, roles=us_rows))
    save_json(os.path.join(OUTPUT, "latest_intl.json"), dict(meta, roles=intl_rows))
    save_json(os.path.join(OUTPUT, "latest_india.json"), dict(meta, roles=india_rows))
    write_table(os.path.join(OUTPUT, "latest_india.md"),
                f"New India design roles (first seen in the last {cfg['report_window_hours']} hours)",
                india_rows, checked, len(companies))
    write_table(os.path.join(OUTPUT, "latest.md"),
                f"New US design roles (first seen in the last {cfg['report_window_hours']} hours)",
                us_rows, checked, len(companies))
    write_table(os.path.join(OUTPUT, "latest_intl.md"),
                f"New international design roles (first seen in the last {cfg['report_window_hours']} hours)",
                intl_rows, checked, len(companies), extra_col="Countries")

    recent_cut = now - timedelta(days=14)
    trows = sorted(titles.items(), key=lambda kv: (parse_date(kv[1]["first_seen"]) < recent_cut, -kv[1]["count"]))
    lines = ["# Emerging and adjacent titles (last 90 days)",
             "Titles that are not classic design titles but matched on the title or the job description.",
             "New = first seen in the last 14 days.", "",
             "| Title | Times seen | New? | Example company | Why it matched | Example |", "|---|---|---|---|---|---|"]
    for t, v in trows[:150]:
        new = "new" if parse_date(v["first_seen"]) >= recent_cut else ""
        lines.append(f"| {t} | {v['count']} | {new} | {v['company']} | {v['reason']} | {v['example']} |")
    with open(os.path.join(OUTPUT, "emerging_titles.md"), "w") as f:
        f.write("\n".join(lines) + "\n")

    log_path = os.path.join(OUTPUT, "run_log.md")
    log = open(log_path).read().splitlines() if os.path.exists(log_path) else ["# Run log", ""]
    log.insert(2, f"- {iso(now)}: {checked}/{len(companies)} boards ok, {len(failures)} failed, "
                  f"{new_count} new roles, {len(skipped)} Workday boards left for the next run; in window: {len(us_rows)} US, {len(intl_rows)} international, {len(india_rows)} India "
                  f"(scanned {stats['jobs']} jobs: {stats['design_any_date']} design and "
                  f"{stats['adjacent_any_date']} adjacent titles at any date, {stats['too_old']} older than the lookback, "
                  f"{stats['no_date']} undated)")
    with open(log_path, "w") as f:
        f.write("\n".join(log[:400]) + "\n")
    if failures:
        from common import WORKDAY_STATUS
        print("Boards that did not answer: " + ", ".join(
            f"{k} ({WORKDAY_STATUS.get(k.split(':', 1)[1], '?')})" if k.startswith("workday:") else k
            for k in sorted(failures)[:60]))
    print(f"Checked {checked} boards, {len(failures)} failed, {new_count} new roles "
          f"({len(us_rows)} US / {len(intl_rows)} international in window)")


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    main()
