"""Job-board fetchers for common applicant-tracking systems (ATS).

Each fetcher takes the source config for one company and returns a list of Job.
Descriptions are fetched lazily (only for jobs that survive the cheap filters),
because some boards only return them from a per-job endpoint.
"""

from __future__ import annotations

import html
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from .http import TIMEOUT, session


@dataclass
class Job:
    company: str
    platform: str
    job_id: str
    title: str
    location: str
    url: str
    description: str | None = None
    meta: dict = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.platform}:{self.meta.get('board', '')}:{self.job_id}"


_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def html_to_text(s: str | None) -> str:
    if not s:
        return ""
    s = html.unescape(s)  # Greenhouse double-escapes its HTML
    s = re.sub(r"(?i)<\s*(br|/p|/li|/h\d|/div)\s*/?>", "\n", s)
    s = _TAG_RE.sub(" ", s)
    s = html.unescape(s)
    lines = [_WS_RE.sub(" ", line).strip() for line in s.splitlines()]
    return "\n".join(line for line in lines if line)


def _get_json(url: str, **kw):
    r = session.get(url, timeout=TIMEOUT, **kw)
    r.raise_for_status()
    return r.json()


def _post_json(url: str, payload: dict, **kw):
    r = session.post(url, json=payload, timeout=TIMEOUT, **kw)
    r.raise_for_status()
    return r.json()


# --------------------------------------------------------------------------- Greenhouse
def greenhouse(company: str, src: dict) -> list[Job]:
    board = src["board"]
    data = _get_json(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs", params={"content": "true"})
    jobs = []
    for j in data.get("jobs", []):
        jobs.append(
            Job(
                company=company,
                platform="greenhouse",
                job_id=str(j["id"]),
                title=j.get("title", ""),
                location=(j.get("location") or {}).get("name", ""),
                url=j.get("absolute_url", ""),
                description=html_to_text(j.get("content")),
                meta={"board": board},
            )
        )
    return jobs


# --------------------------------------------------------------------------- Lever
def lever(company: str, src: dict) -> list[Job]:
    board = src["board"]
    host = "api.eu.lever.co" if src.get("eu") else "api.lever.co"
    data = _get_json(f"https://{host}/v0/postings/{board}", params={"mode": "json"})
    jobs = []
    for j in data:
        cats = j.get("categories") or {}
        locs = cats.get("allLocations") or [cats.get("location") or ""]
        desc_parts = [j.get("descriptionPlain") or ""]
        for lst in j.get("lists") or []:
            desc_parts.append(lst.get("text", ""))
            desc_parts.append(html_to_text(lst.get("content")))
        desc_parts.append(j.get("additionalPlain") or "")
        jobs.append(
            Job(
                company=company,
                platform="lever",
                job_id=j["id"],
                title=j.get("text", ""),
                location=", ".join(l for l in locs if l) + (f" ({j['workplaceType']})" if j.get("workplaceType") else ""),
                url=j.get("hostedUrl", ""),
                description="\n".join(p for p in desc_parts if p),
                meta={"board": board},
            )
        )
    return jobs


# --------------------------------------------------------------------------- Ashby
def ashby(company: str, src: dict) -> list[Job]:
    board = src["board"]
    data = _get_json(f"https://api.ashbyhq.com/posting-api/job-board/{board}", params={"includeCompensation": "true"})
    jobs = []
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j.get("location") or ""] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
        loc = ", ".join(l for l in locs if l)
        if j.get("isRemote"):
            loc += " (Remote)"
        jobs.append(
            Job(
                company=company,
                platform="ashby",
                job_id=j["id"],
                title=j.get("title", ""),
                location=loc,
                url=j.get("jobUrl", ""),
                description=j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml")),
                meta={"board": board},
            )
        )
    return jobs


# --------------------------------------------------------------------------- Workable
def workable(company: str, src: dict) -> list[Job]:
    board = src["board"]
    data = _get_json(f"https://apply.workable.com/api/v1/widget/accounts/{board}")
    jobs = []
    for j in data.get("jobs", []):
        loc = ", ".join(x for x in [j.get("city"), j.get("state"), j.get("country")] if x)
        if j.get("telecommuting"):
            loc += " (Remote)"
        jobs.append(
            Job(
                company=company,
                platform="workable",
                job_id=j["shortcode"],
                title=j.get("title", ""),
                location=loc,
                url=j.get("url") or f"https://apply.workable.com/{board}/j/{j['shortcode']}/",
                meta={"board": board},
            )
        )
    return jobs


