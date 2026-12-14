"""Load the company list from the public Google Sheet (CSV export, no auth needed)."""

import csv
import io
import os
from dataclasses import dataclass

from .http import session

DEFAULT_SHEET_ID = "10PGscQx2g-SIU1ary2wdHMX-3MdLMHB5SF1iN2Z95Rc"
TAB = "Companies"


@dataclass
class Company:
    name: str
    careers_url: str
    category: str = ""
    pay_tier: str = ""
    hubs: str = ""
    work_model: str = ""
    ncr_office: str = ""
    status: str = ""


def load_companies(sheet_id: str | None = None) -> list[Company]:
    sheet_id = sheet_id or os.environ.get("SHEET_ID") or DEFAULT_SHEET_ID
    url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/gviz/tq?tqx=out:csv&sheet={TAB}"
    resp = session.get(url, timeout=30)
    resp.raise_for_status()
    rows = csv.DictReader(io.StringIO(resp.content.decode("utf-8")))
    companies = []
    for r in rows:
        name = (r.get("Company") or "").strip()
        if not name:
            continue
        companies.append(
            Company(
                name=name,
                careers_url=(r.get("Careers page") or "").strip(),
                category=(r.get("Category") or "").strip(),
                pay_tier=(r.get("Pay tier @ ~1.5 yr (approx)") or "").strip(),
                hubs=(r.get("India hubs") or "").strip(),
                work_model=(r.get("Work model (verify on JD)") or "").strip(),
                ncr_office=(r.get("NCR office?") or "").strip(),
                status=(r.get("Status") or "").strip(),
            )
        )
    return companies
