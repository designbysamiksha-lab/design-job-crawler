"""Runs a few times a day: checks every known job board and writes new US design roles.

Outputs (committed to the repo so the Claude scan can read them):
  output/latest.json  roles first seen in the last report_window_hours, newest first
  output/latest.md    the same list as a readable table
  output/run_log.md   one line per run
"""
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta

from common import (STATE, OUTPUT, FETCHERS, load_config, load_json, save_json, now_utc, iso,
                    parse_date, normalize_name, is_us_location, make_title_filter)


def sponsor_lookup(employers):
    def find(name):
        key = normalize_name(name)
        e = employers.get(key)
        if e:
            return e
        # loose match: company name is the start of a registered employer name
        if len(key) >= 4:
            for k, v in employers.items():
                if k.startswith(key + " ") or key.startswith(k + " "):
                    return v
        return None
    return find


def main():
    cfg = load_config()
    companies = load_json(os.path.join(STATE, "companies.json"), {})
    from discover import read_seeds  # pinned boards in seed_companies.txt count right away
    for sd in read_seeds():
        if "ats" in sd:
            companies.setdefault(f"{sd['ats']}:{sd['slug']}",
                                 {"name": sd["name"], "ats": sd["ats"], "slug": sd["slug"], "source": "seed"})
    employers = load_json(os.path.join(STATE, "sponsors.json"), {}).get("employers", {})
    seen = load_json(os.path.join(STATE, "seen.json"), {})
    find_sponsor = sponsor_lookup(employers)
    title_ok = make_title_filter(cfg)

    now = now_utc()
    cutoff = now - timedelta(days=cfg["lookback_days"])
    failures, checked, matched = [], 0, []

    def work(item):
        key, c = item
        return key, c, FETCHERS[c["ats"]](c["slug"], cfg["request_timeout"])

    with ThreadPoolExecutor(max_workers=cfg["max_workers"]) as pool:
        futures = [pool.submit(work, item) for item in companies.items()]
        for fut in as_completed(futures):
            try:
                key, c, jobs = fut.result()
            except Exception:
                continue
            if jobs is None:
                failures.append(key)
                continue
            checked += 1
            for j in jobs:
                if not j["url"] or not title_ok(j["title"]) or not is_us_location(j):
                    continue
                if j["posted"] and j["posted"] < cutoff:
                    continue
                matched.append((c, j))

    new_count = 0
    for c, j in matched:
        if j["url"] in seen:
            continue
        sp = find_sponsor(c["name"])
        seen[j["url"]] = {
            "first_seen": iso(now),
            "company": c["name"],
            "title": j["title"],
            "location": j["location"],
            "ats": c["ats"],
            "posted": iso(j["posted"]) if j["posted"] else "",
            "date_source": j["date_source"],
            "h1b_filings": sp["total"] if sp else 0,
            "h1b_design_filings": sp["design"] if sp else 0,
        }
        new_count += 1

    # prune old entries so the file stays small
    keep_after = now - timedelta(days=cfg["seen_retention_days"])
    seen = {u: v for u, v in seen.items() if (parse_date(v.get("first_seen")) or now) >= keep_after}
    save_json(os.path.join(STATE, "seen.json"), seen)

    window = now - timedelta(hours=cfg["report_window_hours"])
    recent = [dict(url=u, **v) for u, v in seen.items() if parse_date(v["first_seen"]) >= window]
    recent.sort(key=lambda r: (r["posted"] or r["first_seen"]), reverse=True)
    for r in recent:
        if r["h1b_design_filings"] > 0:
            r["sponsorship"] = f"H-1B sponsor ({r['h1b_filings']} filings, {r['h1b_design_filings']} design)"
        elif r["h1b_filings"] > 0:
            r["sponsorship"] = f"H-1B sponsor ({r['h1b_filings']} filings, none for design)"
        else:
            r["sponsorship"] = "No H-1B filings found under this name (check, may be listed under a legal name)"

    save_json(os.path.join(OUTPUT, "latest.json"), {
        "generated_at": iso(now),
        "window_hours": cfg["report_window_hours"],
        "boards_tracked": len(companies),
        "boards_checked": checked,
        "boards_failed": len(failures),
        "roles": recent,
    })

    lines = [f"# New US design roles (first seen in the last {cfg['report_window_hours']} hours)",
             f"Updated {iso(now)}. {checked} of {len(companies)} boards checked. {len(recent)} roles.", "",
             "| Company | Title | Location | Posted | Sponsorship | Link |",
             "|---|---|---|---|---|---|"]
    for r in recent:
        cells = [r["company"], r["title"], r["location"], (r["posted"] or "")[:10], r["sponsorship"], r["url"]]
        lines.append("| " + " | ".join(str(x).replace("|", "/") for x in cells) + " |")
    with open(os.path.join(OUTPUT, "latest.md"), "w") as f:
        f.write("\n".join(lines) + "\n")

    log_path = os.path.join(OUTPUT, "run_log.md")
    log = open(log_path).read().splitlines() if os.path.exists(log_path) else ["# Run log", ""]
    log.insert(2, f"- {iso(now)}: {checked}/{len(companies)} boards ok, {len(failures)} failed, "
                  f"{new_count} new roles, {len(recent)} in window")
    with open(log_path, "w") as f:
        f.write("\n".join(log[:400]) + "\n")
    print(f"Checked {checked} boards, {len(failures)} failed, {new_count} new roles")


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    main()