def _workable_desc(job: Job) -> str:
    d = _get_json(f"https://apply.workable.com/api/v2/accounts/{job.meta['board']}/jobs/{job.job_id}")
    return "\n".join(html_to_text(d.get(k)) for k in ("description", "requirements", "benefits"))


# --------------------------------------------------------------------------- SmartRecruiters
def smartrecruiters(company: str, src: dict) -> list[Job]:
    board = src["board"]
    jobs, offset = [], 0
    while True:
        data = _get_json(
            f"https://api.smartrecruiters.com/v1/companies/{board}/postings",
            params={"limit": 100, "offset": offset, **({"country": src["country"]} if src.get("country") else {})},
        )
        for j in data.get("content", []):
            loc = j.get("location") or {}
            loc_s = ", ".join(x for x in [loc.get("city"), loc.get("region"), loc.get("country", "").upper()] if x)
            if loc.get("remote"):
                loc_s += " (Remote)"
            jobs.append(
                Job(
                    company=company,
                    platform="smartrecruiters",
                    job_id=j["id"],
                    title=j.get("name", ""),
                    location=loc_s,
                    url=f"https://jobs.smartrecruiters.com/{board}/{j['id']}",
                    meta={"board": board},
                )
            )
        offset += 100
        if offset >= data.get("totalFound", 0) or offset >= 2000:
            break
    return jobs


def _smartrecruiters_desc(job: Job) -> str:
    d = _get_json(f"https://api.smartrecruiters.com/v1/companies/{job.meta['board']}/postings/{job.job_id}")
    secs = (d.get("jobAd") or {}).get("sections") or {}
    return "\n".join(html_to_text((secs.get(k) or {}).get("text")) for k in secs)


# --------------------------------------------------------------------------- Workday
# Workday rate-limits hard when several tenants are hit at once, so fetch them one at a time.
_WORKDAY_LOCK = threading.Lock()


def _workday_post(api: str, payload: dict) -> dict:
    for attempt in range(3):
        r = session.post(api, json=payload, timeout=TIMEOUT)
        if r.status_code != 429:
            r.raise_for_status()
            return r.json()
        time.sleep(min(float(r.headers.get("Retry-After") or 0) or 5 * (attempt + 1), 20))
    r.raise_for_status()
    return {}


def workday(company: str, src: dict) -> list[Job]:
    """src: {host: "adobe.wd5.myworkdayjobs.com", tenant: "adobe", site: "external_experienced"}"""
    with _WORKDAY_LOCK:
        return _workday(company, src)


def _workday(company: str, src: dict) -> list[Job]:
    host, tenant, site = src["host"], src["tenant"], src["site"]
    api = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
    search = src.get("search", "India")
    jobs, offset, total = [], 0, None
    while True:
        data = _workday_post(api, {"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": search})
        if total is None:  # Workday only reports the total on the first page
            total = data.get("total", 0)
        data["total"] = total
        time.sleep(0.5)
        posts = data.get("jobPostings", [])
        for j in posts:
            path = j.get("externalPath", "")
            loc = j.get("locationsText", "") or ""
            if not loc or re.fullmatch(r"\d+ Locations?", loc):
                # e.g. /job/India-Bengaluru-Karnataka/Title_JR123 -> "India Bengaluru Karnataka"
                seg = path.split("/")[2] if path.count("/") >= 3 else ""
                loc = f"{seg.replace('-', ' ')} ({loc})" if loc else seg.replace("-", " ")
            jobs.append(
                Job(
                    company=company,
                    platform="workday",
                    job_id=path.rsplit("_", 1)[-1] or path,
                    title=j.get("title", ""),
                    location=loc,
                    url=f"https://{host}/en-US/{site}{path}",
                    meta={"board": f"{tenant}/{site}", "host": host, "tenant": tenant, "site": site, "path": path},
                )
            )
        offset += 20
        if not posts or offset >= data.get("total", 0) or offset >= 1000:
            break
    return jobs


def _workday_desc(job: Job) -> str:
    m = job.meta
    with _WORKDAY_LOCK:
        d = _get_json(f"https://{m['host']}/wday/cxs/{m['tenant']}/{m['site']}{m['path']}")
        time.sleep(0.5)
    info = d.get("jobPostingInfo") or {}
    return html_to_text(info.get("jobDescription"))


