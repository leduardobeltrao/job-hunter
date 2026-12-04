from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from .collectors import (
    AdzunaCollector,
    AshbyCollector,
    GoogleJobsCollector,
    GreenhouseCollector,
    HimalayasCollector,
    LeverCollector,
    RemoteOKCollector,
    RemotiveCollector,
    SmartRecruitersCollector,
    VagasComCollector,
)
from .db import JobDatabase
from .matcher import JobMatcher
from .models import Job
from .notifier import generate_html_report, open_report_in_browser, send_windows_toast
from .resume_parser import extract_resume_text


BASE_DIR = Path(__file__).resolve().parent.parent


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def run_hunt(open_browser: bool = True, notify: bool = True) -> dict[str, Any]:
    load_dotenv(BASE_DIR / ".env")
    started_at = datetime.now(timezone.utc).isoformat()

    profile = load_json(BASE_DIR / "config" / "profile.json")
    sources_cfg = load_json(BASE_DIR / "config" / "sources.json")
    db = JobDatabase(BASE_DIR / "data" / "jobs.db")

    resume_path = profile.get("resume_pdf_path", "")
    resume_text = extract_resume_text(resume_path)
    if resume_text:
        print(f"[OK] Currículo carregado ({len(resume_text)} caracteres): {resume_path}")
    else:
        print(f"[AVISO] Currículo não encontrado em {resume_path}; usando apenas config/profile.json.")

    portfolio_path = profile.get("portfolio_path", "")
    if portfolio_path and Path(portfolio_path).exists():
        portfolio_text = Path(portfolio_path).read_text(encoding="utf-8", errors="ignore")
        resume_text = f"{resume_text}\n\n=== PORTFÓLIO DE PROJETOS ===\n{portfolio_text}".strip()
        print(f"[OK] Portfólio carregado ({len(portfolio_text)} caracteres): {portfolio_path}")

    collectors = [
        GoogleJobsCollector(),
        AdzunaCollector(),
        VagasComCollector(),
        SmartRecruitersCollector(),
        AshbyCollector(),
        RemoteOKCollector(),
        RemotiveCollector(),
        HimalayasCollector(),
        GreenhouseCollector(),
        LeverCollector(),
    ]

    all_jobs: list[Job] = []
    sources_summary: dict[str, int] = {}

    for collector in collectors:
        cfg = sources_cfg.get(collector.name, {})
        if not cfg.get("enabled", True):
            continue
        print(f"[...] Coletando de {collector.name}...")
        try:
            jobs = collector.fetch(cfg)
            sources_summary[collector.name] = len(jobs)
            all_jobs.extend(jobs)
            print(f"[OK]  {collector.name}: {len(jobs)} vagas brutas")
        except Exception as exc:
            sources_summary[collector.name] = 0
            print(f"[ERRO] {collector.name}: {exc}")

    # Deduplicação em memória antes do scoring (por ID e por empresa+título normalizados)
    unique_jobs: dict[str, Job] = {}
    seen_company_title: set[str] = set()
    for job in all_jobs:
        key = f"{job.source}::{job.external_id}".lower()
        ct_key = f"{job.company.strip().lower()}::{job.title.strip().lower()[:60]}"
        if key not in unique_jobs and ct_key not in seen_company_title:
            unique_jobs[key] = job
            seen_company_title.add(ct_key)

    matcher = JobMatcher(profile=profile, resume_text=resume_text)
    min_score = float(sources_cfg.get("min_score_to_report", 45))
    max_report = int(sources_cfg.get("max_jobs_in_report", 35))

    scored = []
    for job in unique_jobs.values():
        res = matcher.score_job(job)
        if not res.excluded and res.total_score >= min_score:
            scored.append(res)

    scored.sort(key=lambda m: (m.total_score, m.content_score), reverse=True)
    top_matches = scored[:max_report]

    # Enriquecimento opcional com LLM (se GEMINI_API_KEY ou OPENAI_API_KEY estiver no .env)
    matcher.enrich_with_llm(top_matches, top_n=10)

    report_items: list[dict[str, Any]] = []
    new_jobs_count = 0
    for match in top_matches:
        is_new = db.upsert_match(match)
        if is_new:
            new_jobs_count += 1
        report_items.append({"match": match, "is_new": is_new})

    # Ordena colocando novas com alto fit em destaque, mantendo score como critério principal
    report_items.sort(key=lambda it: (it["match"].total_score, 1 if it["is_new"] else 0), reverse=True)

    report_path = generate_html_report(
        items=report_items,
        reports_dir=BASE_DIR / "reports",
        candidate_name=profile.get("name", "Candidato"),
        sources_summary=sources_summary,
    )

    db.log_run(
        started_at=started_at,
        total_fetched=len(unique_jobs),
        total_matched=len(scored),
        new_jobs_count=new_jobs_count,
        report_path=str(report_path),
        sources_summary=sources_summary,
    )

    print(f"\n=== RESUMO ===")
    print(f"Vagas analisadas : {len(unique_jobs)}")
    print(f"Aprovadas (>={min_score:.0f}%) : {len(scored)}")
    print(f"Novas hoje       : {new_jobs_count}")
    print(f"Relatório HTML   : {report_path}")

    if notify:
        top_title = report_items[0]["match"].job.title if report_items else "Sem novas vagas"
        send_windows_toast(
            title=f"Radar de Vagas: {new_jobs_count} novas ({len(report_items)} no topo)",
            message=f"Top match: {top_title}. Relatório pronto no navegador.",
        )

    if open_browser:
        open_report_in_browser(report_path)

    return {
        "fetched": len(unique_jobs),
        "matched": len(scored),
        "new": new_jobs_count,
        "report_path": str(report_path),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Agente Caçador de Vagas")
    parser.add_argument("--no-open", action="store_true", help="Não abrir o relatório no navegador automaticamente")
    parser.add_argument("--no-notify", action="store_true", help="Não disparar notificação nativa do Windows")
    args = parser.parse_args()

    run_hunt(open_browser=not args.no_open, notify=not args.no_notify)


if __name__ == "__main__":
    main()
