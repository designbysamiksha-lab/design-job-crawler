"""Shared helpers: config, name normalizing, ATS fetchers, and job filters."""
import html
import json
import os
import re
import time
from datetime import datetime, timezone

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = os.path.join(ROOT, "state")
OUTPUT = os.path.join(ROOT, "output")

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 design-job-crawler")
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": UA, "Accept": "application/json"})


def load_config():
    with open(os.path.join(ROOT, "config.json")) as f:
        return json.load(f)


def load_json(path, default):
    if not os.path.exists(path):
        return default
    with open(path) as f:
        return json.load(f)


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1, sort_keys=True)
    os.replace(tmp, path)


def now_utc():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_date(value):
    """Accepts ISO strings or epoch milliseconds; returns aware datetime or None."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
    s = str(value).strip()
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


# ---------------------------------------------------------------- names
SUFFIXES = {
    "inc", "incorporated", "llc", "l", "c", "ltd", "limited", "corp", "corporation",
    "co", "company", "plc", "lp", "llp", "pllc", "pc", "na", "usa", "us", "group",
    "holdings", "technologies", "technology", "the", "dba", "pbc", "spc", "gmbh", "bv", "nv", "b", "v", "n", "ab", "oy", "oyj", "sa", "sas", "ag", "pty", "sl", "srl", "spa", "aps", "asa", "uk",
}


def normalize_name(name):
    """'Expedia, Inc.' -> 'expedia'; 'Palo Alto Networks, Inc.' -> 'palo alto networks'."""
    s = (name or "").lower()
    s = s.split(" dba ")[-1] if " dba " in s else s
    s = s.replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    words = [w for w in s.split() if w]
    while words and words[-1] in SUFFIXES:
        words.pop()
    while words and words[0] == "the":
        words.pop(0)
    return " ".join(words)


def slug_candidates(name):
    """Likely ATS board slugs for a company name, most specific first."""
    n = normalize_name(name)
    if not n:
        return []
    words = n.split()
    cands = ["".join(words), "-".join(words)]
    if len(words) > 1 and len(words[0]) >= 5:
        cands.append(words[0])
    out = []
    for c in cands:
        if c and c not in out and len(c) >= 3:
            out.append(c)
    return out


def plain_text(raw, limit=30000):
    """Job descriptions arrive as (sometimes escaped) HTML; keep lowercase plain text."""
    t = html.unescape(html.unescape(raw or ""))
    t = re.sub(r"<[^>]+>", " ", t)
    t = re.sub(r"\s+", " ", t)
    return t[:limit].lower()


# ---------------------------------------------------------------- HTTP
def get_json(url, timeout=15, retries=2):
    """Returns (status_code, json_or_None)."""
    for attempt in range(retries + 1):
        try:
            r = SESSION.get(url, timeout=timeout)
        except requests.RequestException:
            if attempt == retries:
                return None, None
            time.sleep(1.5 * (attempt + 1))
            continue
        if r.status_code == 429 and attempt < retries:
            time.sleep(5 * (attempt + 1))
            continue
        if r.status_code != 200:
            return r.status_code, None
        try:
            return 200, r.json()
        except ValueError:
            return 200, None
    return None, None


# ---------------------------------------------------------------- ATS fetchers
def fetch_greenhouse(slug, timeout=15):
    status, data = get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true", timeout * 2)
    if data is None or "jobs" not in data:
        return None
    jobs = []
    for j in data["jobs"]:
        first = parse_date(j.get("first_published"))
        updated = parse_date(j.get("updated_at"))
        jobs.append({
            "title": j.get("title", ""),
            "location": (j.get("location") or {}).get("name", ""),
            "url": j.get("absolute_url", ""),
            "posted": first or updated,
            "date_source": "first_published" if first else "updated_at (may be a repost)",
            "desc": plain_text(j.get("content", "")),
        })
    return jobs


def fetch_lever(slug, timeout=15):
    status, data = get_json(f"https://api.lever.co/v0/postings/{slug}?mode=json", timeout)
    if not isinstance(data, list):
        return None
    jobs = []
    for j in data:
        cats = j.get("categories") or {}
        locs = cats.get("allLocations") or [cats.get("location", "")]
        jobs.append({
            "title": j.get("text", ""),
            "location": " / ".join([l for l in locs if l]) or "",
            "url": j.get("hostedUrl", ""),
            "posted": parse_date(j.get("createdAt")),
            "date_source": "createdAt",
            "workplace": j.get("workplaceType", ""),
            "country": j.get("country", ""),
            "desc": plain_text(" ".join([j.get("descriptionPlain") or j.get("description") or ""]
                                        + [l.get("content", "") for l in (j.get("lists") or []) if isinstance(l, dict)]
                                        + [j.get("additionalPlain") or ""])),
        })
    return jobs


def fetch_ashby(slug, timeout=15):
    status, data = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{slug}", timeout)
    if data is None or "jobs" not in data:
        return None
    jobs = []
    for j in data["jobs"]:
        loc = j.get("location", "") or ""
        addr = ((j.get("address") or {}).get("postalAddress") or {})
        country = addr.get("addressCountry", "")
        secondary = [s.get("location", "") for s in (j.get("secondaryLocations") or []) if isinstance(s, dict)]
        jobs.append({
            "title": j.get("title", ""),
            "location": " / ".join([x for x in [loc] + secondary if x]),
            "url": j.get("jobUrl", ""),
            "posted": parse_date(j.get("publishedAt")),
            "date_source": "publishedAt",
            "remote": bool(j.get("isRemote")),
            "country": country,
            "desc": plain_text(j.get("descriptionPlain") or j.get("descriptionHtml") or ""),
        })
    return jobs


FETCHERS = {"greenhouse": fetch_greenhouse, "lever": fetch_lever, "ashby": fetch_ashby}


def board_exists(ats, slug, timeout=15):
    """True if the board exists, False if it clearly does not, None if we could not tell."""
    if ats == "greenhouse":
        status, data = get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}", timeout, retries=3)
        if status == 200 and isinstance(data, dict):
            return data.get("name") or ""
    elif ats == "ashby":
        status, data = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{slug}", timeout, retries=3)
        if status == 200 and isinstance(data, dict) and "jobs" in data:
            return ""
    elif ats == "lever":
        status, data = get_json(f"https://api.lever.co/v0/postings/{slug}?mode=json&limit=1", timeout, retries=3)
        if status == 200 and isinstance(data, list):
            return "" if data else False  # Lever answers [] for unknown slugs
    if status in (404, 400, 410):
        return False
    return None


def greenhouse_board_name(slug, timeout=15):
    status, data = get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}", timeout)
    if isinstance(data, dict):
        return data.get("name")
    return None


# ---------------------------------------------------------------- filters
US_STATES = {
    "AL": "alabama", "AK": "alaska", "AZ": "arizona", "AR": "arkansas", "CA": "california",
    "CO": "colorado", "CT": "connecticut", "DE": "delaware", "FL": "florida", "GA": "georgia",
    "HI": "hawaii", "ID": "idaho", "IL": "illinois", "IN": "indiana", "IA": "iowa",
    "KS": "kansas", "KY": "kentucky", "LA": "louisiana", "ME": "maine", "MD": "maryland",
    "MA": "massachusetts", "MI": "michigan", "MN": "minnesota", "MS": "mississippi",
    "MO": "missouri", "MT": "montana", "NE": "nebraska", "NV": "nevada", "NH": "new hampshire",
    "NJ": "new jersey", "NM": "new mexico", "NY": "new york", "NC": "north carolina",
    "ND": "north dakota", "OH": "ohio", "OK": "oklahoma", "OR": "oregon", "PA": "pennsylvania",
    "RI": "rhode island", "SC": "south carolina", "SD": "south dakota", "TN": "tennessee",
    "TX": "texas", "UT": "utah", "VT": "vermont", "VA": "virginia", "WA": "washington",
    "WV": "west virginia", "WI": "wisconsin", "WY": "wyoming", "DC": "district of columbia",
}
US_CITIES = [
    "new york", "nyc", "san francisco", "seattle", "redmond", "bellevue", "kirkland",
    "los angeles", "austin", "boston", "chicago", "denver", "atlanta", "miami", "dallas",
    "houston", "san jose", "palo alto", "mountain view", "sunnyvale", "menlo park",
    "san diego", "portland", "philadelphia", "pittsburgh", "washington dc", "raleigh",
    "salt lake city", "minneapolis", "nashville", "phoenix", "columbus", "detroit",
    "brooklyn", "oakland", "santa monica", "cambridge", "boulder", "bay area", "sf",
]
NON_US = [
    "canada", "toronto", "vancouver", "montreal", "ontario", "uk", "united kingdom",
    "london", "england", "ireland", "dublin", "germany", "berlin", "munich", "france",
    "paris", "netherlands", "amsterdam", "spain", "madrid", "barcelona", "portugal",
    "lisbon", "india", "bangalore", "bengaluru", "hyderabad", "pune", "mumbai", "delhi",
    "gurgaon", "noida", "chennai", "australia", "sydney", "melbourne", "singapore",
    "japan", "tokyo", "brazil", "sao paulo", "mexico", "argentina", "poland", "warsaw",
    "israel", "tel aviv", "sweden", "stockholm", "denmark", "copenhagen", "finland",
    "helsinki", "switzerland", "zurich", "italy", "milan", "philippines", "manila",
    "korea", "seoul", "china", "shanghai", "beijing", "hong kong", "taiwan", "emea",
    "apac", "latam", "europe", "colombia", "bogota", "chile", "romania", "ukraine",
    "czech", "prague", "austria", "vienna", "belgium", "norway", "oslo", "new zealand",
    "south africa", "nigeria", "kenya", "egypt", "uae", "dubai", "turkey", "istanbul",
    "vietnam", "indonesia", "malaysia", "thailand", "costa rica", "uruguay", "peru",
]
STATE_CODE_RE = re.compile(r"(?:,|\s|^)(" + "|".join(US_STATES.keys()) + r")(?:\b|$)")


def is_us_location(job):
    """True for US locations and US-remote roles; False for clearly non-US ones."""
    country = (job.get("country") or "").strip().lower()
    if country in {"us", "usa", "united states", "united states of america"}:
        return True
    raw = job.get("location") or ""
    loc = raw.lower()
    if re.search(r"united states|\busa\b|\bu\.s\.|\bus\b|\bu\.s\.a", loc):
        return True
    if any(re.search(r"\b" + re.escape(name) + r"\b", loc) for name in US_STATES.values()):
        # 'washington' could be DC or the state; both are US. Avoid 'new mexico' vs 'mexico' confusion.
        return True
    if STATE_CODE_RE.search(raw):
        return True
    if any(re.search(r"\b" + re.escape(c) + r"\b", loc) for c in US_CITIES):
        return True
    if any(re.search(r"\b" + re.escape(c) + r"\b", loc) for c in NON_US):
        return False
    if country:
        return False
    # Bare "Remote" or empty: keep it and let the Claude scan judge.
    if "remote" in loc or loc.strip() in {"", "anywhere", "worldwide", "global"} or job.get("remote"):
        return True
    return False


def make_title_filter(cfg):
    inc = [re.compile(p, re.I) for p in cfg["include_title_patterns"]]
    exc = [re.compile(p, re.I) for p in cfg["exclude_title_patterns"]]
    eng_ok = [s.lower() for s in cfg["engineer_title_must_include"]]

    def ok(title):
        t = title or ""
        if not any(p.search(t) for p in inc):
            return False
        if any(p.search(t) for p in exc):
            return False
        tl = t.lower()
        if re.search(r"\bengineer", tl) and not any(s in tl for s in eng_ok):
            return False
        return True
    return ok


def make_classifier(cfg):
    """Returns classify(title, desc) -> ("core" | "adjacent", reason) or (None, "")."""
    core_ok = make_title_filter(cfg)
    exc = [re.compile(p, re.I) for p in cfg["exclude_title_patterns"]]
    adj = [re.compile(p, re.I) for p in cfg.get("adjacent_title_patterns", [])]
    sig = [re.compile(p, re.I) for p in cfg.get("jd_signal_patterns", [])]
    block = [b.lower() for b in cfg.get("jd_signal_title_block", [])]
    need = int(cfg.get("jd_signal_min_hits", 3))

    def classify(title, desc=""):
        t = title or ""
        if core_ok(t):
            return "core", "design title"
        if any(p.search(t) for p in exc):
            return None, ""
        if re.search(r"\barchitect", t, re.I) and not re.search(r"experience|information|\bux\b|design", t, re.I):
            return None, ""
        for p in adj:
            if p.search(t):
                return "adjacent", f"adjacent title ({p.pattern})"
        tl = t.lower()
        if desc and not any(b in tl for b in block):
            hits = sorted({p.pattern for p in sig if p.search(desc)})
            if len(hits) >= need:
                return "adjacent", "description mentions " + ", ".join(h.replace("\\b", "") for h in hits)
        return None, ""
    return classify


# ---------------------------------------------------------------- international
INTL_COUNTRIES = {
    "Canada": ["canada", "toronto", "vancouver", "montreal", "montréal", "ottawa", "calgary", "waterloo", "edmonton"],
    "United Kingdom": ["united kingdom", "\\buk\\b", "england", "scotland", "london", "manchester", "edinburgh", "bristol", "glasgow"],
    "Ireland": ["ireland", "dublin", "cork"],
    "Netherlands": ["netherlands", "amsterdam", "rotterdam", "utrecht", "the hague", "eindhoven"],
    "Finland": ["finland", "helsinki", "espoo", "tampere", "oulu"],
    "Germany": ["germany", "berlin", "munich", "münchen", "hamburg", "frankfurt", "cologne", "köln"],
    "France": ["france", "paris", "lyon"],
    "Spain": ["spain", "madrid", "barcelona", "valencia"],
    "Portugal": ["portugal", "lisbon", "lisboa", "porto"],
    "Sweden": ["sweden", "stockholm", "gothenburg", "malmö"],
    "Denmark": ["denmark", "copenhagen"],
    "Norway": ["norway", "oslo"],
    "Switzerland": ["switzerland", "zurich", "zürich", "geneva", "lausanne", "basel"],
    "Belgium": ["belgium", "brussels", "leuven", "antwerp", "ghent"],
    "Austria": ["austria", "vienna"],
    "Italy": ["italy", "milan", "rome"],
    "Poland": ["poland", "warsaw", "krakow", "kraków", "wroclaw"],
    "Czechia": ["czech", "prague"],
    "Estonia": ["estonia", "tallinn"],
    "Australia": ["australia", "sydney", "melbourne", "brisbane", "perth", "adelaide"],
    "United Arab Emirates": ["united arab emirates", "\\buae\\b", "dubai", "abu dhabi", "sharjah"],
    "Singapore": ["singapore"],
    "Japan": ["japan", "tokyo", "osaka", "kyoto", "fukuoka", "yokohama", "nagoya"],
    "New Zealand": ["new zealand", "auckland", "wellington", "christchurch"],
    "Europe (region)": ["europe", "\\bemea\\b", "\\beu\\b"],
}
ISO_TO_COUNTRY = {"CA": "Canada", "GB": "United Kingdom", "UK": "United Kingdom", "IE": "Ireland",
                  "NL": "Netherlands", "FI": "Finland", "DE": "Germany", "FR": "France", "ES": "Spain",
                  "PT": "Portugal", "SE": "Sweden", "DK": "Denmark", "NO": "Norway", "CH": "Switzerland",
                  "BE": "Belgium", "AT": "Austria", "IT": "Italy", "PL": "Poland", "CZ": "Czechia",
                  "EE": "Estonia", "AU": "Australia", "AE": "United Arab Emirates", "SG": "Singapore", "JP": "Japan", "NZ": "New Zealand",
                  "JPN": "Japan", "NZL": "New Zealand", "SGP": "Singapore", "ARE": "United Arab Emirates"}
_INTL_RE = {c: [re.compile(r"(?<![a-z])" + k + r"(?![a-z])") if "\\" not in k else re.compile(k)
                for k in keys] for c, keys in INTL_COUNTRIES.items()}


def intl_countries(job):
    """Target non-US countries this job is located in (may be several)."""
    found = []
    code = (job.get("country") or "").strip()
    name = ISO_TO_COUNTRY.get(code.upper()) or next((c for c in INTL_COUNTRIES if c.lower() == code.lower()), None)
    if name:
        found.append(name)
    loc = (job.get("location") or "").lower()
    for country, pats in _INTL_RE.items():
        if country not in found and any(p.search(loc) for p in pats):
            if country == "Europe (region)" and found:
                continue
            found.append(country)
    # ', ON' / ', BC' style Canadian provinces
    if "Canada" not in found and re.search(r",\s*(ON|BC|QC|AB|NS|MB)\b", job.get("location") or ""):
        found.append("Canada")
    return found


INDIA_CITIES = ["india", "bangalore", "bengaluru", "pune", "hyderabad", "mumbai", "delhi", "new delhi", "gurgaon",
                "gurugram", "noida", "chennai", "kolkata", "ahmedabad", "kochi", "jaipur", "chandigarh", "indore"]
_INDIA_RE = [re.compile(r"(?<![a-z])" + c + r"(?![a-z])") for c in INDIA_CITIES]


def is_india(job):
    if (job.get("country") or "").strip().upper() in ("IN", "IND", "INDIA"):
        return True
    loc = (job.get("location") or "").lower()
    return any(p.search(loc) for p in _INDIA_RE)


# ---------------------------------------------------------------- more ATS sources
# These read the same public JSON the companies' own career pages use. Boards with
# thousands of jobs (Workday, Eightfold, Amazon) are searched by design keywords
# instead of downloaded whole, which keeps every run small and polite.
SEARCH_TERMS = ["designer", "user experience", "ux", "user research", "design technologist"]


def _ago(days):
    from datetime import timedelta
    return now_utc() - timedelta(days=days)


def _epoch(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    if v > 1e12:
        v /= 1000
    return datetime.fromtimestamp(v, tz=timezone.utc)


def fetch_lever_eu(slug, timeout=15):
    status, data = get_json(f"https://api.eu.lever.co/v0/postings/{slug}?mode=json", timeout)
    if not isinstance(data, list):
        return None
    out = []
    for j in data:
        cats = j.get("categories") or {}
        locs = cats.get("allLocations") or [cats.get("location", "")]
        out.append({"title": j.get("text", ""), "location": " / ".join([l for l in locs if l]),
                    "url": j.get("hostedUrl", ""), "posted": parse_date(j.get("createdAt")),
                    "date_source": "createdAt", "country": j.get("country", ""),
                    "desc": plain_text(j.get("descriptionPlain") or j.get("description") or "")})
    return out


def fetch_smartrecruiters(slug, timeout=15):
    """Searched by keyword, so big employers (Visa, Bosch) stay cheap. No description in the list."""
    jobs, seen_ids, ok = [], set(), False
    for term in ["design", "ux", "user experience", "user research"]:
        for offset in range(0, 300, 100):
            status, data = get_json(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings"
                                    f"?limit=100&offset={offset}&q={requests.utils.quote(term)}", timeout)
            if not isinstance(data, dict) or "content" not in data:
                break
            ok = True
            for j in data["content"]:
                if j.get("id") in seen_ids:
                    continue
                seen_ids.add(j.get("id"))
                loc = j.get("location") or {}
                jobs.append({"title": j.get("name", ""),
                             "location": ", ".join([x for x in [loc.get("city"), loc.get("region"), loc.get("country")] if x])
                                         + (" (Remote)" if loc.get("remote") else ""),
                             "url": f"https://jobs.smartrecruiters.com/{slug}/{j.get('id')}",
                             "posted": parse_date(j.get("releasedDate")), "date_source": "releasedDate",
                             "country": (loc.get("country") or "").upper(), "desc": ""})
            if len(data["content"]) < 100:
                break
    return jobs if ok else None


def fetch_workable(slug, timeout=15):
    status, data = get_json(f"https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true", timeout)
    if not isinstance(data, dict) or "jobs" not in data:
        return None
    out = []
    for j in data["jobs"]:
        loc = ", ".join([x for x in [j.get("city"), j.get("state"), j.get("country")] if x])
        out.append({"title": j.get("title", ""), "location": loc + (" (Remote)" if j.get("telecommuting") else ""),
                    "url": j.get("url") or j.get("shortlink") or "",
                    "posted": parse_date(j.get("published_on") or j.get("created_at")), "date_source": "published_on",
                    "country": j.get("country", ""), "desc": plain_text(j.get("description", ""))})
    return out


def fetch_recruitee(slug, timeout=15):
    status, data = get_json(f"https://{slug}.recruitee.com/api/offers/", timeout)
    if not isinstance(data, dict) or "offers" not in data:
        return None
    out = []
    for j in data["offers"]:
        out.append({"title": j.get("title", ""), "location": j.get("location", "") or "",
                    "url": j.get("careers_url", ""), "posted": parse_date(j.get("published_at") or j.get("created_at")),
                    "date_source": "published_at", "country": j.get("country_code", "") or "",
                    "remote": bool(j.get("remote")),
                    "desc": plain_text((j.get("description") or "") + " " + (j.get("requirements") or ""))})
    return out


def post_json(url, body, timeout=15, retries=3):
    for attempt in range(retries + 1):
        try:
            r = SESSION.post(url, json=body, timeout=timeout, headers={"Content-Type": "application/json"})
        except requests.RequestException:
            if attempt == retries:
                return None, None
            time.sleep(1.5 * (attempt + 1))
            continue
        if r.status_code == 429 and attempt < retries:
            time.sleep(20)
            continue
        if r.status_code != 200:
            return r.status_code, None
        try:
            return 200, r.json()
        except ValueError:
            return 200, None
    return None, None


# Workday's search is loose ("designer" can return 1,900 results), so only the first pages are read
# and only design-looking titles are opened for details.
WORKDAY_TERMS = ["designer", "user experience"]
WORKDAY_PAGES = 1
WORKDAY_MAX_DETAILS = 6
WORKDAY_TITLE_RE = re.compile(r"design|\bux\b|\bui\b|user experience|user research|researcher|creative technolog|prototyp"
                              r"|experience architect|human factors|interaction", re.I)
WORKDAY_PAUSE = 4.0
WORKDAY_STATUS = {}  # spec -> last HTTP status when a board fails, for the run log


def workday_posted(text):
    """'Posted Today', 'Posted Yesterday', 'Posted 3 Days Ago', 'Posted 30+ Days Ago'."""
    t = (text or "").lower()
    if "today" in t:
        return _ago(0)
    if "yesterday" in t:
        return _ago(1)
    m = re.search(r"(\d+)\+?\s*days?", t)
    if m:
        return _ago(int(m.group(1)) + (1 if "+" in t else 0))
    return None


def fetch_workday(spec, timeout=15, max_age_days=10):
    """spec = 'tenant.wd5/SiteName' (from tenant.wd5.myworkdayjobs.com/SiteName)."""
    host_part, site = spec.split("/", 1)
    tenant = host_part.split(".")[0]
    base = f"https://{host_part}.myworkdayjobs.com"
    api = f"{base}/wday/cxs/{tenant}/{site}"
    found, ok, throttled = {}, False, False
    for term in WORKDAY_TERMS:
        if throttled:
            break
        for offset in range(0, 20 * WORKDAY_PAGES, 20):
            time.sleep(WORKDAY_PAUSE)
            status, data = post_json(f"{api}/jobs", {"appliedFacets": {}, "limit": 20, "offset": offset,
                                                     "searchText": term}, timeout, retries=1)
            if status == 429:  # this data centre wants us to slow down: stop here, try again next run
                throttled = True
                WORKDAY_STATUS[spec] = 429
                break
            if not isinstance(data, dict) or "jobPostings" not in data:
                WORKDAY_STATUS[spec] = status
                break
            ok = True
            posts = data["jobPostings"]
            for p in posts:
                path = p.get("externalPath")
                if path and path not in found and WORKDAY_TITLE_RE.search(p.get("title", "")):
                    found[path] = p
            if len(posts) < 20:
                break
    if not ok:
        return None
    jobs, details = [], 0
    for path, p in found.items():
        posted = workday_posted(p.get("postedOn"))
        loc = p.get("locationsText", "") or ""
        job = {"title": p.get("title", ""), "location": loc, "url": f"{base}/en-US/{site}{path}",
               "posted": posted, "date_source": "postedOn (relative)", "desc": ""}
        # Only open details for recent postings: gives exact date, all locations and the description.
        if not throttled and details < WORKDAY_MAX_DETAILS and (posted is None or posted >= _ago(max_age_days)):
            details += 1
            time.sleep(WORKDAY_PAUSE / 2)
            status, d = get_json(f"{api}{path}", timeout)
            info = (d or {}).get("jobPostingInfo") or {}
            if info:
                locs = [info.get("location")] + list(info.get("additionalLocations") or [])
                job["location"] = " / ".join([l for l in locs if l]) or loc
                job["country"] = ((info.get("country") or {}).get("descriptor") or "")
                job["desc"] = plain_text(info.get("jobDescription", ""))
                start = parse_date(info.get("startDate"))
                if start:
                    job["posted"], job["date_source"] = start, "startDate"
        jobs.append(job)
    return jobs


def fetch_eightfold(spec, timeout=15):
    """spec = 'host@domain', e.g. 'apply.careers.microsoft.com@microsoft.com'."""
    host, domain = spec.split("@", 1)
    found, ok = {}, False
    for term in SEARCH_TERMS[:4]:
        q = requests.utils.quote(term)
        for start in range(0, 100, 10):
            status, data = get_json(f"https://{host}/api/pcsx/search?domain={domain}&query={q}&location=&start={start}&sort_by=timestamp", timeout)
            positions = ((data or {}).get("data") or {}).get("positions") if isinstance(data, dict) else None
            if positions is None:
                status, data = get_json(f"https://{host}/api/apply/v2/jobs?domain={domain}&query={q}&start={start}&num=10&sort_by=relevance", timeout)
                positions = (data or {}).get("positions") if isinstance(data, dict) else None
            if positions is None:
                break
            ok = True
            for p in positions:
                found.setdefault(str(p.get("id")), p)
            if len(positions) < 10:
                break
    if not ok:
        return None
    jobs = []
    for pid, p in found.items():
        locs = p.get("locations") or p.get("standardizedLocations") or [p.get("location", "")]
        url = p.get("canonicalPositionUrl") or p.get("positionUrl") or f"/careers/job/{pid}"
        if url.startswith("/"):
            url = f"https://{host}{url}"
        jobs.append({"title": p.get("name", ""), "location": " / ".join([str(l) for l in locs if l]),
                     "url": url, "posted": _epoch(p.get("postedTs") or p.get("t_create") or p.get("t_update")),
                     "date_source": "postedTs", "desc": plain_text(p.get("job_description", ""))})
    return jobs


def fetch_amazon(_slug, timeout=15):
    found, ok = {}, False
    for term in ["ux designer", "product designer", "user experience", "ux researcher", "interaction designer",
                 "design technologist"]:
        for offset in range(0, 300, 100):
            status, data = get_json("https://www.amazon.jobs/en/search.json?base_query="
                                    f"{requests.utils.quote(term)}&result_limit=100&offset={offset}&sort=recent", timeout)
            if not isinstance(data, dict) or "jobs" not in data:
                break
            ok = True
            for j in data["jobs"]:
                found.setdefault(j.get("id_icims") or j.get("job_path"), j)
            if len(data["jobs"]) < 100:
                break
    if not ok:
        return None
    jobs = []
    for j in found.values():
        posted = None
        try:
            posted = datetime.strptime(j.get("posted_date", ""), "%B %d, %Y").replace(tzinfo=timezone.utc)
        except ValueError:
            pass
        jobs.append({"title": j.get("title", ""), "location": j.get("normalized_location") or j.get("location", ""),
                     "url": "https://www.amazon.jobs" + (j.get("job_path") or ""), "posted": posted,
                     "date_source": "posted_date", "country": j.get("country_code", ""),
                     "desc": plain_text(" ".join([j.get("description") or "", j.get("basic_qualifications") or "",
                                                  j.get("preferred_qualifications") or ""]))})
    return jobs


def fetch_willhire(spec, timeout=15):
    """Contract (contingent) talent portals on Willhire, run by Magnit for Apple, Pinterest, PayPal and others.
    spec = portal host plus optional path, e.g. 'applecontingentworkforce.willhire.co' or
    'directsource.magnitglobal.com/us/pinterest'. Public listing pages, read a few pages per keyword."""
    base = "https://" + spec.strip("/")
    host = "https://" + spec.split("/", 1)[0]
    found, ok = {}, False
    for term in ["designer", "ux", "user experience", "researcher"]:
        for page in range(1, 4):
            try:
                r = SESSION.get(f"{base}/jobs", params={"keyword": term, "page": page}, timeout=timeout,
                                headers={"Accept": "text/html"})
            except requests.RequestException:
                break
            if r.status_code != 200:
                break
            ok = True
            new = 0
            for card in r.text.split("job-card")[1:]:
                m = re.search(r'href="([^"]*/jobs/(\d+)-[^"]*)"[^>]*title="([^"]*)"', card)
                if not m or m.group(2) in found:
                    continue
                loc = re.search(r'class="\s*info-text"\s*>\s*([^<]+)<', card)
                when = re.search(r"(?i)(posted[^<]{0,40}|\b\d+\s+(?:hours?|days?)\s+ago|\btoday\b|\byesterday\b)", card)
                href = m.group(1)
                found[m.group(2)] = {
                    "title": html.unescape(m.group(3)).strip(),
                    "location": (loc.group(1).strip() if loc else ""),
                    "url": href if href.startswith("http") else host + href,
                    "posted": workday_posted("posted " + when.group(1)) if when else None,
                    "date_source": "portal (relative)" if when else "portal (no date)",
                    "desc": "", "contract": True}
                new += 1
            if new == 0:
                break
    return list(found.values()) if ok else None


FETCHERS.update({"willhire": fetch_willhire, "lever_eu": fetch_lever_eu, "smartrecruiters": fetch_smartrecruiters, "workable": fetch_workable,
                 "recruitee": fetch_recruitee, "workday": fetch_workday, "eightfold": fetch_eightfold,
                 "amazon": fetch_amazon})


def board_exists_more(ats, slug, timeout=15):
    """Existence checks for the extra slug-based platforms (same return values as board_exists)."""
    if ats == "smartrecruiters":
        status, data = get_json(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=1", timeout, retries=2)
        if status == 200 and isinstance(data, dict):
            content = data.get("content") or []
            if not data.get("totalFound") or not content:
                return False
            # Return the employer's own name so probe() can confirm it is the same company.
            return ((content[0].get("company") or {}).get("name") or "") or False
    elif ats == "workable":
        status, data = get_json(f"https://apply.workable.com/api/v1/widget/accounts/{slug}", timeout, retries=2)
        if status == 200 and isinstance(data, dict):
            # Workable answers for unknown accounts too; only a named account with jobs counts.
            return (data.get("name") or "") if (data.get("name") and data.get("jobs")) else False
    elif ats == "lever_eu":
        status, data = get_json(f"https://api.eu.lever.co/v0/postings/{slug}?mode=json&limit=1", timeout, retries=2)
        if status == 200 and isinstance(data, list):
            return "" if data else False
    elif ats == "recruitee":
        try:
            r = SESSION.get(f"https://{slug}.recruitee.com/api/offers/", timeout=timeout)
        except requests.RequestException:
            return False  # unknown subdomains fail DNS; treat as "no board"
        if r.status_code == 200 and "offers" in r.text[:200]:
            return ""
        return False
    elif ats == "workday":
        jobs = fetch_workday(slug, timeout, max_age_days=-1)
        return "" if jobs is not None else None
    else:
        return None
    return False if status in (404, 400, 410) else None


# Links to job boards that show up in a company's careers page HTML.
ATS_LINK_PATTERNS = [
    ("greenhouse", re.compile(r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board(?:/js)?\?for=)?([A-Za-z0-9_-]+)")),
    ("greenhouse", re.compile(r"boards-api\.greenhouse\.io/v1/boards/([A-Za-z0-9_-]+)")),
    ("lever_eu", re.compile(r"jobs\.eu\.lever\.co/([A-Za-z0-9._-]+)")),
    ("lever", re.compile(r"jobs\.lever\.co/([A-Za-z0-9._-]+)")),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9._%-]+)")),
    ("workday", re.compile(r"([a-z0-9-]+\.wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_-]+)")),
    ("smartrecruiters", re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9_-]+)")),
    ("workable", re.compile(r"apply\.workable\.com/([A-Za-z0-9_-]+)")),
    ("recruitee", re.compile(r"([a-z0-9-]+)\.recruitee\.com")),
]
_SKIP_SLUGS = {"embed", "api", "v1", "jobs", "careers", "job", "en-us", "search", "static", "assets", "wday", "www"}


def detect_boards(html_text):
    """All (ats, slug) pairs linked from a page, most specific first."""
    out = []
    for ats, pat in ATS_LINK_PATTERNS:
        for m in pat.finditer(html_text or ""):
            slug = "/".join(m.groups()) if ats == "workday" else m.group(1)
            slug = slug.strip("/.")
            if not slug or slug.lower() in _SKIP_SLUGS or (ats, slug) in out:
                continue
            if ats == "workday" and slug.split("/")[1].lower() in _SKIP_SLUGS:
                continue
            out.append((ats, slug))
    return out


# ---------------------------------------------------------------- pre-screening
# Plain-code checks so the Claude scans only open the promising roles.
YEARS_RE = re.compile(r"(\d{1,2})\s*\+?\s*(?:-|–|to)?\s*(\d{1,2})?\s*\+?\s*years?(?:'|’)?\s*(?:of\s+)?(?:\w+\s+){0,4}?(?:experience|exp\b)")
NO_SPONSOR_RE = re.compile(r"(not|unable to|cannot|can't|won't|will not|does not|do not)\s+(?:\w+\s+){0,3}sponsor"
                           r"|without (?:the need for )?(?:current or future )?(?:visa )?sponsorship"
                           r"|no (?:visa )?sponsorship")
CLEARANCE_RE = re.compile(r"security clearance|u\.?s\.? citizen(?:ship)? (?:is )?required|must be a u\.?s\.? citizen"
                          r"|green card holders? only|gc or usc|usc or gc|ts/sci|active secret clearance")
USD_RE = re.compile(r"\$\s?(\d{2,3})(?:,(\d{3})|k)\s*(?:-|–|to)\s*\$?\s?(\d{2,3})(?:,(\d{3})|k)")
LPA_RE = re.compile(r"(?:inr|₹|rs\.?)?\s*(\d{1,3}(?:\.\d)?)\s*(?:-|–|to)\s*(\d{1,3}(?:\.\d)?)\s*(?:lpa|lakhs?|l\b)")
INR_RE = re.compile(r"(?:inr|₹)\s?(\d{1,2}),?(\d{2}),?(\d{3}),?(\d{3})?\s*(?:-|–|to)\s*(?:inr|₹)?\s?(\d{1,2}),?(\d{2}),?(\d{3})")

FIT_KEYWORDS = ["healthcare", "health", "clinical", "medical", "patient", "ai", "artificial intelligence", "llm",
                "machine learning", "generative", "gen ai", "conversational", "chatbot", "design system",
                "user research", "usability", "prototyp", "figma", "front-end", "frontend", "html", "css",
                "javascript", "react", "fintech", "payments", "banking", "b2b", "saas", "enterprise", "data visualization",
                "dashboard", "accessibility", "wcag", "0 to 1", "0-1", "zero to one", "startup", "founding", "mobile",
                "interaction design", "information architecture", "hipaa", "automotive", "workplace", "physical", "hardware",
                "robot", "spatial", "multimodal", "voice"]

BIG_TECH = ["google", "microsoft", "amazon", "apple", "meta", "netflix", "adobe", "salesforce", "atlassian", "uber",
            "intuit", "paypal", "walmart", "nvidia", "oracle", "linkedin", "airbnb", "stripe", "figma", "spotify",
            "booking", "expedia", "visa", "mastercard", "intel", "cisco", "qualcomm", "samsung", "autodesk", "workday",
            "servicenow", "snowflake", "databricks", "openai", "anthropic", "flipkart", "goldman sachs", "jpmorgan",
            "american express", "thoughtworks", "zoho", "freshworks", "phonepe", "razorpay", "swiggy", "zomato", "cred"]

INDIA_TIERS = [  # (tier, label, patterns) lower tier = higher preference
    (1, "Bangalore", ["bangalore", "bengaluru"]),
    (2, "Pune", ["pune"]),
    (2, "Mumbai", ["mumbai", "navi mumbai", "thane"]),
    (3, "Hyderabad", ["hyderabad"]),
    (5, "Delhi NCR", ["delhi", "new delhi", "gurgaon", "gurugram", "noida", "ncr", "faridabad", "ghaziabad"]),
    (4, "Other India", ["chennai", "kolkata", "ahmedabad", "kochi", "jaipur", "chandigarh", "indore", "coimbatore",
                        "india", "remote"]),
]


def india_city(location):
    loc = (location or "").lower()
    best = None
    for tier, label, pats in INDIA_TIERS:
        if any(re.search(r"(?<![a-z])" + p + r"(?![a-z])", loc) for p in pats):
            if label == "Other India" and best:
                continue
            if best is None or tier < best[0]:
                best = (tier, label)
    return best or (4, "Other India")


def screen(job, company):
    """Facts pulled from the posting with plain code. Returns a dict added to each role."""
    desc = job.get("desc") or ""
    title = (job.get("title") or "").lower()
    s = {}
    yrs = [int(m.group(1)) for m in YEARS_RE.finditer(desc) if 0 < int(m.group(1)) <= 20]
    if yrs:
        s["years_min"] = min(yrs)
    if NO_SPONSOR_RE.search(desc):
        s["no_sponsorship_text"] = True
    if CLEARANCE_RE.search(desc):
        s["citizen_or_clearance"] = True
    m = USD_RE.search(desc)
    if m:
        lo = int(m.group(1)) * 1000 if not m.group(2) else int(m.group(1) + m.group(2))
        hi = int(m.group(3)) * 1000 if not m.group(4) else int(m.group(3) + m.group(4))
        s["salary_usd"] = f"{lo:,}-{hi:,}"
    m = LPA_RE.search(desc)
    if m:
        s["salary_lpa"] = [float(m.group(1)), float(m.group(2))]
    else:
        m = INR_RE.search(desc)
        if m:
            lo = int("".join(x for x in m.groups()[:4] if x))
            hi = int("".join(x for x in m.groups()[4:] if x))
            if lo > 100000:
                s["salary_lpa"] = [round(lo / 1e5, 1), round(hi / 1e5, 1)]
    hits = [k for k in FIT_KEYWORDS if re.search(r"(?<![a-z])" + re.escape(k), desc)]
    s["keyword_hits"] = hits[:12]
    cname = normalize_name(company)
    s["big_tech"] = any(cname == b or cname.startswith(b + " ") for b in BIG_TECH)

    score = 50 + min(len(hits), 10) * 3
    if any(w in title for w in ["senior", "sr.", "sr ", "founding", " iii", " ii"]):
        score += 8
    elif re.search(r"\blead\b", title):
        score += 0  # lead roles often ask 7+ years; no bonus, the scan checks the level
    if any(w in title for w in ["junior", "jr", "associate", "entry"]):
        score -= 10
    if s.get("years_min") is not None:
        y = s["years_min"]
        score += 10 if 3 <= y <= 6 else (0 if y in (2, 7) else -20)
    if s.get("citizen_or_clearance"):
        score -= 40
    if s.get("no_sponsorship_text"):
        score -= 25
    if not desc:
        score -= 5
    s["fit"] = max(0, min(100, score))
    return s