# --------------------------------------------------------------------------- Recruitee
def recruitee(company: str, src: dict) -> list[Job]:
    board = src["board"]
    data = _get_json(f"https://{board}.recruitee.com/api/offers/")
    jobs = []
    for j in data.get("offers", []):
        loc = j.get("location") or ", ".join(x for x in [j.get("city"), j.get("country")] if x)
        if j.get("remote"):
            loc += " (Remote)"
        jobs.append(
            Job(
                company=company,
                platform="recruitee",
                job_id=str(j["id"]),
                title=j.get("title", ""),
                location=loc,
                url=j.get("careers_url", ""),
                description=html_to_text((j.get("description") or "") + (j.get("requirements") or "")),
                meta={"board": board},
            )
        )
    return jobs


# --------------------------------------------------------------------------- Amazon
def amazon(company: str, src: dict) -> list[Job]:
    jobs, offset = [], 0
    cats = src.get("categories", ["software-development"])
    while True:
        params = [("normalized_country_code[]", "IND"), ("result_limit", "100"), ("offset", str(offset)), ("sort", "recent")]
        params += [("category[]", c) for c in cats]
        data = _get_json("https://www.amazon.jobs/en/search.json", params=params)
        batch = data.get("jobs", [])
        for j in batch:
            desc = "\n".join(
                html_to_text(j.get(k)) for k in ("description", "basic_qualifications", "preferred_qualifications")
            )
            jobs.append(
                Job(
                    company=company,
                    platform="amazon",
                    job_id=str(j.get("id_icims") or j.get("id")),
                    title=j.get("title", ""),
                    location=j.get("normalized_location") or j.get("location", ""),
                    url="https://www.amazon.jobs" + j.get("job_path", ""),
                    description=desc,
                    meta={"board": "amazon"},
                )
            )
        offset += 100
        if not batch or offset >= data.get("hits", 0) or offset >= 1000:
            break
    return jobs


# --------------------------------------------------------------------------- Google
_GOOGLE_DS1 = re.compile(r"AF_initDataCallback\(\{key: 'ds:1', hash: '\d+', data:(.*?), sideChannel: \{\}\}\);</script>", re.S)


def google(company: str, src: dict) -> list[Job]:
    import json

    jobs = []
    for q in src.get("queries", ["software engineer"]):
        for page in range(1, 11):
            r = session.get(
                "https://www.google.com/about/careers/applications/jobs/results",
                params={"location": "India", "q": q, "page": page},
                timeout=TIMEOUT,
            )
            r.raise_for_status()
            m = _GOOGLE_DS1.search(r.text)
            if not m:
                break
            data = json.loads(m.group(1))
            batch = data[0] or []
            for j in batch:
                locs = "; ".join(l[0] for l in (j[9] or []) if l)
                desc = "\n".join(html_to_text((j[i] or [None, ""])[1]) for i in (10, 3, 4, 19))
                jobs.append(
                    Job(
                        company=company,
                        platform="google",
                        job_id=str(j[0]),
                        title=j[1],
                        location=locs,
                        url=f"https://www.google.com/about/careers/applications/jobs/results/{j[0]}",
                        description=desc,
                        meta={"board": "google"},
                    )
                )
            if len(batch) < 20:
                break
    dedup = {j.job_id: j for j in jobs}
    return list(dedup.values())


# --------------------------------------------------------------------------- Atlassian
def atlassian(company: str, src: dict) -> list[Job]:
    data = _get_json("https://www.atlassian.com/endpoint/careers/listings")
    jobs = []
    for j in data:
        jobs.append(
            Job(
                company=company,
                platform="atlassian",
                job_id=str(j.get("id")),
                title=j.get("title", ""),
                location="; ".join(j.get("locations") or []),
                url=f"https://www.atlassian.com/company/careers/details/{j.get('id')}",
                description=html_to_text((j.get("overview") or "") + (j.get("responsibilities") or "") + (j.get("qualifications") or "")),
                meta={"board": "atlassian"},
            )
        )
    return jobs


FETCHERS: dict[str, Callable[[str, dict], list[Job]]] = {
    "amazon": amazon,
    "google": google,
    "atlassian": atlassian,
    "greenhouse": greenhouse,
    "lever": lever,
    "ashby": ashby,
    "workable": workable,
    "smartrecruiters": smartrecruiters,
    "workday": workday,
    "recruitee": recruitee,
}

_DESC_FETCHERS: dict[str, Callable[[Job], str]] = {
    "workable": _workable_desc,
    "smartrecruiters": _smartrecruiters_desc,
    "workday": _workday_desc,
}


def ensure_description(job: Job) -> str:
    if job.description is None:
        fn = _DESC_FETCHERS.get(job.platform)
        try:
            job.description = fn(job) if fn else ""
        except Exception as e:  # a missing description shouldn't drop the job
            job.description = f"(description unavailable: {e})"
    return job.description
