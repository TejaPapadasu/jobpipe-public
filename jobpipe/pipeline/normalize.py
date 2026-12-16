"""Normalize jobs from any source: HTML to text, canonical URLs, location/country/remote parsing, stable IDs."""

from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from jobpipe.models import Job, hash_job_id

US_STATES = {
    "AL": "alabama", "AK": "alaska", "AZ": "arizona", "AR": "arkansas", "CA": "california", "CO": "colorado",
    "CT": "connecticut", "DE": "delaware", "FL": "florida", "GA": "georgia", "HI": "hawaii", "ID": "idaho",
    "IL": "illinois", "IN": "indiana", "IA": "iowa", "KS": "kansas", "KY": "kentucky", "LA": "louisiana",
    "ME": "maine", "MD": "maryland", "MA": "massachusetts", "MI": "michigan", "MN": "minnesota",
    "MS": "mississippi", "MO": "missouri", "MT": "montana", "NE": "nebraska", "NV": "nevada",
    "NH": "new hampshire", "NJ": "new jersey", "NM": "new mexico", "NY": "new york", "NC": "north carolina",
    "ND": "north dakota", "OH": "ohio", "OK": "oklahoma", "OR": "oregon", "PA": "pennsylvania",
    "RI": "rhode island", "SC": "south carolina", "SD": "south dakota", "TN": "tennessee", "TX": "texas",
    "UT": "utah", "VT": "vermont", "VA": "virginia", "WA": "washington", "WV": "west virginia",
    "WI": "wisconsin", "WY": "wyoming", "DC": "district of columbia",
}
US_CITIES = (
    "san francisco", "seattle", "new york", "nyc", "boston", "austin", "los angeles", "palo alto", "mountain view",
    "menlo park", "sunnyvale", "san jose", "cupertino", "redmond", "bellevue", "kirkland", "chicago", "washington, d.c",
    "washington dc", "denver", "atlanta", "dallas", "houston", "san diego", "pittsburgh", "philadelphia", "miami",
    "bay area", "silicon valley", "hawthorne", "fremont", "santa clara", "san mateo", "redwood city", "irvine",
    "portland", "salt lake city", "raleigh", "research triangle", "phoenix", "detroit", "minneapolis", "nashville",
    "brooklyn", "cambridge, ma", "starbase", "mcgregor", "cape canaveral", "bastrop",
)
NON_US = {
    "united kingdom": "GB", "uk": "GB", "london": "GB", "england": "GB", "ireland": "IE", "dublin": "IE",
    "france": "FR", "paris": "FR", "germany": "DE", "munich": "DE", "berlin": "DE", "zurich": "CH",
    "switzerland": "CH", "netherlands": "NL", "amsterdam": "NL", "canada": "CA", "toronto": "CA",
    "vancouver": "CA", "montreal": "CA", "india": "IN", "bangalore": "IN", "bengaluru": "IN", "hyderabad": "IN",
    "singapore": "SG", "japan": "JP", "tokyo": "JP", "korea": "KR", "seoul": "KR", "australia": "AU",
    "sydney": "AU", "china": "CN", "beijing": "CN", "shanghai": "CN", "hong kong": "HK", "israel": "IL",
    "tel aviv": "IL", "poland": "PL", "warsaw": "PL", "spain": "ES", "madrid": "ES", "brazil": "BR",
    "mexico": "MX", "taiwan": "TW", "sweden": "SE", "stockholm": "SE", "denmark": "DK", "copenhagen": "DK",
    "italy": "IT", "milan": "IT", "belgium": "BE", "brussels": "BE", "austria": "AT", "vienna": "AT",
    "emea": "XX", "apac": "XX", "latam": "XX", "europe": "XX",
}
_US_STATE_CODE = re.compile(r",\s*(" + "|".join(US_STATES) + r")\b")
_TAG = re.compile(r"<[^>]+>")
_BLOCK = re.compile(r"</?(p|div|br|li|ul|ol|h[1-6]|tr|section)\b[^>]*>", re.I)


def html_to_text(raw: str | None) -> str:
    if not raw:
        return ""
    text = html.unescape(raw)
    if "<" in text and ">" in text:
        text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", text)
        text = re.sub(r"(?i)<li\b[^>]*>", "\n- ", text)
        text = _BLOCK.sub("\n", text)
        text = _TAG.sub(" ", text)
        text = html.unescape(text)
    text = text.replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def countries_in(location: str) -> set[str]:
    loc = location.lower()
    found: set[str] = set()
    if re.search(r"united states|\busa\b|\bu\.s\.|\bus\b|\bus-|-us\b|americas", loc) or _US_STATE_CODE.search(location):
        found.add("US")
    if any(name in loc for name in US_STATES.values() if name not in ("washington", "georgia")) or any(c in loc for c in US_CITIES):
        found.add("US")
    for name, code in NON_US.items():
        if re.search(r"\b" + re.escape(name) + r"\b", loc):
            found.add(code)
    return found


def primary_country(location: str, hint: str | None = None) -> str | None:
    found = countries_in(location)
    if hint:
        h = hint.strip().upper()
        found.add("US" if h in ("US", "USA", "UNITED STATES") else h)
    if "US" in found:
        return "US"
    return sorted(found)[0] if found else None


def remote_kind(location: str, *hints: str | None) -> str:
    text = " ".join([location] + [h for h in hints if h]).lower()
    if "hybrid" in text:
        return "hybrid"
    if "remote" in text:
        return "remote"
    if re.search(r"on-?site|in[- ]office|in person", text):
        return "onsite"
    return "unknown"


def canonical_url(url: str) -> str:
    parts = urlsplit(url.strip())
    query = [(k, v) for k, v in parse_qsl(parts.query) if not k.lower().startswith(("utm_", "gh_src", "source", "ref", "trk", "lever-origin"))]
    return urlunsplit((parts.scheme.lower() or "https", parts.netloc.lower(), parts.path.rstrip("/"), urlencode(query), ""))


def parse_time(value) -> datetime | None:
    if value in (None, "", 0):
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000 if value > 1e11 else value, tz=timezone.utc)
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def finalize(job: Job) -> Job:
    """Fill the derived fields every source shares."""
    job.title = re.sub(r"\s+", " ", job.title).strip()
    job.company = job.company.strip()
    job.url = canonical_url(job.url)
    if job.country is None and job.location:
        job.country = primary_country(job.location)
    if job.remote == "unknown":
        job.remote = remote_kind(job.location)
    if not job.job_id:
        if job.ats and job.ats_job_id:
            job.job_id = f"{job.ats}:{job.board_token or job.company.lower()}:{job.ats_job_id}"
        else:
            job.job_id = hash_job_id(job.company, job.title, job.location)
    return job
