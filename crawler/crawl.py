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
                    parse_date, normalize_name, is_us_location, make_classifier, intl_countries, is_india)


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
    head = ["Company", "Title", "Match", "Location", "Posted", "Sponsorship", "Link"]
    if extra_col:
        head.insert(3, extra_col)
    lines = [f"# {title}", f"Updated {iso(now_utc())}. {checked} of {total} boards checked. {len(rows)} roles.", "",
             "| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for r in rows:
        cells = [r["company"], r["title"], r["match"], r["location"], (r["posted"] or "")[:10], r["sponsorship"], r["url"]]
        if extra_col:
            cells.insert(3, ", ".join(r.get("countries", [])))
        lines.append("| " + " | ".join(str(x).replace("|", "/") for x in cells) + " |")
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
    failures, checked, matched = [], 0, []
    stats = {"jobs": 0, "design_any_date": 0, "adjacent_any_date": 0, "too_old": 0, "no_date": 0}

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

    new_count = 0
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
        new_count += 1

    keep_after = now - timedelta(days=cfg["seen_retention_days"])
    seen = {u: v for u, v in seen.items() if (parse_date(v.get("first_seen")) or now) >= keep_after}
    save_json(os.path.join(STATE, "seen.json"), seen)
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
            us_rows.append(dict(r, sponsorship=us_sponsorship(
                {"total": r["h1b_filings"], "design": r["h1b_design_filings"]})))
        if r.get("india"):
            india_rows.append(dict(r, sponsorship="Indian citizen, no visa needed"))
        if r.get("countries"):
            intl_rows.append(dict(r, sponsorship=intl_sponsorship(r["countries"], find_uk, find_nl, r["company"])))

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
                  f"{new_count} new roles; in window: {len(us_rows)} US, {len(intl_rows)} international, {len(india_rows)} India "
                  f"(scanned {stats['jobs']} jobs: {stats['design_any_date']} design and "
                  f"{stats['adjacent_any_date']} adjacent titles at any date, {stats['too_old']} older than the lookback, "
                  f"{stats['no_date']} undated)")
    with open(log_path, "w") as f:
        f.write("\n".join(log[:400]) + "\n")
    print(f"Checked {checked} boards, {len(failures)} failed, {new_count} new roles "
          f"({len(us_rows)} US / {len(intl_rows)} international in window)")


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    main()
