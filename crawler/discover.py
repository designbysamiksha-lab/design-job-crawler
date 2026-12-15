"""Weekly: build the sponsor list from DOL H-1B data, then find each company's job board.

1. Downloads the newest DOL LCA disclosure file(s) and counts certified H-1B filings
   per employer, plus how many were design roles. Saved to state/sponsors.json.
2. Takes employers that sponsored design roles, plus names in seed_companies.txt,
   and probes Greenhouse, Lever and Ashby for a matching job board.
   Found boards are saved to state/companies.json, which crawl.py reads.
"""
import csv
import html as htmlmod
import io
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta

from common import (ROOT, STATE, SESSION, load_config, load_json, save_json, now_utc, iso,
                    parse_date, normalize_name, slug_candidates, board_exists,
                    board_exists_more, detect_boards)

DOL_BASE = "https://www.dol.gov/sites/dolgov/files/ETA/oflc/pdfs/LCA_Disclosure_Data_FY{fy}_Q{q}.xlsx"
DOL_FOLDER = "https://www.dol.gov/sites/dolgov/files/ETA/oflc/pdfs/FY{yy}Q{q}/LCA_Disclosure_Data_FY{fy}_Q{q}.xlsx"


def candidate_lca_urls(cfg):
    if cfg.get("lca_url_override"):
        return [cfg["lca_url_override"]]
    today = now_utc()
    fy = today.year + 1 if today.month >= 10 else today.year
    urls = []
    for year in (fy, fy - 1, fy - 2):
        for q in (4, 3, 2, 1):
            # Newer files sit in a quarter folder (pdfs/FY26Q4/...); older ones do not.
            urls.append(DOL_FOLDER.format(yy=str(year)[2:], fy=year, q=q))
            urls.append(DOL_BASE.format(fy=year, q=q))
    return urls


