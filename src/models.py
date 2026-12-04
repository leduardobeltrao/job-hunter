from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Job:
    external_id: str
    source: str
    title: str
    company: str
    location: str
    work_mode: str  # remote | hybrid | onsite | unknown
    url: str
    description: str = ""
    salary: str = ""
    published_at: str = ""
    country: str = ""
    raw_tags: list[str] = field(default_factory=list)


@dataclass
class MatchResult:
    job: Job
    total_score: float
    content_score: float
    title_score: float
    skills_score: float
    seniority_score: float
    location_score: float
    location_bucket: str  # remote | rj | out_of_state_highlight | out_of_state_filtered
    matched_skills: list[str] = field(default_factory=list)
    missing_hints: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    llm_summary: Optional[str] = None
    llm_resume_tips: Optional[str] = None
    excluded: bool = False
    exclude_reason: str = ""
