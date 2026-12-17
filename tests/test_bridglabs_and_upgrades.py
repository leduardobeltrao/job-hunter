from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from src.ats_optimizer import (
    audit_bullets_activity_vs_effect,
    build_market_skills_radar,
    score_resume_for_job,
    validate_pdf_readability,
)
from src.auto_applier import build_campaign_queue, get_campaign_metrics
from src.collectors.bridglabs import (
    BridgLabsCollector,
    _extract_jsonld_objects,
    _format_salary,
    _parse_location_and_mode,
)
from src.market_intel import estimate_salary_benchmark
from src.matcher import JobMatcher
from src.models import Job


def test_bridglabs_helpers() -> None:
    assert BridgLabsCollector._is_job_detail_url("https://jobs.bridglabs.com/vagas/stefanini-arquiteto-ia-0krrk8d0j746e")
    assert not BridgLabsCollector._is_job_detail_url("https://jobs.bridglabs.com/vagas/ia-e-machine-learning")

    html = '<script type="application/ld+json">[{"@type":"JobPosting","title":"AI Engineer"}]</script>'
    objs = _extract_jsonld_objects(html)
    assert len(objs) == 1 and objs[0]["title"] == "AI Engineer"

    sal = _format_salary({"currency": "BRL", "value": {"minValue": 12000, "maxValue": 16000, "unitText": "MONTH"}})
    assert "BRL 12000-16000" in sal

    loc, mode, country = _parse_location_and_mode({"jobLocationType": "TELECOMMUTE", "jobLocation": []})
    assert mode == "remote"
    assert country == "Brasil"
    assert "Remoto" in loc


def test_matcher_us_hidden_residency_and_bridglabs_confirmed() -> None:
    profile = {
        "target_roles": {"tier_1_core": ["AI Engineer"], "tier_2_strong": [], "tier_3_adjacent": []},
        "skills": {"core": ["python", "llm", "rag", "fastapi"], "secondary": []},
        "exclude_title_keywords": [],
    }
    matcher = JobMatcher(profile=profile, resume_text="Python LLM RAG FastAPI")

    blocked_job = Job(
        external_id="1",
        source="ashby",
        title="AI Engineer",
        company="USCorp",
        location="Remote",
        work_mode="remote",
        url="https://jobs.ashbyhq.com/uscorp/1",
        description="Build LLM agents with Python and RAG. Candidates must reside in the United States and hold US work authorization.",
        country="Internacional",
    )
    res_blocked = matcher.score_job(blocked_job)
    assert res_blocked.excluded is True
    assert "EUA/Europa" in (res_blocked.exclude_reason or "")

    br_job = Job(
        external_id="2",
        source="bridglabs",
        title="AI Engineer",
        company="TRM Labs",
        location="Remoto para o Brasil · Brasil",
        work_mode="remote",
        url="https://jobs.bridglabs.com/vagas/trm-ai-engineer-12345abcde",
        description="Build AI agents using Python, LLM, RAG and FastAPI.",
        country="Brasil",
        raw_tags=["Brazil-Confirmed"],
    )
    res_br = matcher.score_job(br_job)
    assert res_br.excluded is False
    assert any("BridgLabs" in r for r in res_br.reasons)


