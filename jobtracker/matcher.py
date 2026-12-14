"""Claude-based matching: a cheap title triage, then a full read of each shortlisted job."""

from __future__ import annotations

import logging
from typing import Literal

import anthropic
from pydantic import BaseModel, Field

from .ats import Job, ensure_description

log = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_DESC_CHARS = 15000
TRIAGE_BATCH = 120


class TriageResult(BaseModel):
    keep_ids: list[int] = Field(description="Indexes of jobs worth reading in full")


class Score(BaseModel):
    score: int = Field(description="0-100 fit score")
    verdict: Literal["strong", "possible", "no"]
    why: str = Field(description="One or two sentences on why this fits (or doesn't), specific to the JD")
    concerns: str = Field(description="Main gaps or red flags, or empty string")
    experience_required: str = Field(description="Years/seniority the JD asks for, or 'not stated'")
    work_model: str = Field(description="Remote / hybrid / onsite as stated in the JD, or 'not stated'")


class Matcher:
    def __init__(self, profile: str, settings: dict):
        self.client = anthropic.Anthropic()
        self.model = settings["model"]
        self.triage_effort = settings.get("triage_effort", "low")
        self.scoring_effort = settings.get("scoring_effort", "medium")
        # Stable system prompt: identical bytes on every call so it can be cached.
        self.system = [
            {
                "type": "text",
                "text": (
                    "You screen job postings for one specific candidate and judge how well each fits them. "
                    "Be honest and calibrated: most postings are not a fit. Judge from what the posting "
                    "actually says, not from the company's reputation.\n\n"
                    f"<candidate_profile>\n{profile}\n</candidate_profile>"
                ),
                "cache_control": {"type": "ephemeral"},
            }
        ]

    def _parse(self, prompt: str, schema: type[BaseModel], effort: str, max_tokens: int):
        resp = self.client.beta.messages.parse(
            model=self.model,
            max_tokens=max_tokens,
            system=self.system,
            messages=[{"role": "user", "content": prompt}],
            output_format=schema,
            output_config={"effort": effort},
            betas=[FALLBACK_BETA],
            fallbacks="default",
        )
        if resp.stop_reason == "refusal":
            raise RuntimeError(f"model declined: {getattr(resp.stop_details, 'category', None)}")
        if resp.stop_reason == "max_tokens":
            raise RuntimeError("response hit max_tokens")
        return resp.parsed_output

    def triage(self, jobs: list[Job]) -> list[Job]:
        """Title-level pass: keep anything that could plausibly fit. Errs on the side of keeping."""
        kept: list[Job] = []
        for start in range(0, len(jobs), TRIAGE_BATCH):
            batch = jobs[start : start + TRIAGE_BATCH]
            lines = "\n".join(f"{i}. {j.company} | {j.title} | {j.location or 'location not listed'}" for i, j in enumerate(batch))
            prompt = (
                "Below are job postings (index. company | title | location). Using only the title and location, "
                "return the indexes of postings that could plausibly fit the candidate and deserve a full read. "
                "When unsure, keep it. Drop roles that are clearly a different function, clearly far too senior "
                "(staff, principal, manager of managers), or clearly outside the candidate's location rules.\n\n"
                f"{lines}"
            )
            try:
                res = self._parse(prompt, TriageResult, self.triage_effort, 4000)
                ids = {i for i in res.keep_ids if 0 <= i < len(batch)}
            except Exception as e:
                log.warning("triage batch failed (%s); keeping the whole batch", e)
                ids = set(range(len(batch)))
            kept.extend(j for i, j in enumerate(batch) if i in ids)
        return kept

    def score(self, job: Job) -> Score:
        desc = ensure_description(job)[:MAX_DESC_CHARS]
        prompt = (
            "Score how well this posting fits the candidate (0-100). Rough guide: 85+ apply today; 70-84 worth applying; "
            "50-69 a stretch; below 50 not a fit. Weigh role type and stack, required experience against the "
            "candidate's experience (use the profile's rules for how this kind of company counts it), "
            "location and work model, and the candidate's exclusions.\n\n"
            f"<job>\nCompany: {job.company}\nTitle: {job.title}\nLocation: {job.location or 'not listed'}\n"
            f"URL: {job.url}\n\n{desc}\n</job>"
        )
        return self._parse(prompt, Score, self.scoring_effort, 8000)
