from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import MatchResult


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedupe_key TEXT UNIQUE NOT NULL,
    external_id TEXT NOT NULL,
    source TEXT NOT NULL,
    title TEXT NOT NULL,
    company TEXT NOT NULL,
    location TEXT,
    work_mode TEXT,
    country TEXT,
    salary TEXT,
    url TEXT NOT NULL,
    description TEXT,
    published_at TEXT,
    total_score REAL NOT NULL,
    content_score REAL NOT NULL,
    title_score REAL NOT NULL,
    skills_score REAL NOT NULL,
    seniority_score REAL NOT NULL,
    location_score REAL NOT NULL,
    location_bucket TEXT,
    matched_skills TEXT,
    reasons TEXT,
    llm_summary TEXT,
    llm_resume_tips TEXT,
    -- Campos preparados para os próximos agentes (Currículo + Candidatura)
    status TEXT NOT NULL DEFAULT 'new',
    tailored_resume_path TEXT,
    applied_at TEXT,
    notes TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    total_fetched INTEGER DEFAULT 0,
    total_matched INTEGER DEFAULT 0,
    new_jobs_count INTEGER DEFAULT 0,
    report_path TEXT,
    sources_summary TEXT
);

CREATE INDEX IF NOT EXISTS idx_jobs_score ON jobs(total_score DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_first_seen ON jobs(first_seen_at DESC);
"""


def make_dedupe_key(source: str, external_id: str, company: str, title: str) -> str:
    if external_id:
        return f"{source.lower()}::{external_id.strip().lower()}"
    return f"{source.lower()}::{company.strip().lower()}::{title.strip().lower()}"


class JobDatabase:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def upsert_match(self, match: MatchResult) -> bool:
        """Insere ou atualiza vaga. Retorna True se for uma vaga NOVA (nunca vista antes)."""
        now = datetime.now(timezone.utc).isoformat()
        job = match.job
        dedupe_key = make_dedupe_key(job.source, job.external_id, job.company, job.title)

        with self._connect() as conn:
            existing = conn.execute(
                "SELECT id FROM jobs WHERE dedupe_key = ?", (dedupe_key,)
            ).fetchone()

            if existing is None:
                conn.execute(
                    """
                    INSERT INTO jobs (
                        dedupe_key, external_id, source, title, company, location,
                        work_mode, country, salary, url, description, published_at,
                        total_score, content_score, title_score, skills_score,
                        seniority_score, location_score, location_bucket,
                        matched_skills, reasons, llm_summary, llm_resume_tips,
                        status, first_seen_at, last_seen_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', ?, ?)
                    """,
                    (
                        dedupe_key,
                        job.external_id,
                        job.source,
                        job.title,
                        job.company,
                        job.location,
                        job.work_mode,
                        job.country,
                        job.salary,
                        job.url,
                        job.description[:15000],
                        job.published_at,
                        match.total_score,
                        match.content_score,
                        match.title_score,
                        match.skills_score,
                        match.seniority_score,
                        match.location_score,
                        match.location_bucket,
                        json.dumps(match.matched_skills, ensure_ascii=False),
                        json.dumps(match.reasons, ensure_ascii=False),
                        match.llm_summary,
                        match.llm_resume_tips,
                        now,
                        now,
                    ),
                )
                return True
            else:
                conn.execute(
                    """
                    UPDATE jobs SET
                        location = ?,
                        work_mode = ?,
                        salary = COALESCE(NULLIF(?, ''), salary),
                        total_score = ?,
                        content_score = ?,
                        title_score = ?,
                        skills_score = ?,
                        seniority_score = ?,
                        location_score = ?,
                        location_bucket = ?,
                        matched_skills = ?,
                        reasons = ?,
                        llm_summary = COALESCE(?, llm_summary),
                        llm_resume_tips = COALESCE(?, llm_resume_tips),
                        last_seen_at = ?
                    WHERE dedupe_key = ?
                    """,
                    (
                        job.location,
                        job.work_mode,
                        job.salary,
                        match.total_score,
                        match.content_score,
                        match.title_score,
                        match.skills_score,
                        match.seniority_score,
                        match.location_score,
                        match.location_bucket,
                        json.dumps(match.matched_skills, ensure_ascii=False),
                        json.dumps(match.reasons, ensure_ascii=False),
                        match.llm_summary,
                        match.llm_resume_tips,
                        now,
                        dedupe_key,
                    ),
                )
                return False

    def log_run(
        self,
        started_at: str,
        total_fetched: int,
        total_matched: int,
        new_jobs_count: int,
        report_path: str,
        sources_summary: dict[str, Any],
    ) -> None:
        finished_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO runs (
                    started_at, finished_at, total_fetched, total_matched,
                    new_jobs_count, report_path, sources_summary
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    started_at,
                    finished_at,
                    total_fetched,
                    total_matched,
                    new_jobs_count,
                    report_path,
                    json.dumps(sources_summary, ensure_ascii=False),
                ),
            )

    def get_recent_jobs(self, limit: int = 80, min_score: float = 45.0) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM jobs
                WHERE total_score >= ?
                ORDER BY
                    CASE status
                        WHEN 'shortlisted' THEN 1
                        WHEN 'tailored' THEN 2
                        WHEN 'new' THEN 3
                        WHEN 'applied' THEN 4
                        WHEN 'rejected' THEN 5
                        ELSE 6
                    END,
                    total_score DESC,
                    first_seen_at DESC
                LIMIT ?
                """,
                (min_score, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_job_by_id(self, job_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return dict(row) if row else None

    def update_job_status(self, job_id: int, status: str, notes: str | None = None) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            if status == "applied":
                conn.execute(
                    "UPDATE jobs SET status = ?, applied_at = ?, notes = COALESCE(?, notes) WHERE id = ?",
                    (status, now, notes, job_id),
                )
            else:
                conn.execute(
                    "UPDATE jobs SET status = ?, notes = COALESCE(?, notes) WHERE id = ?",
                    (status, notes, job_id),
                )

    def set_tailored_resume(self, job_id: int, pdf_path: str, dm_text: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE jobs
                SET status = CASE WHEN status = 'applied' THEN 'applied' ELSE 'tailored' END,
                    tailored_resume_path = ?,
                    notes = ?
                WHERE id = ?
                """,
                (pdf_path, dm_text, job_id),
            )

    def insert_manual_job(
        self,
        title: str,
        company: str,
        location: str,
        url: str,
        description: str,
    ) -> int:
        now = datetime.now(timezone.utc).isoformat()
        dedupe_key = f"manual::{company.strip().lower()}::{title.strip().lower()}::{now}"
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO jobs (
                    dedupe_key, external_id, source, title, company, location,
                    work_mode, country, salary, url, description, published_at,
                    total_score, content_score, title_score, skills_score,
                    seniority_score, location_score, location_bucket,
                    matched_skills, reasons, status, first_seen_at, last_seen_at
                ) VALUES (?, ?, 'manual', ?, ?, ?, 'unknown', 'Brasil', '', ?, ?, ?, 80.0, 80.0, 35.0, 30.0, 10.0, 15.0, 'remote', '[]', '["Vaga adicionada manualmente"]', 'shortlisted', ?, ?)
                """,
                (
                    dedupe_key,
                    dedupe_key,
                    title.strip(),
                    company.strip() or "Empresa",
                    location.strip() or "Não informado",
                    url.strip() or "#",
                    description.strip()[:15000],
                    now,
                    now,
                    now,
                ),
            )
            return int(cur.lastrowid)
