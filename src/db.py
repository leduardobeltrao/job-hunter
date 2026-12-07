from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from .collectors.base import (
    extract_linkedin_job_id,
    is_spam_job_payload,
    normalize_company_name,
    normalize_job_title_key,
)
from .collectors.linkedin_posts import (
    _extract_emails,
    clean_post_title,
    extract_post_apply_urls,
    is_repost_aggregator_post,
    strip_post_header_and_footers,
)
from .date_utils import is_job_fresh
from .models import Job, MatchResult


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


def _norm_text(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", (text or "").lower().strip())
    ascii_str = "".join(c for c in nfkd if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", ascii_str).strip()


def make_canonical_key(company: str, title: str) -> str:
    return f"{normalize_company_name(company)}::{normalize_job_title_key(title)}"


def make_dedupe_key(source: str, external_id: str, company: str, title: str) -> str:
    if external_id:
        return f"{source.lower()}::{external_id.strip().lower()}"
    return f"{source.lower()}::{company.strip().lower()}::{title.strip().lower()}"


def _clean_post_body_for_dedupe(desc: str) -> str:
    txt = strip_post_header_and_footers(desc or "")
    txt = re.sub(r"https?://[^\s<>()\"']+", " ", txt, flags=re.IGNORECASE)
    txt = re.sub(r"#\w+", " ", txt)
    return _norm_text(txt)


def _clean_title_for_dedupe(title: str) -> str:
    t = re.sub(r"^\[Post LinkedIn\]\s*", "", title or "", flags=re.IGNORECASE)
    t = re.sub(r"\[[^\]]+\]", " ", t)
    t = re.sub(r"\b(vaga|vagas|remota|remoto|home office|urg[êe]ncia tech|encerra hoje|clt|pj)\b", " ", t, flags=re.IGNORECASE)
    return _norm_text(t)


def _ngrams(tokens: list[str], n: int = 4) -> set[tuple[str, ...]]:
    if len(tokens) < n:
        return set()
    return {tuple(tokens[i : i + n]) for i in range(len(tokens) - n + 1)}


def _strip_company_suffixes_norm(company: str) -> str:
    c = _norm_text(company)
    return re.sub(r"\b(ltda|sa|s a|inc|llc|corp|brasil|brazil|jobs|vagas|grupo|post linkedin)\b", " ", c).strip()


def _is_cross_post_duplicate(a: dict[str, Any] | sqlite3.Row, b: dict[str, Any] | sqlite3.Row) -> bool:
    """Detecta duplicatas envolvendo posts do LinkedIn (entre páginas de repost ou contra vagas ATS/aplicadas)."""
    src_a, src_b = (a["source"] or ""), (b["source"] or "")
    if src_a != "linkedin_posts" and src_b != "linkedin_posts":
        return False

    desc_a, desc_b = (a["description"] or ""), (b["description"] or "")
    title_a, title_b = (a["title"] or ""), (b["title"] or "")
    ta_clean, tb_clean = _clean_title_for_dedupe(title_a), _clean_title_for_dedupe(title_b)
    title_sim = SequenceMatcher(None, ta_clean, tb_clean).ratio() if (ta_clean and tb_clean) else 0.0

    # Caso 1: Post vs Post (mesmo link de candidatura ou texto repostado)
    if src_a == "linkedin_posts" and src_b == "linkedin_posts":
        urls_a = {u.lower() for u in extract_post_apply_urls(desc_a)}
        urls_b = {u.lower() for u in extract_post_apply_urls(desc_b)}
        if urls_a & urls_b:
            return True
        body_a = _clean_post_body_for_dedupe(desc_a)
        body_b = _clean_post_body_for_dedupe(desc_b)
        if len(body_a) >= 100 and len(body_b) >= 100:
            if SequenceMatcher(None, body_a, body_b).ratio() >= 0.72:
                return True
        shingles = _ngrams(body_a.split(), 4) & _ngrams(body_b.split(), 4)
        if len(shingles) >= 20 and title_sim >= 0.75:
            return True
        return False

    # Caso 2: Post vs Vaga regular (Gupy/LinkedIn/ATS/Applied)
    post_row = a if src_a == "linkedin_posts" else b
    reg_row = b if src_a == "linkedin_posts" else a

    post_urls = {u.lower() for u in extract_post_apply_urls(post_row["description"] or "")}
    reg_url = (reg_row["url"] or "").strip().lower()
    if reg_url and any(u in reg_url or reg_url in u for u in post_urls if "lnkd.in" not in u):
        return True

    post_full_norm = _norm_text(f"{post_row['title']} {post_row['description']}")
    reg_comp_clean = _strip_company_suffixes_norm(reg_row["company"] or "")
    reg_title_norm = _clean_title_for_dedupe(reg_row["title"] or "")
    comp_in_post = (
        len(reg_comp_clean) >= 4
        and re.search(rf"\b{re.escape(reg_comp_clean)}\b", post_full_norm) is not None
    )
    title_in_post = len(reg_title_norm) >= 10 and reg_title_norm in post_full_norm

    body_post = _clean_post_body_for_dedupe(post_row["description"] or "")
    body_reg = _norm_text(reg_row["description"] or "")
    shingles = _ngrams(body_post.split(), 4) & _ngrams(body_reg.split(), 4)

    if comp_in_post and (title_in_post or title_sim >= 0.75 or len(shingles) >= 20):
        return True
    if title_sim >= 0.85 and len(shingles) >= 20:
        return True
    return False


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
            # Migração segura para acompanhamento de candidaturas e feedback
            existing_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(jobs)").fetchall()
            }
            migrations = [
                ("feedback_stage", "TEXT DEFAULT ''"),
                ("feedback_notes", "TEXT DEFAULT ''"),
                ("feedback_updated_at", "TEXT"),
                ("missing_hints", "TEXT DEFAULT '[]'"),
                ("canonical_key", "TEXT DEFAULT ''"),
            ]
            for col_name, col_def in migrations:
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE jobs ADD COLUMN {col_name} {col_def}")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_canonical ON jobs(canonical_key)")

    def upsert_match(self, match: MatchResult) -> bool:
        """Insere ou atualiza vaga (deduplicando por dedupe_key e canonical_key). Retorna True se for NOVA."""
        now = datetime.now(timezone.utc).isoformat()
        job = match.job
        dedupe_key = make_dedupe_key(job.source, job.external_id, job.company, job.title)
        canonical_key = make_canonical_key(job.company, job.title)

        li_id = extract_linkedin_job_id(job.url)
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT id, dedupe_key, status, tailored_resume_path, source, length(COALESCE(description, '')) AS desc_len "
                "FROM jobs WHERE dedupe_key = ? OR (canonical_key != '' AND canonical_key = ?) LIMIT 1",
                (dedupe_key, canonical_key),
            ).fetchone()
            if existing is None and li_id:
                existing = conn.execute(
                    "SELECT id, dedupe_key, status, tailored_resume_path, source, length(COALESCE(description, '')) AS desc_len "
                    "FROM jobs WHERE url LIKE ? LIMIT 1",
                    (f"%{li_id}%",),
                ).fetchone()
            if existing is None:
                cand_row = {
                    "source": job.source,
                    "title": job.title,
                    "company": job.company,
                    "url": job.url,
                    "description": job.description or "",
                }
                if job.source == "linkedin_posts":
                    probe_rows = conn.execute(
                        "SELECT id, dedupe_key, status, tailored_resume_path, source, title, company, url, description, "
                        "length(COALESCE(description, '')) AS desc_len FROM jobs"
                    ).fetchall()
                else:
                    probe_rows = conn.execute(
                        "SELECT id, dedupe_key, status, tailored_resume_path, source, title, company, url, description, "
                        "length(COALESCE(description, '')) AS desc_len FROM jobs WHERE source = 'linkedin_posts'"
                    ).fetchall()
                for pr in probe_rows:
                    if _is_cross_post_duplicate(cand_row, pr):
                        existing = pr
                        break

            if existing is None:
                conn.execute(
                    """
                    INSERT INTO jobs (
                        dedupe_key, canonical_key, external_id, source, title, company, location,
                        work_mode, country, salary, url, description, published_at,
                        total_score, content_score, title_score, skills_score,
                        seniority_score, location_score, location_bucket,
                        matched_skills, missing_hints, reasons, llm_summary, llm_resume_tips,
                        status, first_seen_at, last_seen_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', ?, ?)
                    """,
                    (
                        dedupe_key,
                        canonical_key,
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
                        json.dumps(match.missing_hints, ensure_ascii=False),
                        json.dumps(match.reasons, ensure_ascii=False),
                        match.llm_summary,
                        match.llm_resume_tips,
                        now,
                        now,
                    ),
                )
                return True
            else:
                is_protected = (
                    existing["status"] in ("applied", "rejected", "tailored", "shortlisted")
                    or bool(existing["tailored_resume_path"])
                    or existing["source"] == "manual"
                )
                if is_protected:
                    conn.execute(
                        "UPDATE jobs SET canonical_key = ?, last_seen_at = ? WHERE id = ?",
                        (canonical_key, now, int(existing["id"])),
                    )
                    return False

                prefer_new_link = len(job.description or "") > int(existing["desc_len"] or 0) + 150
                prefer_ats_company = job.source in ("greenhouse", "ashby", "gupy", "lever")
                conn.execute(
                    """
                    UPDATE jobs SET
                        canonical_key = ?,
                        company = CASE WHEN ? THEN ? ELSE company END,
                        source = CASE WHEN ? THEN ? ELSE source END,
                        url = CASE WHEN ? THEN ? ELSE url END,
                        location = ?,
                        work_mode = ?,
                        salary = COALESCE(NULLIF(?, ''), salary),
                        description = CASE
                            WHEN length(?) > length(COALESCE(description, '')) THEN ?
                            ELSE description
                        END,
                        published_at = COALESCE(NULLIF(?, ''), published_at),
                        total_score = ?,
                        content_score = ?,
                        title_score = ?,
                        skills_score = ?,
                        seniority_score = ?,
                        location_score = ?,
                        location_bucket = ?,
                        matched_skills = ?,
                        missing_hints = ?,
                        reasons = ?,
                        llm_summary = COALESCE(?, llm_summary),
                        llm_resume_tips = COALESCE(?, llm_resume_tips),
                        last_seen_at = ?
                    WHERE id = ?
                    """,
                    (
                        canonical_key,
                        1 if (prefer_new_link or prefer_ats_company) else 0,
                        job.company,
                        1 if prefer_new_link else 0,
                        job.source,
                        1 if prefer_new_link else 0,
                        job.url,
                        job.location,
                        job.work_mode,
                        job.salary,
                        job.description[:15000],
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
                        json.dumps(match.missing_hints, ensure_ascii=False),
                        json.dumps(match.reasons, ensure_ascii=False),
                        match.llm_summary,
                        match.llm_resume_tips,
                        now,
                        int(existing["id"]),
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

    def get_existing_descriptions(self, source: str) -> dict[str, str]:
        """Retorna {external_id: description} já salvos no banco para evitar re-download desnecessário."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT external_id, description FROM jobs WHERE source = ? AND length(COALESCE(description, '')) >= 200",
                (source,),
            ).fetchall()
            return {str(r["external_id"]): str(r["description"]) for r in rows}

    def get_finalized_canonical_keys(self) -> set[str]:
        """Retorna canonical_keys de vagas já candidatadas, rejeitadas ou com currículo gerado."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT company, title FROM jobs
                WHERE status IN ('applied', 'rejected', 'tailored', 'shortlisted')
                   OR (tailored_resume_path IS NOT NULL AND tailored_resume_path != '')
                """
            ).fetchall()
            return {make_canonical_key(r["company"], r["title"]) for r in rows}

    def remove_excluded_new_jobs(self, excluded_keys: set[str]) -> int:
        """Remove vagas status='new' sem currículo quando outra fonte com descrição completa provou exclusão."""
        if not excluded_keys:
            return 0
        removed = 0
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, company, title FROM jobs
                WHERE status = 'new'
                  AND (tailored_resume_path IS NULL OR tailored_resume_path = '')
                  AND source != 'manual'
                """
            ).fetchall()
            to_del = [(int(r["id"]),) for r in rows if make_canonical_key(r["company"], r["title"]) in excluded_keys]
            if to_del:
                conn.executemany("DELETE FROM jobs WHERE id = ?", to_del)
                removed = len(to_del)
        return removed

    def rescore_new_jobs(self, matcher: Any, min_score: float = 60.0) -> dict[str, int]:
        """Re-pontua apenas vagas status='new' sem currículo gerado e não-manuais, aplicando exclusões e novo matcher."""
        updated = 0
        excluded_removed = 0
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM jobs
                WHERE status = 'new'
                  AND (tailored_resume_path IS NULL OR tailored_resume_path = '')
                  AND source != 'manual'
                """
            ).fetchall()
            to_delete: list[tuple[int]] = []
            for r in rows:
                if is_spam_job_payload(r["url"] or "", r["description"] or "", r["source"] or ""):
                    to_delete.append((int(r["id"]),))
                    continue
                src = r["source"] or ""
                title_val = clean_post_title(r["title"] or "") if src == "linkedin_posts" else (r["title"] or "")
                desc_val = r["description"] or ""
                raw_tags: list[str] = []
                if "Early Applicant" in (r["reasons"] or ""):
                    raw_tags.append("early_applicant")
                if src == "linkedin_posts":
                    emails = _extract_emails(desc_val)
                    if emails:
                        raw_tags.append(f"email:{emails[0]}")
                    if is_repost_aggregator_post(r["company"] or "", desc_val):
                        raw_tags.append("repost_aggregator")
                job = Job(
                    external_id=r["external_id"] or "",
                    source=src,
                    title=title_val,
                    company=r["company"] or "",
                    location=r["location"] or "",
                    work_mode=r["work_mode"] or "unknown",
                    url=r["url"] or "",
                    description=desc_val,
                    salary=r["salary"] or "",
                    published_at=r["published_at"] or "",
                    country=r["country"] or "",
                    raw_tags=raw_tags,
                )
                res = matcher.score_job(job)
                if res.excluded or res.total_score < min_score:
                    to_delete.append((int(r["id"]),))
                else:
                    ck = make_canonical_key(job.company, job.title)
                    conn.execute(
                        """
                        UPDATE jobs SET
                            title = ?,
                            canonical_key = ?,
                            total_score = ?,
                            content_score = ?,
                            title_score = ?,
                            skills_score = ?,
                            seniority_score = ?,
                            location_score = ?,
                            location_bucket = ?,
                            matched_skills = ?,
                            missing_hints = ?,
                            reasons = ?
                        WHERE id = ?
                        """,
                        (
                            job.title,
                            ck,
                            res.total_score,
                            res.content_score,
                            res.title_score,
                            res.skills_score,
                            res.seniority_score,
                            res.location_score,
                            res.location_bucket,
                            json.dumps(res.matched_skills, ensure_ascii=False),
                            json.dumps(res.missing_hints, ensure_ascii=False),
                            json.dumps(res.reasons, ensure_ascii=False),
                            int(r["id"]),
                        ),
                    )
                    updated += 1
            if to_delete:
                conn.executemany("DELETE FROM jobs WHERE id = ?", to_delete)
                excluded_removed = len(to_delete)

        cleaned = self.cleanup_database(min_score=min_score)
        return {
            "rescored": updated,
            "removed_low_or_excluded": excluded_removed + cleaned["low_score"],
            "removed_duplicates": cleaned["duplicates"],
            "removed_aggregators": cleaned["aggregators"],
        }

    def cleanup_database(self, min_score: float = 45.0) -> dict[str, int]:
        """Preenche canonical_key, remove duplicatas (mantendo a mais completa/ativa) e limpa vagas < min_score sem ação."""
        removed_dups = 0
        removed_low = 0
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, company, title, url, description, status, tailored_resume_path, source, total_score, length(COALESCE(description, '')) AS desc_len, canonical_key FROM jobs"
            ).fetchall()
            # 1. Backfill canonical_key
            for r in rows:
                ck = make_canonical_key(r["company"], r["title"])
                if r["canonical_key"] != ck:
                    conn.execute("UPDATE jobs SET canonical_key = ? WHERE id = ?", (ck, int(r["id"])))

            # 2. Remove duplicatas por canonical_key e por LinkedIn job_id mantendo a melhor linha
            groups: dict[str, list[sqlite3.Row]] = {}
            for r in rows:
                ck = make_canonical_key(r["company"], r["title"])
                groups.setdefault(ck, []).append(r)

            status_rank = {"applied": 6, "tailored": 5, "rejected": 4, "shortlisted": 3, "new": 2}

            def _keep_rank(row: sqlite3.Row) -> tuple[int, int, int, int, int, int, float]:
                is_reg = 1 if (row["source"] or "") != "linkedin_posts" else 0
                is_direct_post = 0 if (
                    (row["source"] or "") == "linkedin_posts"
                    and is_repost_aggregator_post(row["company"] or "", row["description"] or "")
                ) else 1
                is_not_group_post = 0 if "groupPost" in (row["url"] or "") else 1
                return (
                    status_rank.get(row["status"], 0),
                    1 if row["tailored_resume_path"] else 0,
                    is_reg,
                    is_direct_post,
                    is_not_group_post,
                    int(row["desc_len"] or 0),
                    float(row["total_score"] or 0.0),
                )

            dup_ids_set: set[int] = set()
            for ck, grp in groups.items():
                if len(grp) <= 1:
                    continue
                grp_sorted = sorted(grp, key=_keep_rank, reverse=True)
                for extra in grp_sorted[1:]:
                    if extra["status"] == "new" and not extra["tailored_resume_path"] and extra["source"] != "manual":
                        dup_ids_set.add(int(extra["id"]))

            # Deduplica também por LinkedIn ID (caso google_jobs + linkedin tenham o mesmo ID numérico)
            li_groups: dict[str, list[sqlite3.Row]] = {}
            for r in rows:
                if int(r["id"]) in dup_ids_set:
                    continue
                li_id = extract_linkedin_job_id(r["url"] or "")
                if li_id:
                    li_groups.setdefault(li_id, []).append(r)
            for li_id, grp in li_groups.items():
                if len(grp) <= 1:
                    continue
                grp_sorted = sorted(grp, key=_keep_rank, reverse=True)
                for extra in grp_sorted[1:]:
                    if extra["status"] == "new" and not extra["tailored_resume_path"] and extra["source"] != "manual":
                        dup_ids_set.add(int(extra["id"]))

            # Deduplica posts do LinkedIn entre múltiplas páginas de repost e contra vagas regulares/aplicadas
            active_pool = [r for r in rows if int(r["id"]) not in dup_ids_set]
            post_pool = [r for r in active_pool if (r["source"] or "") == "linkedin_posts"]
            for post in post_pool:
                pid = int(post["id"])
                if pid in dup_ids_set:
                    continue
                for other in active_pool:
                    oid = int(other["id"])
                    if oid == pid or oid in dup_ids_set:
                        continue
                    if _is_cross_post_duplicate(post, other):
                        winner, loser = (post, other) if _keep_rank(post) >= _keep_rank(other) else (other, post)
                        if (
                            loser["status"] == "new"
                            and not loser["tailored_resume_path"]
                            and loser["source"] != "manual"
                        ):
                            dup_ids_set.add(int(loser["id"]))
                        if winner is other and pid in dup_ids_set:
                            break

            if dup_ids_set:
                conn.executemany("DELETE FROM jobs WHERE id = ?", [(i,) for i in dup_ids_set])
                removed_dups = len(dup_ids_set)

            # 3. Remove vagas abaixo do min_score sem ação do usuário (ex: 0% excluídas antigas)
            cur = conn.execute(
                """
                DELETE FROM jobs
                WHERE status = 'new'
                  AND (tailored_resume_path IS NULL OR tailored_resume_path = '')
                  AND source != 'manual'
                  AND total_score < ?
                """,
                (min_score,),
            )
            removed_low = cur.rowcount or 0

            # 4. Remove vagas de sites agregadores/spam bloqueados sem ação
            agg_rows = conn.execute(
                """
                SELECT id, url, description, source FROM jobs
                WHERE status = 'new'
                  AND (tailored_resume_path IS NULL OR tailored_resume_path = '')
                  AND source != 'manual'
                """
            ).fetchall()
            bad_agg_ids = [
                (int(r["id"]),)
                for r in agg_rows
                if is_spam_job_payload(r["url"] or "", r["description"] or "", r["source"] or "")
            ]
            if bad_agg_ids:
                conn.executemany("DELETE FROM jobs WHERE id = ?", bad_agg_ids)
            removed_aggregators = len(bad_agg_ids)
        return {"duplicates": removed_dups, "low_score": removed_low, "aggregators": removed_aggregators}

    def prune_stale_jobs(self, max_age_days: int) -> int:
        """Remove vagas antigas (status 'new') sem currículo gerado, preservando candidaturas e vagas manuais."""
        if max_age_days <= 0:
            return 0
        removed = 0
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, published_at, first_seen_at
                FROM jobs
                WHERE status = 'new'
                  AND (tailored_resume_path IS NULL OR tailored_resume_path = '')
                  AND source != 'manual'
                """
            ).fetchall()
            to_delete: list[tuple[int]] = []
            for row in rows:
                pub = (row["published_at"] or "").strip()
                if pub and not is_job_fresh(pub, max_age_days=max_age_days, allow_unknown=True):
                    to_delete.append((int(row["id"]),))
                elif not pub and not is_job_fresh(row["first_seen_at"], max_age_days=max_age_days, allow_unknown=True):
                    to_delete.append((int(row["id"]),))
            if to_delete:
                conn.executemany("DELETE FROM jobs WHERE id = ?", to_delete)
                removed = len(to_delete)
        return removed

    def get_recent_jobs(self, limit: int = 200, min_score: float = 45.0) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM jobs
                WHERE total_score >= ?
                   OR status IN ('applied', 'tailored', 'shortlisted')
                   OR source = 'manual'
                ORDER BY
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
                    """
                    UPDATE jobs
                    SET status = ?,
                        applied_at = COALESCE(NULLIF(applied_at, ''), ?),
                        feedback_stage = CASE
                            WHEN feedback_stage IS NULL OR feedback_stage = '' THEN 'aguardando'
                            ELSE feedback_stage
                        END,
                        feedback_updated_at = COALESCE(feedback_updated_at, ?),
                        notes = COALESCE(?, notes)
                    WHERE id = ?
                    """,
                    (status, now, now, notes, job_id),
                )
            else:
                conn.execute(
                    "UPDATE jobs SET status = ?, notes = COALESCE(?, notes) WHERE id = ?",
                    (status, notes, job_id),
                )

    def update_application_feedback(
        self,
        job_id: int,
        feedback_stage: str,
        feedback_notes: str | None = None,
        mark_applied: bool = True,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            if mark_applied:
                conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'applied',
                        applied_at = COALESCE(NULLIF(applied_at, ''), ?),
                        feedback_stage = ?,
                        feedback_notes = COALESCE(?, feedback_notes),
                        feedback_updated_at = ?
                    WHERE id = ?
                    """,
                    (now, feedback_stage, feedback_notes, now, job_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE jobs
                    SET feedback_stage = ?,
                        feedback_notes = COALESCE(?, feedback_notes),
                        feedback_updated_at = ?
                    WHERE id = ?
                    """,
                    (feedback_stage, feedback_notes, now, job_id),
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
