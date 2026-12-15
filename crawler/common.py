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
    "Europe (region)": ["europe", "\\bemea\\b", "\\beu\\b"],
}
ISO_TO_COUNTRY = {"CA": "Canada", "GB": "United Kingdom", "UK": "United Kingdom", "IE": "Ireland",
                  "NL": "Netherlands", "FI": "Finland", "DE": "Germany", "FR": "France", "ES": "Spain",
                  "PT": "Portugal", "SE": "Sweden", "DK": "Denmark", "NO": "Norway", "CH": "Switzerland",
                  "BE": "Belgium", "AT": "Austria", "IT": "Italy", "PL": "Poland", "CZ": "Czechia",
                  "EE": "Estonia", "AU": "Australia", "AE": "United Arab Emirates", "SG": "Singapore"}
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
