"""Work out which ATS each company's careers page uses, and write config/sources.yaml.

Run:  python -m jobtracker.detect            (all companies)
      python -m jobtracker.detect Stripe Uber (just these)

Strategy per company:
  1. Fetch the careers page (and follow redirects); scan the HTML for links/embeds
     of known ATS boards.
  2. If nothing is found, guess board slugs from the company name and probe the
     public Greenhouse / Lever / Ashby / Workable APIs.
  3. Validate every candidate by actually fetching its job list.
Entries marked `manual: true` in sources.yaml are never overwritten.
"""

from __future__ import annotations

import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from . import ats
from .http import TIMEOUT, session
from .sheet import Company, load_companies

SOURCES_PATH = Path(__file__).resolve().parent.parent / "config" / "sources.yaml"

PATTERNS = [
    ("greenhouse", re.compile(r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board(?:/js)?\?for=)?([A-Za-z0-9_-]+)")),
    ("greenhouse", re.compile(r"greenhouse\.io/embed/job_board(?:/js)?\?for=([A-Za-z0-9_-]+)")),
    ("lever", re.compile(r"jobs\.(?:eu\.)?lever\.co/([A-Za-z0-9_.-]+)")),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)")),
    ("workable", re.compile(r"apply\.workable\.com/([A-Za-z0-9_-]+)")),
    ("smartrecruiters", re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9_-]+)")),
    ("recruitee", re.compile(r"([a-z0-9-]+)\.recruitee\.com")),
]
WORKDAY_RE = re.compile(r"([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_-]+)")
# Recognised but not (yet) supported, so we can report them.
OTHER_ATS = {
    "eightfold": re.compile(r"[a-z0-9-]+\.eightfold\.ai"),
    "phenom": re.compile(r"phenompeople|cdn\.phenom"),
    "oracle-hcm": re.compile(r"oraclecloud\.com/hcmUI/CandidateExperience"),
    "successfactors": re.compile(r"successfactors|jobs\.sap\.com"),
    "icims": re.compile(r"\.icims\.com"),
    "keka": re.compile(r"[a-z0-9-]+\.keka\.com/careers"),
    "darwinbox": re.compile(r"[a-z0-9-]+\.darwinbox\.in"),
    "zoho-recruit": re.compile(r"zohorecruit\.(?:com|in)"),
    "freshteam": re.compile(r"[a-z0-9-]+\.freshteam\.com"),
    "teamtailor": re.compile(r"[a-z0-9-]+\.teamtailor\.com"),
    "hirist/instahyre": re.compile(r"instahyre\.com/(?:job|company)"),
}
IGNORE_SLUGS = {"embed", "js", "jobs", "job_board", "v1", "api", "careers", "www", "static", "assets", "cdn"}


def slug_guesses(name: str) -> list[str]:
    base = re.sub(r"\(.*?\)", "", name).strip()
    first = re.split(r"[\s/]+", base)[0]
    words = re.sub(r"[^a-z0-9 ]", "", base.lower()).split()
    stop = {"india", "labs", "technology", "tech", "global", "group", "inc", "digital", "payments", "money", "the"}
    core = [w for w in words if w not in stop] or words
    cands = [
        "".join(words),
        "".join(core),
        "-".join(words),
        "-".join(core),
        re.sub(r"[^a-z0-9]", "", first.lower()),
        "".join(core) + "hq",
        "".join(core) + "careers",
    ]
    out = []
    for c in cands:
        if c and c not in out:
            out.append(c)
    return out


def validate(platform: str, src: dict) -> int | None:
    """Return the number of open jobs if the board works, else None."""
    try:
        jobs = ats.FETCHERS[platform]("probe", src)
    except Exception:
        return None
    return len(jobs)


def scan_page(url: str) -> tuple[list[tuple[str, dict]], list[str], str]:
    """Return (candidate sources, other ATS names seen, final URL)."""
    try:
        r = session.get(url, timeout=TIMEOUT, allow_redirects=True)
        text = r.url + "\n" + r.text
        final = r.url
    except Exception as e:
        return [], [f"fetch-error: {type(e).__name__}"], url
    cands: list[tuple[str, dict]] = []
    for platform, rx in PATTERNS:
        for slug in rx.findall(text):
            slug = slug.strip(".").split("?")[0]
            if slug.lower() in IGNORE_SLUGS:
                continue
            src = {"board": slug}
            if platform == "lever" and "jobs.eu.lever.co" in text:
                src["eu"] = True
            if (platform, src) not in cands:
                cands.append((platform, src))
    for tenant, wd, site in WORKDAY_RE.findall(text):
        if site.lower() in {"wday", "job", "details"}:
            continue
        src = {"host": f"{tenant}.{wd}.myworkdayjobs.com", "tenant": tenant, "site": site}
        if ("workday", src) not in cands:
            cands.append(("workday", src))
    others = [name for name, rx in OTHER_ATS.items() if rx.search(text)]
    return cands, others, final


