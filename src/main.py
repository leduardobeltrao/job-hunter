from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from .collectors import (
    AdzunaCollector,
    ApifyLinkedInJobsCollector,
    AshbyCollector,
    BridgLabsCollector,
    FirecrawlAlexandriaCollector,
    GoogleJobsCollector,
    GreenhouseCollector,
    GupyCollector,
    HimalayasCollector,
    InHireCollector,
    LeverCollector,
    LinkedInCollector,
    LinkedInPostsCollector,
    RemoteOKCollector,
    RemotiveCollector,
    SmartRecruitersCollector,
    VagasComCollector,
    WorkdayCollector,
)
from .collectors.base import (
    extract_linkedin_job_id,
    is_spam_job_payload,
    normalize_company_name,
    normalize_job_title_key,
)
from .date_utils import is_job_fresh, normalize_published_at
from .db import JobDatabase, make_canonical_key
from .matcher import JobMatcher
from .models import Job, MatchResult
from .notifier import generate_html_report, open_report_in_browser, send_windows_toast
from .resume_parser import extract_resume_text


BASE_DIR = Path(__file__).resolve().parent.parent


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _dedupe_key_for_job(job: Job) -> str:
    return f"{normalize_company_name(job.company)}::{normalize_job_title_key(job.title)}"


def _load_resume_context(profile: dict[str, Any]) -> str:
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
    return resume_text


def _row_to_match_result(row: dict[str, Any]) -> MatchResult:
    def _parse_json_list(val: Any) -> list[str]:
        if isinstance(val, list):
            return [str(x) for x in val]
        if isinstance(val, str) and val.strip():
            try:
                parsed = json.loads(val)
                if isinstance(parsed, list):
                    return [str(x) for x in parsed]
            except Exception:
                pass
        return []

    job = Job(
        external_id=str(row.get("external_id") or ""),
        source=str(row.get("source") or ""),
        title=str(row.get("title") or ""),
        company=str(row.get("company") or ""),
        location=str(row.get("location") or ""),
        work_mode=str(row.get("work_mode") or "unknown"),
        url=str(row.get("url") or ""),
        description=str(row.get("description") or ""),
        salary=str(row.get("salary") or ""),
        published_at=str(row.get("published_at") or ""),
        country=str(row.get("country") or ""),
    )
    return MatchResult(
        job=job,
        total_score=float(row.get("total_score") or 0.0),
        content_score=float(row.get("content_score") or 0.0),
        title_score=float(row.get("title_score") or 0.0),
        skills_score=float(row.get("skills_score") or 0.0),
        seniority_score=float(row.get("seniority_score") or 0.0),
        location_score=float(row.get("location_score") or 0.0),
        location_bucket=str(row.get("location_bucket") or "remote"),
        matched_skills=_parse_json_list(row.get("matched_skills")),
        missing_hints=_parse_json_list(row.get("missing_hints")),
        reasons=_parse_json_list(row.get("reasons")),
        llm_summary=row.get("llm_summary"),
        llm_resume_tips=row.get("llm_resume_tips"),
    )


def run_rescore() -> dict[str, int]:
    """Re-pontua vagas status='new' existentes no banco com o matcher e regras atualizadas e regenera o relatório HTML."""
    load_dotenv(BASE_DIR / ".env")
    profile = load_json(BASE_DIR / "config" / "profile.json")
    sources_cfg = load_json(BASE_DIR / "config" / "sources.json")
    min_score = float(sources_cfg.get("min_score_to_report", 60))
    max_report = int(sources_cfg.get("max_jobs_in_report", 100))
    db = JobDatabase(BASE_DIR / "data" / "jobs.db")
    resume_text = _load_resume_context(profile)
    matcher = JobMatcher(profile=profile, resume_text=resume_text)
    stats = db.rescore_new_jobs(matcher=matcher, min_score=min_score)

    active_rows = [
        r for r in db.get_recent_jobs(limit=max_report * 2, min_score=min_score)
        if r.get("status") not in ("rejected", "applied")
    ][:max_report]
    today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    today_local = datetime.now().strftime("%Y-%m-%d")
    report_items: list[dict[str, Any]] = []
    sources_summary: dict[str, int] = {}
    for row in active_rows:
        src = str(row.get("source") or "other")
        sources_summary[src] = sources_summary.get(src, 0) + 1
        first_seen = str(row.get("first_seen_at") or "")
        is_new = first_seen.startswith(today_utc) or first_seen.startswith(today_local)
        report_items.append({"match": _row_to_match_result(row), "is_new": is_new})

    report_path = generate_html_report(
        items=report_items,
        reports_dir=BASE_DIR / "reports",
        candidate_name=profile.get("name", "Candidato"),
        sources_summary=sources_summary,
    )
    print(f"[OK] Rescore concluído: {stats}")
    print(f"[OK] Relatório HTML regenerado ({len(report_items)} vagas ativas): {report_path}")
    return stats


