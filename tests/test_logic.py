"""Offline tests: no network. Run with  python tests/test_logic.py"""
import json
import os
import shutil
import sys
import tempfile
from datetime import timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "crawler"))

import common  # noqa: E402
from common import normalize_name, slug_candidates, is_us_location, make_title_filter, load_config, now_utc, iso  # noqa: E402

cfg = load_config()
fails = []


def check(cond, msg):
    if not cond:
        fails.append(msg)


# names
check(normalize_name("Expedia, Inc.") == "expedia", "expedia")
check(normalize_name("Palo Alto Networks, Inc.") == "palo alto networks", "pan")
check(normalize_name("Meta Platforms, Inc.") == "meta platforms", "meta")
check(normalize_name("The Walt Disney Company") == "walt disney", "disney")
check(slug_candidates("Palo Alto Networks, Inc.")[:2] == ["paloaltonetworks", "palo-alto-networks"], "slugs")
check(slug_candidates("Stripe, Inc.") == ["stripe"], "stripe slug")

# titles
ok = make_title_filter(cfg)
yes = ["Product Designer", "Senior Product Designer", "UX Designer II", "UX Researcher",
       "Design Engineer", "Founding Designer", "Brand Designer", "Product Designer III - Supply",
       "UI Designer (Contract)", "Lead Product Designer", "Senior UX Engineer", "Visual Designer"]
no = ["Staff Product Designer", "Product Design Manager", "Director of Design", "Software Engineer",
      "Mechanical Design Engineer", "Interior Designer", "Instructional Designer",
      "Design Intern", "Principal Designer", "Physical Design Engineer", "Hardware Designer",
      "Account Executive", "Solutions Designer", "Game Designer"]
for t in yes:
    check(ok(t), f"title should pass: {t}")
for t in no:
    check(not ok(t), f"title should fail: {t}")

# locations
us = [{"location": "Seattle, WA"}, {"location": "Remote - United States"}, {"location": "New York, NY"},
      {"location": "Remote"}, {"location": "San Francisco"}, {"location": "", "country": "US"},
      {"location": "Austin, Texas"}, {"location": "London, UK / New York, NY"}]
non = [{"location": "London, UK"}, {"location": "Toronto, ON"}, {"location": "Bengaluru, India"},
       {"location": "Remote - Canada"}, {"location": "Berlin"}, {"location": "Dublin", "country": "IE"}]
for j in us:
    check(is_us_location(j), f"should be US: {j}")
for j in non:
    check(not is_us_location(j), f"should be non-US: {j}")