LINK_RE = re.compile(r"""href=["']([^"'#]+)["'][^>]*>(.*?)</a>""", re.I | re.S)
JOBBY = re.compile(r"job|opening|position|role|vacanc|opportunit|search|join|apply|career", re.I)


def follow_links(base_url: str, html_text: str, limit: int = 6) -> list[str]:
    """Pick links on the careers page that probably lead to the job list."""
    from urllib.parse import urljoin, urlparse

    base_host = urlparse(base_url).netloc.split(":")[0]
    root = ".".join(base_host.split(".")[-2:])
    out: list[str] = []
    for href, label in LINK_RE.findall(html_text):
        url = urljoin(base_url, href.strip())
        if not url.startswith("http") or url.rstrip("/") == base_url.rstrip("/"):
            continue
        host = urlparse(url).netloc
        if root not in host:  # stay on the company's own domain (ATS hosts are caught by scan_page)
            continue
        text = re.sub(r"<[^>]+>", " ", label)
        if JOBBY.search(text) or JOBBY.search(urlparse(url).path):
            if url not in out:
                out.append(url)
        if len(out) >= limit:
            break
    return out


def detect_one(c: Company) -> dict:
    entry: dict = {"careers_url": c.careers_url}
    cands, others, final = scan_page(c.careers_url) if c.careers_url else ([], [], "")
    if final and final != c.careers_url:
        entry["resolved_url"] = final
    for platform, src in cands:
        n = validate(platform, src)
        if n is not None:
            return {**entry, "platform": platform, **src, "open_jobs": n, "found_by": "page"}
    # one level deeper: "Open roles" / "Search jobs" links often lead to the real board
    if c.careers_url and not any(o.startswith("fetch-error") for o in others):
        try:
            page = session.get(final or c.careers_url, timeout=TIMEOUT).text
        except Exception:
            page = ""
        for link in follow_links(final or c.careers_url, page):
            sub, sub_others, _ = scan_page(link)
            others += [o for o in sub_others if o not in others and not o.startswith("fetch-error")]
            for platform, src in sub:
                n = validate(platform, src)
                if n is not None:
                    return {**entry, "platform": platform, **src, "open_jobs": n, "found_by": f"link {link}"}
    for slug in slug_guesses(c.name):
        for platform in ("greenhouse", "lever", "ashby", "workable"):
            n = validate(platform, {"board": slug})
            if n:  # a guessed slug must have at least one job, to avoid false positives
                return {**entry, "platform": platform, "board": slug, "open_jobs": n, "found_by": "guess"}
    entry["platform"] = "unsupported"
    if others:
        entry["seen"] = others
    return entry


def main(argv: list[str]) -> None:
    companies = load_companies()
    existing = yaml.safe_load(SOURCES_PATH.read_text()) if SOURCES_PATH.exists() else {}
    existing = existing or {}
    if "--unsupported" in argv:  # only retry companies we couldn't place yet (incl. new sheet rows)
        argv = [a for a in argv if a != "--unsupported"]
        companies = [c for c in companies if (existing.get(c.name) or {}).get("platform", "unsupported") == "unsupported"]
    if argv:
        wanted = {a.lower() for a in argv}
        companies = [c for c in companies if c.name.lower() in wanted]

    todo = [c for c in companies if not (existing.get(c.name) or {}).get("manual")]
    with ThreadPoolExecutor(max_workers=16) as pool:
        results = dict(zip((c.name for c in todo), pool.map(detect_one, todo)))

    merged = dict(existing)
    merged.update(results)
    ordered = {c.name: merged[c.name] for c in load_companies() if c.name in merged}
    SOURCES_PATH.parent.mkdir(parents=True, exist_ok=True)
    SOURCES_PATH.write_text(yaml.safe_dump(ordered, sort_keys=False, allow_unicode=True))

    by_platform: dict[str, int] = {}
    for v in ordered.values():
        by_platform[v["platform"]] = by_platform.get(v["platform"], 0) + 1
    print(f"Wrote {SOURCES_PATH} ({len(ordered)} companies)")
    for p, n in sorted(by_platform.items(), key=lambda x: -x[1]):
        print(f"  {p:16} {n}")


if __name__ == "__main__":
    main(sys.argv[1:])
