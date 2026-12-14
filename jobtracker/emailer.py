"""Build and send the match digest over SMTP (Gmail app password, Resend SMTP, etc.)."""

from __future__ import annotations

import html
import os
import smtplib
from email.message import EmailMessage


def render_html(matches: list[dict], stats: dict) -> str:
    rows = []
    for m in matches:
        j, s = m["job"], m["score"]
        badge = "#1a7f37" if s["score"] >= 85 else "#9a6700"
        rows.append(
            f"""
<tr><td style="padding:14px 0;border-bottom:1px solid #e5e5e5">
  <div style="font-size:16px"><b><a href="{html.escape(j['url'])}" style="color:#0b57d0;text-decoration:none">{html.escape(j['title'])}</a></b>
    <span style="background:{badge};color:#fff;border-radius:10px;padding:1px 8px;font-size:12px;margin-left:6px">{s['score']}</span></div>
  <div style="color:#555;font-size:13px;margin:2px 0 6px">{html.escape(j['company'])} · {html.escape(j['location'] or 'location not listed')}
    · {html.escape(s['work_model'])} · asks {html.escape(s['experience_required'])}</div>
  <div style="font-size:14px">{html.escape(s['why'])}</div>
  {f'<div style="font-size:13px;color:#8a4600;margin-top:4px">Watch out: {html.escape(s["concerns"])}</div>' if s['concerns'] else ''}
</td></tr>"""
        )
    footer = (
        f"Checked {stats['companies_ok']} companies ({stats['companies_failed']} failed), "
        f"{stats['new_jobs']} new postings, {stats['triaged']} shortlisted by title, {stats['scored']} read in full."
    )
    if stats.get("deferred"):
        footer += f" {stats['deferred']} left for the next run (per-run cap)."
    return f"""<!doctype html><html><body style="font-family:-apple-system,Segoe UI,Roboto,sans-serif;max-width:680px;margin:auto;color:#1f1f1f">
<h2 style="margin-bottom:4px">{len(matches)} new role{'s' if len(matches) != 1 else ''} that fit you</h2>
<table style="width:100%;border-collapse:collapse">{''.join(rows)}</table>
<p style="color:#777;font-size:12px;margin-top:18px">{html.escape(footer)}</p>
</body></html>"""


def render_text(matches: list[dict]) -> str:
    out = []
    for m in matches:
        j, s = m["job"], m["score"]
        out.append(f"[{s['score']}] {j['title']} — {j['company']} ({j['location']})\n{j['url']}\n{s['why']}\n")
    return "\n".join(out)


def send(subject: str, html_body: str, text_body: str, to: str | None = None) -> None:
    host = os.environ.get("SMTP_HOST") or "smtp.gmail.com"
    port = int(os.environ.get("SMTP_PORT") or "465")
    user = os.environ["SMTP_USER"]
    password = os.environ["SMTP_PASSWORD"]
    to = os.environ.get("EMAIL_TO") or to or user

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = os.environ.get("EMAIL_FROM", user)
    msg["To"] = to
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")

    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=30) as s:
            s.login(user, password)
            s.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=30) as s:
            s.starttls()
            s.login(user, password)
            s.send_message(msg)
