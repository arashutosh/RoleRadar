"""Main entry point: fetch jobs, filter, match with Claude, email new matches.

    python -m jobtracker.run              full run (needs ANTHROPIC_API_KEY + SMTP_* env vars)
    python -m jobtracker.run --dry-run    fetch + rule filters only; no Claude, no email, no state change
    python -m jobtracker.run --no-email   full matching, but write the digest to output/ instead of sending
    python -m jobtracker.run --only Stripe --only Agoda    limit to some companies (handy for testing)
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path

import yaml

from . import ats, emailer
from .ats import Job

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
STATE_PATH = ROOT / "state" / "seen.json"
OUTPUT = ROOT / "output"

log = logging.getLogger("jobtracker")


def load_state() -> dict:
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text())
    return {"seen": {}, "matches": []}


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    # drop seen-keys older than 120 days so the file doesn't grow forever
    cutoff = date.today().toordinal() - 120
    state["seen"] = {k: v for k, v in state["seen"].items() if date.fromisoformat(v).toordinal() >= cutoff}
    state["matches"] = state["matches"][-500:]
    STATE_PATH.write_text(json.dumps(state, indent=1, sort_keys=True))


def fetch_all(sources: dict) -> tuple[list[Job], list[str], int]:
    def one(item):
        name, src = item
        try:
            return name, ats.FETCHERS[src["platform"]](name, src), None
        except Exception as e:
            return name, [], f"{name}: {type(e).__name__}: {e}"

    usable = [(n, s) for n, s in sources.items() if s.get("platform") in ats.FETCHERS]
    jobs, errors = [], []
    with ThreadPoolExecutor(max_workers=12) as pool:
        for name, js, err in pool.map(one, usable):
            jobs.extend(js)
            if err:
                errors.append(err)
    return jobs, errors, len(usable)


def location_ok(job: Job, rules: dict) -> bool:
    loc = job.location.lower()
    if not loc.strip():
        return rules.get("keep_blank", True)
    def has(term: str) -> bool:  # whole words, so "india" doesn't match "Indiana"
        return re.search(rf"\b{re.escape(term)}\b", loc) is not None

    if any(has(c) for c in rules["cities"]):
        return True
    if any(has(c) for c in rules.get("other_cities", [])):
        return False  # only names Indian cities that aren't on the list
    if has("india"):
        return True  # India with no city named: let Claude decide from the description
    if not any(w in loc for w in rules["remote_words"]):
        return False
    if any(r in loc for r in rules["remote_ok"]):
        return True
    # Plain "Remote" with nothing else; "Remote, Finland" / "Chicago, Remote" are dropped.
    residue = loc
    for w in rules["remote_words"]:
        residue = residue.replace(w, "")
    return not re.sub(r"[\s,;()\-/|]+", "", residue)


def title_ok(job: Job, excludes: list[str]) -> bool:
    t = f" {job.title.lower()} "
    return not any(x in t for x in excludes)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-email", action="store_true")
    ap.add_argument("--only", action="append", default=[])
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    for noisy in ("httpx", "httpx2", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    settings = yaml.safe_load((CONFIG / "settings.yaml").read_text())
    sources = yaml.safe_load((CONFIG / "sources.yaml").read_text())
    if args.only:
        wanted = {o.lower() for o in args.only}
        sources = {k: v for k, v in sources.items() if k.lower() in wanted}

    state = load_state()
    jobs, errors, n_sources = fetch_all(sources)
    for e in errors:
        log.warning("fetch failed: %s", e)
    log.info("fetched %d postings from %d companies", len(jobs), n_sources - len(errors))

    new = [j for j in {j.key: j for j in jobs}.values() if j.key not in state["seen"]]
    filtered = [j for j in new if location_ok(j, settings["location"]) and title_ok(j, settings["title_exclude"])]
    log.info("%d new postings, %d pass location/title rules", len(new), len(filtered))

    if args.dry_run:
        by_co: dict[str, int] = {}
        for j in filtered:
            by_co[j.company] = by_co.get(j.company, 0) + 1
        for co, n in sorted(by_co.items(), key=lambda x: -x[1]):
            print(f"  {n:4}  {co}")
        print(f"Dry run: {len(filtered)} postings would go to Claude title triage. Nothing saved.")
        return 0

    from .matcher import Matcher  # imported here so --dry-run works without the SDK configured

    matcher = Matcher((CONFIG / "profile.md").read_text(), settings)
    today = date.today().isoformat()

    shortlisted = matcher.triage(filtered) if filtered else []
    log.info("%d shortlisted by title", len(shortlisted))

    cap = settings.get("max_scored_per_run", 120)
    to_score, deferred = shortlisted[:cap], shortlisted[cap:]
    deferred_keys = {j.key for j in deferred}

    def score_one(job: Job):
        try:
            return job, matcher.score(job), None
        except Exception as e:
            return job, None, e

    matches, failed_keys = [], set()
    with ThreadPoolExecutor(max_workers=4) as pool:
        for job, sc, err in pool.map(score_one, to_score):
            if err:
                log.warning("scoring failed for %s (%s): %s", job.title, job.company, err)
                failed_keys.add(job.key)
                continue
            log.info("%3d  %s — %s", sc.score, job.title, job.company)
            if sc.score >= settings.get("min_score", 70) and sc.verdict != "no":
                matches.append(
                    {
                        "job": {"company": job.company, "title": job.title, "location": job.location, "url": job.url, "key": job.key},
                        "score": sc.model_dump(),
                        "found": today,
                    }
                )
    matches.sort(key=lambda m: -m["score"]["score"])

    stats = {
        "companies_ok": n_sources - len(errors),
        "companies_failed": len(errors),
        "new_jobs": len(new),
        "triaged": len(shortlisted),
        "scored": len(to_score) - len(failed_keys),
        "deferred": len(deferred),
    }
    OUTPUT.mkdir(exist_ok=True)
    html_body = emailer.render_html(matches, stats)
    (OUTPUT / "digest.html").write_text(html_body)
    (OUTPUT / "matches.json").write_text(json.dumps(matches, indent=1))

    if matches and not args.no_email:
        subject = f"{len(matches)} new job match{'es' if len(matches) != 1 else ''}: " + ", ".join(
            sorted({m['job']['company'] for m in matches})[:4]
        )
        emailer.send(subject, html_body, emailer.render_text(matches), to=settings.get("email_to"))
        log.info("emailed %d matches", len(matches))
    elif matches:
        log.info("--no-email: digest written to %s", OUTPUT / "digest.html")
    else:
        log.info("no new matches this run")

    # Mark everything we've dealt with as seen; leave deferred and failed jobs for the next run.
    for j in new:
        if j.key not in deferred_keys and j.key not in failed_keys:
            state["seen"][j.key] = today
    state["matches"].extend(matches)
    state["last_run"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    state["last_stats"] = stats
    save_state(state)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