def download(url, dest):
    with SESSION.get(url, stream=True, timeout=120,
                     headers={"Accept": "*/*"}) as r:
        if r.status_code != 200:
            return False
        ctype = r.headers.get("Content-Type", "")
        if "html" in ctype:
            return False
        with open(dest, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
    return os.path.getsize(dest) > 1_000_000


def parse_lca(path, cfg, counts):
    import openpyxl
    design_socs = tuple(cfg["design_soc_codes"])
    title_re = re.compile(cfg["design_job_title_pattern"], re.I)
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb.worksheets[0]
    rows = ws.iter_rows(values_only=True)
    header = [str(h or "").strip().upper() for h in next(rows)]
    idx = {name: header.index(name) for name in ("EMPLOYER_NAME", "SOC_CODE", "JOB_TITLE", "CASE_STATUS")
           if name in header}
    if "EMPLOYER_NAME" not in idx:
        raise RuntimeError(f"Unexpected LCA columns: {header[:15]}")
    n = 0
    for row in rows:
        n += 1
        status = str(row[idx["CASE_STATUS"]] or "") if "CASE_STATUS" in idx else "Certified"
        if not status.lower().startswith("certified"):
            continue
        name = str(row[idx["EMPLOYER_NAME"]] or "").strip()
        key = normalize_name(name)
        if not key:
            continue
        soc = str(row[idx["SOC_CODE"]] or "") if "SOC_CODE" in idx else ""
        title = str(row[idx["JOB_TITLE"]] or "") if "JOB_TITLE" in idx else ""
        e = counts.setdefault(key, {"name": name, "total": 0, "design": 0})
        e["total"] += 1
        if soc.startswith(design_socs) or title_re.search(title):
            e["design"] += 1
    wb.close()
    return n


def build_sponsors(cfg):
    tmp = os.path.join(ROOT, "lca_tmp.xlsx")
    counts, used = {}, []
    want = int(cfg.get("lca_files_to_merge", 2))
    seen_years = set()
    for url in candidate_lca_urls(cfg):
        fy = re.search(r"FY(\d{4})", url)
        fy = fy.group(1) if fy else url
        if fy in seen_years:
            continue  # quarterly files are cumulative; newest quarter per year is enough
        print(f"Trying {url}", flush=True)
        try:
            if not download(url, tmp):
                continue
            rows = parse_lca(tmp, cfg, counts)
            print(f"  parsed {rows} rows", flush=True)
            used.append(url)
            seen_years.add(fy)
        except Exception as ex:  # keep going with other files
            print(f"  failed: {ex}", flush=True)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        if len(used) >= want:
            break
    return counts, used


UK_PAGE = "https://www.gov.uk/government/publications/register-of-licensed-sponsors-workers"
NL_PAGE = ("https://ind.nl/en/public-register-recognised-sponsors/"
           "public-register-regular-labour-and-highly-skilled-migrants")


def fetch_text(url, timeout=60):
    r = SESSION.get(url, timeout=timeout, headers={"Accept": "text/html,text/csv,*/*"})
    r.raise_for_status()
    return r.text


def build_uk():
    """UK Home Office register of licensed sponsors (workers), published daily as a CSV."""
    page = fetch_text(UK_PAGE)
    links = re.findall(r'href="(https://assets\.publishing\.service\.gov\.uk/[^"]+\.csv)"', page)
    if not links:
        raise RuntimeError("no CSV link found on the UK register page")
    text = fetch_text(links[0], timeout=180)
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    out = {}
    for row in reader:
        name = (row.get("Organisation Name") or "").strip()
        route = (row.get("Route") or "")
        if name and ("Skilled Worker" in route or "Global Business Mobility" in route or not route):
            out.setdefault(normalize_name(name), {"name": name})
    return out, links[0]


def build_nl():
    """Netherlands IND public register of recognised sponsors (labour and highly skilled migrants)."""
    page = fetch_text(NL_PAGE)
    out = {}
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", page, flags=re.S | re.I):
        cell = re.search(r"<t[dh][^>]*>(.*?)</t[dh]>", row, flags=re.S | re.I)
        if not cell:
            continue
        name = htmlmod.unescape(re.sub(r"<[^>]+>", " ", cell.group(1))).strip()
        name = re.sub(r"\s+", " ", name)
        if name and name.lower() not in ("organisation", "organization", "name", "naam"):
            out.setdefault(normalize_name(name), {"name": name})
    if len(out) < 100:
        raise RuntimeError(f"only {len(out)} names parsed from the IND page")
    return out, NL_PAGE


def refresh_register(path, builder, label):
    existing = load_json(path, {})
    fresh = parse_date(existing.get("generated_at"))
    if fresh and fresh > now_utc() - timedelta(days=6) and existing.get("employers"):
        print(f"{label} list is under 6 days old; skipping.")
        return
    try:
        employers, source = builder()
        save_json(path, {"generated_at": iso(now_utc()), "source": source, "employers": employers})
        print(f"Saved {len(employers)} {label} sponsors")
    except Exception as ex:
        print(f"Could not refresh the {label} list: {ex}")


def read_seeds():
    path = os.path.join(ROOT, "seed_companies.txt")
    seeds = []
    if not os.path.exists(path):
        return seeds
    for line in open(path):
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        if "|" in line:
            name, board = [x.strip() for x in line.split("|", 1)]
            ats, slug = [x.strip() for x in board.split(":", 1)]
            if ats.lower() == "domain":
                seeds.append({"name": name, "domain": slug})
            else:
                seeds.append({"name": name, "ats": ats.lower(), "slug": slug})
        else:
            seeds.append({"name": line})
    return seeds


def check_board(ats, slug, timeout):
    if ats in ("greenhouse", "lever", "ashby"):
        return board_exists(ats, slug, timeout)
    return board_exists_more(ats, slug, timeout)


def probe(name, cfg, extended=False):
    """Find a job board for this company.
    Returns (ats, slug), "miss" if no board was found, or "error" if a site did not answer.
    extended=True (watchlist names only) also tries SmartRecruiters, Workable, Lever EU and Recruitee."""
    timeout = cfg["request_timeout"]
    norm = normalize_name(name)
    unsure = False
    for i, slug in enumerate(slug_candidates(name)):
        short = i > 0 and "-" not in slug and slug != norm.replace(" ", "")
        order = ["greenhouse"] if short else ["greenhouse", "ashby", "lever"]
        if extended and not short:
            order += ["smartrecruiters", "workable", "lever_eu", "recruitee"]
        for ats in order:
            if not cfg.get(f"probe_{ats}", True):
                continue
            got = check_board(ats, slug, timeout)
            if got is None:
                unsure = True
                continue
            if got is False:
                continue
            if ats == "greenhouse":
                board = normalize_name(got)
                same = bool(board) and (board in norm or norm in board
                                        or board.split()[0] == norm.split()[0])
                if same or (not board and not short):
                    return "greenhouse", slug
                continue
            if ats in ("workable", "smartrecruiters"):
                board = normalize_name(got or "")
                if not board or board.split()[0] != norm.split()[0]:
                    continue
            return ats, slug
    return "error" if unsure else "miss"


CAREER_PATHS = ["https://{d}/careers", "https://{d}/careers/", "https://{d}/jobs", "https://careers.{d}",
                "https://jobs.{d}", "https://{d}/company/careers", "https://{d}/about/careers", "https://{d}/join-us",
                "https://{d}/en/careers", "https://www.{d}/careers"]


def detect_from_site(name, domain, cfg):
    """Open the company's careers pages and look for links to a supported job board."""
    timeout = cfg["request_timeout"]
    tried_any = False
    for pattern in CAREER_PATHS:
        url = pattern.format(d=domain)
        try:
            r = SESSION.get(url, timeout=timeout, headers={"Accept": "text/html,*/*"}, allow_redirects=True)
        except Exception:
            continue
        tried_any = True
        if r.status_code != 200:
            continue
        text = r.text[:2_000_000] + " " + r.url
        for ats, slug in detect_boards(text):
            got = check_board(ats, slug, timeout)
            if got is not None and got is not False:
                return ats, slug
    return "miss" if tried_any else "error"


def main():
    cfg = load_config()
    sponsors_path = os.path.join(STATE, "sponsors.json")
    companies_path = os.path.join(STATE, "companies.json")
    misses_path = os.path.join(STATE, "probe_misses.json")

    existing = load_json(sponsors_path, {})
    fresh = parse_date(existing.get("generated_at"))
    if fresh and fresh > now_utc() - timedelta(days=6) and existing.get("employers"):
        print("Sponsor list is under 6 days old; skipping the DOL download.")
        counts, used = {}, []
    else:
        counts, used = build_sponsors(cfg)
    if counts:
        save_json(sponsors_path, {"generated_at": iso(now_utc()), "sources": used, "employers": counts})
        print(f"Saved {len(counts)} sponsoring employers from {len(used)} file(s)")
    else:
        if not existing.get("employers"):
            print("Could not download DOL data this run and there is no earlier list.")
        counts = existing.get("employers", {})

    refresh_register(os.path.join(STATE, "uk_sponsors.json"), build_uk, "UK")
    refresh_register(os.path.join(STATE, "nl_sponsors.json"), build_nl, "Netherlands IND")

    companies = load_json(companies_path, {})
    misses = load_json(misses_path, {})
    retry_after = now_utc() - timedelta(days=30)

    for s in read_seeds():
        if "ats" in s:
            key = f"{s['ats']}:{s['slug']}"
            companies[key] = {"name": s["name"], "ats": s["ats"], "slug": s["slug"], "source": "seed"}

    known_names = {normalize_name(c["name"]) for c in companies.values()}
    seed_list = [s for s in read_seeds() if "ats" not in s]
    domains = {normalize_name(s["name"]): s["domain"] for s in seed_list if s.get("domain")}
    watch = {normalize_name(s["name"]) for s in seed_list}
    targets = [s["name"] for s in seed_list]
    designers = sorted(counts.values(), key=lambda e: (-e["design"], -e["total"]))
    targets += [e["name"] for e in designers if e["design"] > 0][: int(cfg["max_employers_to_probe"])]

    todo, seen = [], set()
    for name in targets:
        norm = normalize_name(name)
        if not norm or norm in known_names or norm in seen:
            continue
        last = parse_date(misses.get(norm))
        if last and last > retry_after:
            continue
        seen.add(norm)
        todo.append(name)
    print(f"Probing {len(todo)} companies for job boards", flush=True)

    found, errors = 0, 0
    with ThreadPoolExecutor(max_workers=cfg["max_workers"]) as pool:
        def run(name):
            norm = normalize_name(name)
            hit = probe(name, cfg, extended=norm in watch)
            if not isinstance(hit, tuple) and norm in domains:
                site = detect_from_site(name, domains[norm], cfg)
                if isinstance(site, tuple) or hit != "error":
                    hit = site if isinstance(site, tuple) or site == "error" else hit
            return hit
        futures = {pool.submit(run, name): name for name in todo}
        for fut in as_completed(futures):
            name = futures[fut]
            try:
                hit = fut.result()
            except Exception:
                hit = None
            norm = normalize_name(name)
            if isinstance(hit, tuple):
                ats, slug = hit
                companies[f"{ats}:{slug}"] = {"name": name, "ats": ats, "slug": slug, "source": "auto"}
                misses.pop(norm, None)
                found += 1
            elif hit == "miss":
                misses[norm] = iso(now_utc())
            else:
                errors += 1

    save_json(companies_path, companies)
    save_json(misses_path, misses)
    print(f"Found {found} new boards ({errors} could not be checked, will retry); tracking {len(companies)} boards in total")


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    main()