def run_hunt(
    open_browser: bool = True,
    notify: bool = True,
    fresh_hours: float | None = None,
) -> dict[str, Any]:
    load_dotenv(BASE_DIR / ".env")
    started_at = datetime.now(timezone.utc).isoformat()

    profile = load_json(BASE_DIR / "config" / "profile.json")
    sources_cfg = load_json(BASE_DIR / "config" / "sources.json")
    max_age_days = int(sources_cfg.get("max_age_days", 10))
    db = JobDatabase(BASE_DIR / "data" / "jobs.db")
    resume_text = _load_resume_context(profile)

    linkedin_collector = LinkedInCollector()
    collectors = [
        ApifyLinkedInJobsCollector(),
        LinkedInPostsCollector(),
        linkedin_collector,
        InHireCollector(),
        WorkdayCollector(),
        GupyCollector(),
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
        BridgLabsCollector(),
        FirecrawlAlexandriaCollector(),
    ]

    all_jobs: list[Job] = []
    sources_summary: dict[str, int] = {}
    cached_li_descs = db.get_existing_descriptions("linkedin")

    for collector in collectors:
        cfg = dict(sources_cfg.get(collector.name, {}))
        if not cfg.get("enabled", True):
            continue
        cfg.setdefault("max_age_days", max_age_days)
        if fresh_hours and fresh_hours > 0 and collector.name in ("linkedin", "apify_linkedin"):
            cfg["max_age_hours"] = fresh_hours
        if collector.name == "linkedin":
            cfg["_cached_descriptions"] = cached_li_descs
            cfg["_defer_enrich"] = True
            cfg["_exclude_keywords"] = profile.get("exclude_title_keywords", [])
        print(f"[...] Coletando de {collector.name}...")
        try:
            jobs = collector.fetch(cfg)
            sources_summary[collector.name] = len(jobs)
            all_jobs.extend(jobs)
            print(f"[OK]  {collector.name}: {len(jobs)} vagas brutas")
        except Exception as exc:
            sources_summary[collector.name] = 0
            print(f"[ERRO] {collector.name}: {exc}")

    # Filtro global de frescor e bloqueio de agregadores/spam/paywall
    fresh_jobs: list[Job] = []
    stale_dropped = 0
    aggregator_dropped = 0
    for job in all_jobs:
        if is_spam_job_payload(url=job.url, description=job.description, via=job.source):
            aggregator_dropped += 1
            continue
        if not is_job_fresh(job.published_at, max_age_days=max_age_days, allow_unknown=True):
            stale_dropped += 1
            continue
        job.published_at = normalize_published_at(job.published_at)
        fresh_jobs.append(job)

    if stale_dropped or aggregator_dropped:
        print(
            f"[OK]  Filtros globais: {stale_dropped} vagas antigas (>{max_age_days}d) "
            f"e {aggregator_dropped} links de agregadores/spam descartados."
        )

    # Deduplicação em memória antes do enriquecimento/scoring:
    # mantém a versão com descrição mais rica (ex: Greenhouse Wellhub / Ashby OpenAI vencem cards vazios do LinkedIn)
    unique_by_ct: dict[str, Job] = {}
    seen_li_ids: dict[str, str] = {}
    for job in fresh_jobs:
        ct_key = _dedupe_key_for_job(job)
        li_id = extract_linkedin_job_id(job.url)
        if li_id and li_id in seen_li_ids:
            ct_key = seen_li_ids[li_id]
        elif li_id:
            seen_li_ids[li_id] = ct_key

        prev = unique_by_ct.get(ct_key)
        if prev is None:
            unique_by_ct[ct_key] = job
        else:
            if len(job.description or "") > len(prev.description or ""):
                if prev.source == "linkedin" and prev.url and "linkedin.com" not in (job.url or ""):
                    job.raw_tags = list(dict.fromkeys(job.raw_tags + ["LinkedIn"]))
                unique_by_ct[ct_key] = job
    unique_jobs = unique_by_ct

    matcher = JobMatcher(profile=profile, resume_text=resume_text)
    min_score = float(sources_cfg.get("min_score_to_report", 60))
    max_report = int(sources_cfg.get("max_jobs_in_report", 40))

    # Pré-scoring + enriquecimento direcionado do LinkedIn (apenas vagas únicas, não-excluídas, não-finalizadas e sem descrição)
    li_cfg = sources_cfg.get("linkedin", {})
    if li_cfg.get("enabled", True) and li_cfg.get("fetch_descriptions", True):
        finalized_keys = db.get_finalized_canonical_keys()
        li_to_enrich: list[Job] = []
        for job in unique_jobs.values():
            if job.source != "linkedin" or len((job.description or "").strip()) >= 200:
                continue
            if make_canonical_key(job.company, job.title) in finalized_keys:
                continue
            pre = matcher.score_job(job)
            if not pre.excluded and pre.title_score >= 15.0:
                li_to_enrich.append(job)

        if li_to_enrich:
            print(f"[...] Enriquecendo até {int(li_cfg.get('max_detail_fetches', 30))} vagas filtradas do LinkedIn ({len(li_to_enrich)} candidatas)...")
            enrich_stats = linkedin_collector.enrich_jobs(
                li_to_enrich,
                max_detail_fetches=int(li_cfg.get("max_detail_fetches", 30)),
                delay_seconds=float(li_cfg.get("request_delay_seconds", 2.0)),
                exclude_keywords=profile.get("exclude_title_keywords", []),
                cached_descriptions=cached_li_descs,
            )
            print(f"[OK]  LinkedIn descrições: {enrich_stats['enriched']}/{enrich_stats['attempted']} enriquecidas.")

    finalized_keys = db.get_finalized_canonical_keys()
    scored = []
    excluded_keys: set[str] = set()
    for job in unique_jobs.values():
        if make_canonical_key(job.company, job.title) in finalized_keys:
            continue
        res = matcher.score_job(job)
        if res.excluded:
            if len((job.description or "").strip()) >= 200:
                excluded_keys.add(make_canonical_key(job.company, job.title))
        elif res.total_score >= min_score:
            scored.append(res)

    scored.sort(key=lambda m: (m.total_score, m.content_score), reverse=True)
    top_matches = scored[:max_report]

    # Enriquecimento opcional com LLM (se GEMINI_API_KEY ou OPENAI_API_KEY estiver no .env)
    matcher.enrich_with_llm(top_matches, top_n=10)

    removed_excl = db.remove_excluded_new_jobs(excluded_keys)
    pruned = db.prune_stale_jobs(max_age_days=max_age_days)
    cleaned = db.cleanup_database(min_score=min_score)
    if removed_excl or pruned or cleaned["duplicates"] or cleaned["low_score"] or cleaned.get("aggregators"):
        print(
            f"[OK]  Limpeza do banco: {removed_excl} excluídas por descrição completa, {pruned} antigas, "
            f"{cleaned['duplicates']} duplicadas, {cleaned.get('aggregators', 0)} agregadores "
            f"e {cleaned['low_score']} abaixo de {min_score:.0f}% removidas."
        )

    closed_keys: set[str] = set()
    for row in db.get_recent_jobs(limit=500, min_score=0.0):
        if row.get("status") in ("applied", "rejected"):
            ckey = str(row.get("canonical_key") or "") or make_canonical_key(
                str(row.get("company") or ""), str(row.get("title") or "")
            )
            if ckey:
                closed_keys.add(ckey)

    report_items: list[dict[str, Any]] = []
    new_jobs_count = 0
    seen_report_keys: set[str] = set()
    for match in top_matches:
        is_new = db.upsert_match(match)
        if is_new:
            new_jobs_count += 1
        ckey = make_canonical_key(match.job.company, match.job.title)
        if ckey in closed_keys or ckey in seen_report_keys:
            continue
        seen_report_keys.add(ckey)
        report_items.append({"match": match, "is_new": is_new})

    # Mantém no relatório vagas de dias anteriores com fit >= 75% que ainda não foram candidatadas nem descartadas
    carryover_min_score = float(sources_cfg.get("carryover_min_score", 75.0))
    carryover_count = 0
    for row in db.get_recent_jobs(limit=max_report * 2, min_score=carryover_min_score):
        if row.get("status") in ("applied", "rejected"):
            continue
        if float(row.get("total_score") or 0.0) < carryover_min_score:
            continue
        ckey = str(row.get("canonical_key") or "") or make_canonical_key(
            str(row.get("company") or ""), str(row.get("title") or "")
        )
        if ckey in seen_report_keys or ckey in closed_keys:
            continue
        seen_report_keys.add(ckey)
        report_items.append({"match": _row_to_match_result(row), "is_new": False})
        carryover_count += 1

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
    print(f"Mantidas (>={carryover_min_score:.0f}%): {carryover_count}")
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
    parser.add_argument("--rescore", action="store_true", help="Apenas re-pontuar vagas status='new' no banco")
    parser.add_argument(
        "--fresh-hours",
        type=float,
        default=None,
        help="Sobrescreve o filtro f_TPR do LinkedIn para vagas postadas nas últimas N horas (ex.: 6 ou 12)",
    )
    args = parser.parse_args()

    if args.rescore:
        run_rescore()
    else:
        run_hunt(open_browser=not args.no_open, notify=not args.no_notify, fresh_hours=args.fresh_hours)


if __name__ == "__main__":
    main()
