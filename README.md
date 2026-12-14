# RoleRadar

Checks the careers pages of the companies in your Google Sheet twice a day. Claude reads
each new posting against your profile, and new matches are emailed to you.

```
Google Sheet ─► config/sources.yaml ─► fetch jobs ─► location/title rules ─► Claude: title triage
                (which hiring tool)                                            ─► Claude: full JD score
                                                                               ─► email digest (score ≥ 70)
```

## Setup (one time)

1. **Create a private GitHub repo** and push this folder to it. Keep it private: `config/profile.md`
   describes you.
2. **Get an Anthropic API key** at https://console.anthropic.com → API keys.
3. **Get an email app password.** For Gmail: turn on 2-Step Verification, then create one at
   https://myaccount.google.com/apppasswords. Your normal Gmail password won't work.
4. **Add repo secrets** (GitHub → repo → Settings → Secrets and variables → Actions → New secret):

   | Secret | Value |
   |---|---|
   | `ANTHROPIC_API_KEY` | your Anthropic key |
   | `SMTP_USER` | the Gmail address that sends the digest |
   | `SMTP_PASSWORD` | the 16-character app password |
   | `EMAIL_TO` | optional: overrides `email_to` in `config/settings.yaml` (currently arashutosh01@gmail.com) |
   | `SMTP_HOST` / `SMTP_PORT` | optional; default `smtp.gmail.com` / `465` |

5. **Edit `config/profile.md`** so it describes you. Pasting your resume at the bottom helps most.
6. **Test it.** Go to Actions → *RoleRadar* → *Run workflow*, and tick *no_email* for a first look.
   The digest appears as a downloadable artifact on the run page.

After that it runs on its own at 09:00 and 18:00 IST.

## Day to day

- **Add or remove companies:** edit the sheet. Every Monday the *RoleRadar – refresh job boards* workflow detects
  the hiring tool for new rows. You can also start it by hand.
- **Tune matching:** `config/profile.md` (what you want) and `config/settings.yaml` (score threshold,
  location rules, title exclusions, cost cap).
- **Fix or add a source by hand:** edit the company's entry in `config/sources.yaml` and add
  `manual: true`, so detection never overwrites it.

## Coverage

Of the 259 companies, 75 are tracked automatically: Greenhouse, Lever, Ashby, Workday and
SmartRecruiters boards, plus custom fetchers for Amazon, Google and Atlassian. The rest
(`platform: unsupported` in `config/sources.yaml`) build their job lists with JavaScript or use
hiring tools without a public API. Many big names are in this group (Microsoft, Apple, Uber,
Adobe, Flipkart, Swiggy…).

## Cost

Claude Opus 5.5 is used for both steps. The first runs work through the existing backlog
(about 1,500 India/remote postings), capped at 120 full reads per run, which is roughly $5–7 per run.
After the backlog clears, each run only sees postings that are new since the last run, so expect
well under $1 a day. Lower `max_scored_per_run` or raise `min_score` in `config/settings.yaml` to
spend less.

## Running locally

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m jobtracker.run --dry-run            # fetch + filters only, free
.venv/bin/python -m jobtracker.run --no-email --only Stripe   # real matching, digest in output/
.venv/bin/python -m jobtracker.detect --unsupported     # re-detect hiring tools
```
