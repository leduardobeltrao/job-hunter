"""Helper CLI para a skill interview-tutor: carrega contexto real (evidências) do job-hunter e salva histórico de sessões."""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "data" / "jobs.db"
MASTER_PATH = BASE_DIR / "config" / "resume_master.json"
PORTFOLIO_PATH = BASE_DIR / "config" / "portfolio_agentes.txt"
SESSIONS_DIR = BASE_DIR / "output" / "entrevistas" / "tutor_sessions"


def _slug(text: str, max_len: int = 36) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "_", text or "session").strip("_").lower()
    return s[:max_len] or "session"


def cmd_list(limit: int = 20) -> dict[str, Any]:
    if not DB_PATH.exists():
        return {"applications": [], "error": f"Banco não encontrado em {DB_PATH}"}
    with sqlite3.connect(str(DB_PATH)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT a.id, a.company, a.title, a.platform, a.stage, a.applied_at, a.last_update_at,
                   j.id AS job_id, j.total_score, j.tailored_resume_path
            FROM applications a
            LEFT JOIN jobs j ON a.job_id = j.id
            ORDER BY
                CASE a.stage
                    WHEN 'entrevista' THEN 1
                    WHEN 'teste' THEN 2
                    WHEN 'em_analise' THEN 3
                    WHEN 'candidatado' THEN 4
                    ELSE 5
                END,
                a.last_update_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return {"applications": [dict(r) for r in rows]}


def _load_past_sessions(company: str | None = None, limit: int = 5) -> list[dict[str, Any]]:
    if not SESSIONS_DIR.exists():
        return []
    files = sorted(SESSIONS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    out: list[dict[str, Any]] = []
    comp_low = (company or "").lower().strip()
    for f in files:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if comp_low and comp_low not in (data.get("company") or "").lower():
            continue
        out.append(data)
        if len(out) >= limit:
            break
    return out


def cmd_context(app_id: int | None = None, company: str | None = None) -> dict[str, Any]:
    app_row: dict[str, Any] | None = None
    if DB_PATH.exists():
        with sqlite3.connect(str(DB_PATH)) as conn:
            conn.row_factory = sqlite3.Row
            if app_id is not None:
                row = conn.execute(
                    """
                    SELECT a.*, j.description, j.url AS job_url, j.location AS job_location,
                           j.work_mode, j.matched_skills, j.total_score, j.tailored_resume_path,
                           j.llm_summary, j.llm_resume_tips
                    FROM applications a
                    LEFT JOIN jobs j ON a.job_id = j.id
                    WHERE a.id = ?
                    """,
                    (app_id,),
                ).fetchone()
                if row:
                    app_row = dict(row)
            elif company:
                row = conn.execute(
                    """
                    SELECT a.*, j.description, j.url AS job_url, j.location AS job_location,
                           j.work_mode, j.matched_skills, j.total_score, j.tailored_resume_path,
                           j.llm_summary, j.llm_resume_tips
                    FROM applications a
                    LEFT JOIN jobs j ON a.job_id = j.id
                    WHERE LOWER(a.company) LIKE ? OR LOWER(a.title) LIKE ?
                    ORDER BY a.last_update_at DESC
                    LIMIT 1
                    """,
                    (f"%{company.lower()}%", f"%{company.lower()}%"),
                ).fetchone()
                if row:
                    app_row = dict(row)

    # Carrega ATS report do CV enviado se existir
    ats_report: dict[str, Any] | None = None
    if app_row and app_row.get("tailored_resume_path"):
        cand_ats = Path(app_row["tailored_resume_path"]).parent / "ats_report.json"
        if cand_ats.exists():
            try:
                ats_report = json.loads(cand_ats.read_text(encoding="utf-8"))
            except Exception:
                pass

    master = json.loads(MASTER_PATH.read_text(encoding="utf-8")) if MASTER_PATH.exists() else {}
    portfolio = PORTFOLIO_PATH.read_text(encoding="utf-8", errors="ignore")[:3000] if PORTFOLIO_PATH.exists() else ""

    target_company = (app_row or {}).get("company") or company or ""
    past_for_company = _load_past_sessions(company=target_company, limit=3)
    recent_weaknesses: list[str] = []
    for sess in _load_past_sessions(company=None, limit=5):
        for w in sess.get("weaknesses") or []:
            if w not in recent_weaknesses:
                recent_weaknesses.append(w)

    return {
        "application": app_row,
        "ats_report": ats_report,
        "candidate_evidence": {
            "contact": master.get("contact"),
            "experiences": master.get("experiences"),
            "projects": master.get("projects"),
            "education": master.get("education"),
            "certifications_pt": master.get("certifications_pt"),
            "certifications_en": master.get("certifications_en"),
            "portfolio_excerpt": portfolio,
        },
        "past_sessions_for_company": past_for_company,
        "recent_weaknesses_to_reinforce": recent_weaknesses[:8],
    }


def cmd_save_session(payload_path: Path) -> dict[str, Any]:
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    data = json.loads(payload_path.read_text(encoding="utf-8"))
    now = datetime.now()
    data.setdefault("recorded_at", now.isoformat(timespec="seconds"))
    fname = f"{now.strftime('%Y-%m-%d_%H%M')}_{_slug(data.get('company') or 'geral')}.json"
    out_file = SESSIONS_DIR / fname
    out_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"saved": str(out_file)}


def main() -> None:
    parser = argparse.ArgumentParser(description="Helper da skill interview-tutor (job-hunter)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="Lista candidaturas priorizando entrevistas/testes")
    p_list.add_argument("--limit", type=int, default=20)

    p_ctx = sub.add_parser("context", help="Carrega contexto evidence-grounded da vaga + candidato")
    p_ctx.add_argument("--app-id", type=int, default=None)
    p_ctx.add_argument("--company", type=str, default=None)

    p_save = sub.add_parser("save-session", help="Salva resumo JSON da sessão de treino")
    p_save.add_argument("--file", type=Path, required=True)

    args = parser.parse_args()
    if args.cmd == "list":
        res = cmd_list(limit=args.limit)
    elif args.cmd == "context":
        res = cmd_context(app_id=args.app_id, company=args.company)
    else:
        res = cmd_save_session(args.file)

    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