def test_ats_optimizer_readability_matrix_and_dual_scores() -> None:
    sample_text = (
        "Luis Eduardo\ncontato@exemplo.com · Rio de Janeiro, RJ\n"
        "EXPERIÊNCIA\n2024 - Atual | AI Engineer\nConstruiu pipeline multiagente em Python, LLM, RAG e FastAPI reduzindo 60% do tempo.\n"
        + ("Projeto real com métricas verificáveis em produção. " * 12)
        + "\nFORMAÇÃO\n2021 | Engenharia Química"
    )
    read_check = validate_pdf_readability(None, pdf_text=sample_text)
    assert read_check["readable"] is True
    assert read_check["section_order_ok"] is True

    html = """
    <ul>
      <li>Desenvolveu agente multiagente em Python e FastAPI reduzindo tempo de triagem em 65%.</li>
      <li>Implementou pipeline RAG com embeddings e avaliação determinística.</li>
      <li>Responsável por acompanhamento de demandas da equipe.</li>
    </ul>
    """
    matrix = audit_bullets_activity_vs_effect(html)
    assert matrix["effect_count"] == 1
    assert matrix["delivery_count"] == 1
    assert matrix["activity_only_count"] == 1

    res = score_resume_for_job(
        html_text=html + "<div><span class=\"skill-label\">Tech:</span> Python, LLM, RAG, FastAPI</div>",
        pdf_path=None,
        job={"title": "AI Engineer", "description": "Python, LLM, RAG, FastAPI, Docker"},
        track="ai_agents",
        lang="pt",
    )
    assert "doc_quality_score" in res
    assert "job_fit_score" in res
    assert "bullet_matrix" in res
    assert res["job_fit_score"] > 70.0


def test_market_skills_radar_and_salary_benchmark() -> None:
    jobs = [
        {"title": "AI Engineer", "description": "Python LLM RAG FastAPI Docker Kubernetes " * 15},
        {"title": "AI Agents Engineer", "description": "Python LLM LangGraph Docker AWS " * 15},
    ]
    radar = build_market_skills_radar(jobs, master={"skills": ["Python", "LLM", "RAG", "FastAPI"]}, track="ai_agents")
    present_kws = {x["keyword"] for x in radar["present_in_profile"]}
    missing_kws = {x["keyword"] for x in radar["missing_from_profile"]}
    assert "python" in present_kws
    assert "docker" in missing_kws

    bench_br = estimate_salary_benchmark("Engenheiro de IA Sênior", country="Brasil", current_pj_brl=4500.0)
    assert bench_br["role_key"] == "ai_engineer"
    assert bench_br["seniority"] == "senior"
    assert bench_br["upside_vs_current_pct"] > 100

    bench_usd = estimate_salary_benchmark("AI Engineer", country="Internacional", current_pj_brl=4500.0)
    assert bench_usd["is_international"] is True
    assert "US$" in bench_usd["display"]


def test_campaign_queue_and_metrics(tmp_path: Path) -> None:
    db_path = tmp_path / "test_jobs.db"
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            """
            CREATE TABLE jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT, company TEXT, source TEXT, location TEXT,
                work_mode TEXT, url TEXT, description TEXT, salary TEXT,
                total_score REAL, status TEXT, feedback_stage TEXT, tailored_resume_path TEXT
            )
            """
        )
        conn.execute(
            """
            INSERT INTO jobs (title, company, source, location, work_mode, url, description, salary, total_score, status, feedback_stage, tailored_resume_path)
            VALUES
            ('AI Engineer - Agents', 'OpenCorp', 'greenhouse', 'Remoto', 'remote', 'https://boards.greenhouse.io/opencorp/jobs/1', 'Python LLM Agents RAG FastAPI', '', 84.0, 'new', '', ''),
            ('Engenheiro de IA', 'BrCorp', 'bridglabs', 'Remoto Brasil', 'remote', 'https://jobs.bridglabs.com/vagas/brcorp-ia-12345678', 'Python Agentes LLM', '', 78.0, 'applied', 'entrevista_tecnica', 'cv.pdf')
            """
        )

    queue = build_campaign_queue(track="ai_agents", min_score=65.0, limit=10, db_path=db_path)
    assert len(queue) == 1
    assert queue[0]["ats_type"] == "greenhouse"
    assert queue[0]["auto_supported"] is True

    metrics = get_campaign_metrics(track="ai_agents", db_path=db_path)
    assert metrics["total_jobs"] == 2
    assert metrics["eligible_queue"] == 1
    assert metrics["applied"] == 1
    assert metrics["interviews"] == 1
    assert metrics["interview_rate_pct"] == 100.0
