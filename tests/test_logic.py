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
from common import normalize_name, slug_candidates, is_us_location, make_title_filter, load_config, now_utc, iso, is_india, intl_countries  # noqa: E402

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

    # ---- new sources (fake HTTP)
    from common import (fetch_workday, fetch_smartrecruiters, fetch_eightfold, fetch_amazon, detect_boards,
                        screen, india_city, workday_posted, board_exists_more)
    def wd_post(url, body, timeout=15, retries=2):
        if body["searchText"] == "designer" and body["offset"] == 0:
            return 200, {"total": 2, "jobPostings": [
                {"title": "Senior Experience Designer", "externalPath": "/job/Bangalore/Senior-Experience-Designer_R1",
                 "locationsText": "2 Locations", "postedOn": "Posted Yesterday"},
                {"title": "Product Designer", "externalPath": "/job/SF/Product-Designer_R2",
                 "locationsText": "San Francisco", "postedOn": "Posted 30+ Days Ago"}]}
        return 200, {"total": 0, "jobPostings": []}
    def wd_get(url, timeout=15, retries=2):
        if url.endswith("_R1"):
            return 200, {"jobPostingInfo": {"location": "Bangalore", "additionalLocations": ["Pune"],
                         "country": {"descriptor": "India"}, "startDate": "2026-12-14",
                         "jobDescription": "<p>5+ years of experience in UX. Figma, design systems.</p>"}}
        return 404, None
    common.post_json, common.get_json = wd_post, wd_get
    wj = fetch_workday("adobe.wd5/external_experienced")
    check(len(wj) == 2, f"workday jobs {len(wj)}")
    r1 = [j for j in wj if j["url"].endswith("_R1")][0]
    check(r1["location"] == "Bangalore / Pune" and r1["date_source"] == "startDate" and is_india(r1), f"workday detail {r1}")
    check(r1["url"] == "https://adobe.wd5.myworkdayjobs.com/en-US/external_experienced/job/Bangalore/Senior-Experience-Designer_R1", "workday url")
    r2 = [j for j in wj if j["url"].endswith("_R2")][0]
    check(r2["desc"] == "" and r2["posted"] < now - timedelta(days=29), "old workday posting skips detail")
    check(workday_posted("Posted 3 Days Ago") is not None and workday_posted("Posted Today") is not None, "workday dates")

    def sr_get(url, timeout=15, retries=2):
        if "companies/Visa/postings" in url and "q=design" in url and "offset=0" in url:
            return 200, {"totalFound": 1, "content": [{"id": "744", "name": "Senior UX Designer", "releasedDate": "2026-12-14T10:00:00Z",
                         "location": {"city": "Bangalore", "country": "in", "remote": False}}]}
        if "companies/Visa/postings" in url:
            return 200, {"totalFound": 0, "content": []}
        if "companies/nobody/postings" in url:
            return 200, {"totalFound": 0, "content": []}
        return 404, None
    common.get_json = sr_get
    sj = fetch_smartrecruiters("Visa")
    check(len(sj) == 1 and sj[0]["url"] == "https://jobs.smartrecruiters.com/Visa/744" and is_india(sj[0]), f"smartrecruiters {sj}")
    check(board_exists_more("smartrecruiters", "nobody") is False, "smartrecruiters miss")
    def wk_get(url, timeout=15, retries=2):
        if url.endswith("/accounts/ghost"):
            return 200, {"name": None, "jobs": []}
        if url.endswith("/accounts/kitopi"):
            return 200, {"name": "Kitopi", "jobs": [{"title": "x"}]}
        if "companies/visa/postings" in url.lower():
            return 200, {"totalFound": 3, "content": [{"company": {"name": "Visa"}}]}
        return 404, None
    common.get_json = wk_get
    check(board_exists_more("workable", "ghost") is False, "workable ghost account is not a board")
    check(board_exists_more("workable", "kitopi") == "Kitopi", "workable real account")
    check(discover.probe("Atlassian", cfg, extended=True) == "miss", "no false workable match")
    check(discover.probe("Visa Inc.", cfg, extended=True) == ("smartrecruiters", "visa"), "smartrecruiters probe with name check")

    def ef_get(url, timeout=15, retries=2):
        if "/api/pcsx/search" in url and "query=designer" in url and "start=0" in url:
            return 200, {"data": {"positions": [{"id": 99, "name": "Product Designer II", "locations": ["Hyderabad, Telangana, India"],
                         "postedTs": 1765700000, "positionUrl": "/careers/job/99"}]}}
        if "/api/pcsx/search" in url:
            return 200, {"data": {"positions": []}}
        return 404, None
    common.get_json = ef_get
    ej = fetch_eightfold("apply.careers.microsoft.com@microsoft.com")
    check(len(ej) == 1 and ej[0]["url"] == "https://apply.careers.microsoft.com/careers/job/99" and is_india(ej[0]), f"eightfold {ej}")

    def amz_get(url, timeout=15, retries=2):
        if "base_query=ux%20designer" in url and "offset=0" in url:
            return 200, {"jobs": [{"id_icims": "1", "title": "UX Designer, Prime", "normalized_location": "Bengaluru, Karnataka, IND",
                         "country_code": "IND", "posted_date": "December 12, 2026", "job_path": "/en/jobs/1/ux-designer",
                         "description": "Design for Prime.", "basic_qualifications": "4+ years of experience"}]}
        return 200, {"jobs": []}
    common.get_json = amz_get
    aj = fetch_amazon("amazon")
    check(len(aj) == 1 and aj[0]["posted"].day == 12 and is_india(aj[0]), f"amazon {aj}")

    html_page = ('<a href="https://boards.greenhouse.io/razorpaysoftwareprivatelimited/jobs/1">x</a>'
                 '<script src="https://boards.greenhouse.io/embed/job_board/js?for=acme"></script>'
                 '<a href="https://salesforce.wd12.myworkdayjobs.com/en-US/External_Career_Site/job/x">y</a>'
                 '<a href="https://jobs.smartrecruiters.com/BoschGroup/123">z</a><a href="https://apply.workable.com/kitopi/">k</a>')
    got = detect_boards(html_page)
    check(("greenhouse", "razorpaysoftwareprivatelimited") in got and ("greenhouse", "acme") in got, f"detect gh {got}")
    check(("workday", "salesforce.wd12/External_Career_Site") in got, f"detect workday {got}")
    check(("smartrecruiters", "BoschGroup") in got and ("workable", "kitopi") in got, f"detect others {got}")

    # Willhire contract portal (fake HTML)
    from common import fetch_willhire, SESSION
    class R:
        def __init__(self, text): self.status_code, self.text = 200, text
    page1 = ('<div class="kt-portlet p-4 job-card job-card-layout"><a href="/jobs/126957-ux-designer-sunnyvale-california" '
             'id="mix_title_126957" title="UX Designer" class="mb-3 job-title"> UX Designer </a>'
             '<span class=" info-text"> Sunnyvale, California (Remote) </span><span>Posted yesterday</span></div>')
    def fake_get(url, params=None, timeout=15, headers=None):
        return R(page1 if params and params.get("keyword") == "designer" and params.get("page") == 1 else "<html></html>")
    real_get = SESSION.get
    SESSION.get = fake_get
    try:
        wh = fetch_willhire("applecontingentworkforce.willhire.co")
    finally:
        SESSION.get = real_get
    check(len(wh) == 1 and wh[0]["url"] == "https://applecontingentworkforce.willhire.co/jobs/126957-ux-designer-sunnyvale-california"
          and wh[0]["contract"] and wh[0]["posted"] is not None and is_us_location(wh[0]), f"willhire {wh}")

    # pre-screening
    good = screen({"title": "Senior Product Designer", "desc": "we need 4+ years of product design experience. "
                   "figma, design systems, healthcare, ai, user research. salary $150,000 - $190,000"}, "Acme")
    check(good["years_min"] == 4 and good["salary_usd"] == "150,000-190,000" and good["fit"] >= 75, f"screen good {good}")
    bad = screen({"title": "UX Designer", "desc": "must be a u.s. citizen with an active secret clearance. 10+ years of experience"}, "Acme")
    check(bad.get("citizen_or_clearance") and bad["fit"] < 30, f"screen bad {bad}")
    nos = screen({"title": "Product Designer", "desc": "we are unable to sponsor visas for this role"}, "Acme")
    check(nos.get("no_sponsorship_text"), "no sponsorship text")
    lpa = screen({"title": "Product Designer", "desc": "ctc: 18 - 28 lpa. 3-5 years of experience"}, "Swiggy")
    check(lpa["salary_lpa"] == [18.0, 28.0] and lpa["big_tech"], f"lpa {lpa}")
    inr = screen({"title": "Product Designer", "desc": "inr 12,00,000 - inr 14,00,000 per year"}, "Small Co")
    check(inr["salary_lpa"] == [12.0, 14.0], f"inr {inr}")
    check(india_city("Bengaluru, Karnataka, India")[1] == "Bangalore", "city bangalore")
    check(india_city("Gurugram, Haryana")[1] == "Delhi NCR" and india_city("Gurugram")[0] == 5, "city delhi last")
    check(india_city("Pune / Hyderabad")[1] == "Pune", "best city wins")
    check(india_city("Chennai, India")[1] == "Other India", "other india")
    check(intl_countries({"location": "Tokyo, Japan"}) == ["Japan"] and intl_countries({"location": "Auckland"}) == ["New Zealand"], "japan nz")

    # alert file
    crawl.OUTPUT = out
    crawl.write_alert(dict(cfg, alert_mention=""), [
        {"url": "a1", "company": "Acme", "title": "Senior Product Designer", "location": "Seattle, WA", "us": True,
         "fit": 80, "h1b_filings": 3, "years_min": 4},
        {"url": "a2", "company": "Swiggy", "title": "Product Designer", "location": "Bengaluru", "india": True,
         "india_city": "Bangalore", "fit": 55, "big_tech": True},
        {"url": "a3", "company": "Tiny", "title": "Product Designer", "location": "Pune", "india": True,
         "india_city": "Pune", "fit": 70, "salary_lpa": [8, 12]},
        {"url": "a4", "company": "Gov", "title": "UX Designer", "location": "DC", "us": True, "fit": 90, "citizen_or_clearance": True}],
        None, None)
    alert = open(os.path.join(out, "alert.md")).read()
    check("Acme" in alert and "Swiggy" in alert and "Tiny" not in alert and "Gov" not in alert, f"alert picks {alert}")
finally:
    shutil.rmtree(tmp)

if fails:
    print("FAILED:\n- " + "\n- ".join(fails))
    sys.exit(1)
print("All tests passed")