# crawl end to end with fake boards
tmp = tempfile.mkdtemp()
try:
    state, out = os.path.join(tmp, "state"), os.path.join(tmp, "output")
    os.makedirs(state); os.makedirs(out)
    import crawl, discover
    discover.read_seeds = lambda: []
    crawl.STATE, crawl.OUTPUT = state, out
    now = now_utc()
    fresh, stale = now - timedelta(hours=5), now - timedelta(days=20)
    json.dump({"greenhouse:acme": {"name": "Acme Corp", "ats": "greenhouse", "slug": "acme", "source": "seed"},
               "lever:bolt": {"name": "Bolt Labs", "ats": "lever", "slug": "bolt", "source": "auto"},
               "ashby:gone": {"name": "Gone", "ats": "ashby", "slug": "gone", "source": "auto"}},
              open(os.path.join(state, "companies.json"), "w"))
    json.dump({"employers": {"acme": {"name": "ACME CORP", "total": 40, "design": 3}}},
              open(os.path.join(state, "sponsors.json"), "w"))

    def fake(ats):
        def f(slug, timeout=15):
            if slug == "gone":
                return None
            if ats == "greenhouse":
                return [
                    {"title": "Product Designer", "location": "Seattle, WA", "url": "u1", "posted": fresh, "date_source": "first_published"},
                    {"title": "Staff Product Designer", "location": "Seattle, WA", "url": "u2", "posted": fresh, "date_source": "first_published"},
                    {"title": "UX Designer", "location": "London, UK", "url": "u3", "posted": fresh, "date_source": "first_published"},
                    {"title": "UX Designer", "location": "Remote - US", "url": "u4", "posted": stale, "date_source": "first_published"},
                    {"title": "Creative Technologist", "location": "New York, NY", "url": "u6", "posted": fresh, "date_source": "first_published"},
                    {"title": "Growth Lead", "location": "Austin, TX", "url": "u7", "posted": fresh, "date_source": "first_published",
                     "desc": "you will run usability tests, build figma prototypes and wireframes"},
                    {"title": "Senior Product Designer", "location": "Bengaluru, Karnataka", "url": "u9", "posted": fresh, "date_source": "first_published"},
                    {"title": "Account Executive", "location": "Austin, TX", "url": "u8", "posted": fresh, "date_source": "first_published",
                     "desc": "figma prototype usability wireframe"},
                ]
            return [{"title": "Design Engineer", "location": "San Francisco", "url": "u5", "posted": fresh,
                     "date_source": "createdAt", "country": "US"}]
        return f
    crawl.FETCHERS = {"greenhouse": fake("greenhouse"), "lever": fake("lever"), "ashby": fake("ashby")}
    crawl.main()
    res = json.load(open(os.path.join(out, "latest.json")))
    urls = sorted(r["url"] for r in res["roles"])
    check(urls == ["u1", "u5", "u6", "u7"], f"crawl roles {urls}")
    intl = json.load(open(os.path.join(out, "latest_intl.json")))
    check([r["url"] for r in intl["roles"]] == ["u3"], f"intl roles {[r['url'] for r in intl['roles']]}")
    india = json.load(open(os.path.join(out, "latest_india.json")))
    check([r["url"] for r in india["roles"]] == ["u9"], f"india roles {[r['url'] for r in india['roles']]}")
    check(intl["roles"][0]["countries"] == ["United Kingdom"] and "UK" in intl["roles"][0]["sponsorship"], "intl tag")
    adj = [r for r in res["roles"] if r["url"] == "u7"][0]
    check(adj["match"].startswith("adjacent: description"), f"adjacent match {adj['match']}")
    check("creative technologist" in open(os.path.join(out, "emerging_titles.md")).read(), "emerging titles report")
    check(res["boards_failed"] == 1 and res["boards_checked"] == 2, f"counts {res['boards_checked']}/{res['boards_failed']}")
    acme = [r for r in res["roles"] if r["url"] == "u1"][0]
    check(acme["h1b_design_filings"] == 3 and "H-1B sponsor" in acme["sponsorship"], "sponsor tag")
    bolt = [r for r in res["roles"] if r["url"] == "u5"][0]
    check(bolt["h1b_filings"] == 0, "no sponsor tag")
    # second run: nothing new, roles still in the window
    crawl.main()
    res2 = json.load(open(os.path.join(out, "latest.json")))
    check(len(res2["roles"]) == 4, "dedupe keeps window list stable")
    log = open(os.path.join(out, "run_log.md")).read()
    check("0 new roles" in log and "6 new roles" in log, "run log")
    check(os.path.exists(os.path.join(out, "latest.md")), "markdown output")

    # LCA parsing on a tiny sheet
    import openpyxl, discover
    wb = openpyxl.Workbook(); ws = wb.active
    ws.append(["CASE_NUMBER", "CASE_STATUS", "SOC_CODE", "JOB_TITLE", "EMPLOYER_NAME"])
    ws.append(["1", "Certified", "15-1255.00", "Product Designer", "Acme Corp"])
    ws.append(["2", "Certified", "15-1252.00", "Software Engineer", "Acme Corp"])
    ws.append(["3", "Denied", "15-1255.00", "UX Designer", "Acme Corp"])
    ws.append(["4", "Certified - Withdrawn", "15-1299.09", "Senior UX Researcher", "Bolt Labs, Inc."])
    p = os.path.join(tmp, "lca.xlsx"); wb.save(p)
    counts = {}
    discover.parse_lca(p, cfg, counts)
    check(counts["acme"] == {"name": "Acme Corp", "total": 2, "design": 1}, f"lca acme {counts.get('acme')}")
    check(counts["bolt labs"]["design"] == 1, "lca bolt title match")

    # probing with fake HTTP
    def fake_get_json(url, timeout=15, retries=2):
        if "boards-api.greenhouse.io/v1/boards/paloaltonetworks/jobs" in url:
            return 200, {"jobs": []}
        if url.endswith("/boards/paloaltonetworks"):
            return 200, {"name": "Palo Alto Networks"}
        if "boards-api.greenhouse.io/v1/boards/palo" in url and url.endswith("/jobs"):
            return 200, {"jobs": []}
        if "api.ashbyhq.com/posting-api/job-board/boltlabs" in url:
            return 200, {"jobs": []}
        return 404, None
    common.get_json = fake_get_json
    check(discover.probe("Palo Alto Networks, Inc.", cfg) == ("greenhouse", "paloaltonetworks"), "probe greenhouse")
    check(discover.probe("Bolt Labs, Inc.", cfg) == ("ashby", "boltlabs"), "probe ashby")
    check(discover.probe("Nobody Here LLC", cfg) == "miss", "probe miss")
    def flaky(url, timeout=15, retries=2):
        return None, None
    common.get_json = flaky
    check(discover.probe("Robinhood Markets, Inc.", cfg) == "error", "probe error is not a miss")
    check(ok("Compensation Design & Analytics Lead") is False, "comp design excluded")
    check(normalize_name("Anthropic, PBC") == "anthropic", "pbc suffix")
finally:
    shutil.rmtree(tmp)

if fails:
    print("FAILED:\n- " + "\n- ".join(fails))
    sys.exit(1)
print("All tests passed")
