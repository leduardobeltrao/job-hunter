"""Rastreador de candidaturas e retornos de e-mail integrado ao jobs.db."""
from __future__ import annotations

import csv
import json
import re
import sqlite3
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DB_PATH = Path(r"D:\Projetos IA\job-hunter\data\jobs.db")
REPORT_MD_PATH = Path(r"D:\Projetos IA\job-hunter\reports\candidaturas_tracker.md")
CSV_EXPORT_PATH = Path(r"D:\Projetos IA\job-hunter\reports\candidaturas_tracker.csv")

TRACKER_SCHEMA = """
CREATE TABLE IF NOT EXISTS applications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    app_key TEXT UNIQUE NOT NULL,
    job_id INTEGER,
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    platform TEXT DEFAULT '',
    stage TEXT NOT NULL DEFAULT 'candidatado',
    applied_at TEXT,
    last_update_at TEXT NOT NULL,
    last_email_subject TEXT DEFAULT '',
    last_email_snippet TEXT DEFAULT '',
    notes TEXT DEFAULT '',
    FOREIGN KEY (job_id) REFERENCES jobs(id)
);

CREATE TABLE IF NOT EXISTS email_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id TEXT UNIQUE NOT NULL,
    application_id INTEGER,
    received_at TEXT NOT NULL,
    sender_name TEXT DEFAULT '',
    sender_address TEXT DEFAULT '',
    subject TEXT DEFAULT '',
    preview TEXT DEFAULT '',
    event_type TEXT DEFAULT 'outro',
    company_detected TEXT DEFAULT '',
    title_detected TEXT DEFAULT '',
    processed_at TEXT NOT NULL,
    FOREIGN KEY (application_id) REFERENCES applications(id)
);

CREATE INDEX IF NOT EXISTS idx_apps_stage ON applications(stage);
CREATE INDEX IF NOT EXISTS idx_apps_updated ON applications(last_update_at DESC);
CREATE INDEX IF NOT EXISTS idx_email_received ON email_events(received_at DESC);
"""

STAGE_PRIORITY = {
    "indicado": 1,
    "candidatado": 2,
    "em_analise": 3,
    "teste": 4,
    "entrevista": 5,
    "proposta": 6,
    "rejeitada": 7,
    "encerrada": 7,
}

# Remetentes/assuntos que sao apenas alertas ou spam de vagas, nao candidaturas reais
IGNORE_SENDER_PATTERNS = (
    "jobalerts-noreply@linkedin.com",
    "messages-noreply@linkedin.com",
    "noreply@sender.across.jobs",
    "no-reply@inbound.gupy.com.br",
)

IGNORE_SUBJECT_PATTERNS = (
    "código de confirmação",
    "codigo de confirmacao",
    "ver tendências de contratação",
    "ver tendencias de contratacao",
    "oportunidade de vaga",
    "alertas de vaga",
    "novas vagas para você",
    "novas vagas para voce",
    "tem novidade no jeito de se candidatar",
)


def _norm(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", (text or "").lower().strip())
    ascii_str = "".join(c for c in nfkd if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", ascii_str).strip()


def _make_app_key(company: str, title: str) -> str:
    c = _norm(company)[:45]
    t = _norm(title)[:55]
    return f"{c}::{t}"


def init_tracker_db(db_path: Path = DB_PATH) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(db_path)) as conn:
        conn.executescript(TRACKER_SCHEMA)


def sync_applied_from_jobs(db_path: Path = DB_PATH) -> int:
    """Garante que todas as vagas marcadas como 'applied' na tabela jobs existam em applications."""
    init_tracker_db(db_path)
    added = 0
    now = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT id, company, title, source, applied_at, feedback_stage, notes FROM jobs WHERE status = 'applied'"
        ).fetchall()
        for r in rows:
            company = re.sub(r"^Vagas\s+", "", r["company"] or "", flags=re.I).strip()
            # Encurta nome longo da VINCI Energies
            if "vinci energies" in company.lower():
                company = "VINCI Energies"
            title = (r["title"] or "").strip()
            app_key = _make_app_key(company, title)
            existing = conn.execute(
                "SELECT id FROM applications WHERE job_id = ? OR app_key = ?",
                (r["id"], app_key),
            ).fetchone()
            if existing is None:
                stage = "candidatado"
                if r["feedback_stage"] in STAGE_PRIORITY:
                    stage = r["feedback_stage"]
                conn.execute(
                    """
                    INSERT INTO applications (app_key, job_id, company, title, platform, stage, applied_at, last_update_at, notes)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        app_key,
                        r["id"],
                        company,
                        title,
                        r["source"] or "",
                        stage,
                        r["applied_at"] or now,
                        r["applied_at"] or now,
                        (r["notes"] or "")[:300],
                    ),
                )
                added += 1
    return added


def classify_email(sender_name: str, sender_addr: str, subject: str, preview: str) -> dict[str, Any] | None:
    """Classifica um e-mail do Outlook. Retorna None se for alerta/newsletter/irrelevante."""
    addr_l = (sender_addr or "").lower().strip()
    subj_l = (subject or "").lower().strip()
    prev_l = (preview or "").lower().strip()
    combined = f"{subj_l} {prev_l}"

    if any(p in addr_l for p in IGNORE_SENDER_PATTERNS):
        return None
    if any(p in subj_l for p in IGNORE_SUBJECT_PATTERNS):
        return None

    # Plataforma
    platform = "Email"
    if "gupy.com.br" in addr_l:
        platform = "Gupy"
    elif "linkedin.com" in addr_l:
        platform = "LinkedIn"
    elif "csod.com" in addr_l:
        platform = "Cornerstone/CSOD"
    elif "mindsight.com.br" in addr_l:
        platform = "Mindsight"
    elif "broadbean.net" in addr_l or "robert half" in combined:
        platform = "Robert Half"
    elif "greenhouse" in addr_l:
        platform = "Greenhouse"
    elif "vagas.com" in addr_l:
        platform = "Vagas.com"

    # Deteccao de estagio / tipo de evento
    event_type = "outro"
    stage = "em_analise"

    if any(k in combined for k in ("entrevista", "interview", "bate-papo", "agendar conversa", "agendamento", "convite para entrevista")):
        event_type = "entrevista"
        stage = "entrevista"
    elif any(k in combined for k in ("proposta", "offer", "carta proposta")):
        event_type = "proposta"
        stage = "proposta"
    elif any(k in combined for k in ("teste", "testes comportamentais", "desafio técnico", "desafio tecnico", "avaliação", "avaliacao", "ficha obrigatória", "ficha obrigatoria", "etapa")):
        event_type = "teste"
        stage = "teste"
    elif any(k in combined for k in ("vaga encerrada", "vaga cancelada", "foi finalizado", "processo encerrado")):
        event_type = "encerrada"
        stage = "encerrada"
    elif any(k in combined for k in ("seguiremos em novas oportunidades", "não seguiremos", "nao seguiremos", "obrigada pela participação", "obrigado pela participação", "não foi selecionado", "nao foi selecionado", "unfortunately", "decidimos seguir com outros")):
        event_type = "rejeicao"
        stage = "rejeitada"
    elif any(k in combined for k in ("você foi indicado", "voce foi indicado")):
        event_type = "indicacao"
        stage = "indicado"
    elif any(k in combined for k in ("candidatura recebida", "candidatura foi enviada", "sua candidatura a", "inscrição confirmada", "inscricao confirmada", "obrigado pela sua inscrição", "obrigado por enviar seu cv", "application received")):
        event_type = "confirmacao"
        stage = "candidatado"
    else:
        return None  # nao parece ser atualizacao de candidatura

    # Extracao de empresa e vaga
    company = sender_name.strip() if sender_name and sender_name.lower() not in ("gupy", "linkedin", "mindsight") else ""
    title = ""

    if "gupy.com.br" in addr_l:
        # Ex: "Valgroup    Coordenador(a) de Processos e Melhoria Contínua    Olá,"
        # ou "Integra CSC  - TRAINEE - DB FUTURE FINANCE    Nova mensagem"
        if not company:
            m = re.match(r"^\s*([^\n\r]+?)\s{2,}([^\n\r]+?)\s{2,}", preview or "")
            if m:
                company = m.group(1).strip()
                title = m.group(2).strip()
        if not title:
            m2 = re.search(r"referente à vaga\s+([^:\n\r]+)", preview or "", flags=re.I)
            if m2:
                title = m2.group(1).strip()
        if not title and "|" in subject:
            title = subject.split("|", 1)[1].strip()
    elif "moove@csod.com" in addr_l:
        company = "Moove"
        m = re.search(r"(?:para a vaga|Moover\s*-\s*)\s*([^\(\n\r]+?)(?:\s*\(\d+\)|\s+foi finalizado|$)", subject, flags=re.I)
        if m:
            title = m.group(1).strip()
    elif "linkedin.com" in addr_l:
        m = re.search(r"candidatura foi enviada à\s+(.+)$", subject, flags=re.I)
        if m:
            company = m.group(1).strip()
            title = "Candidatura via LinkedIn"
        else:
            m2 = re.search(r"Sua candidatura a\s+(.+?)\s+na\s+(.+)$", subject, flags=re.I)
            if m2:
                title = m2.group(1).strip()
                company = m2.group(2).strip()
    elif "mindsight.com.br" in addr_l:
        company = sender_name.split("-")[0].strip() if "-" in sender_name else sender_name.strip()
        m = re.search(r"para a vaga\s+([^\.\n\r]+)", preview or "", flags=re.I)
        if m:
            title = m.group(1).strip()
    elif "broadbean.net" in addr_l:
        company = "Robert Half Brazil"
        title = "Banco de Talentos / Vaga Robert Half"

    if not company:
        company = sender_name or addr_l.split("@")[0]
    if not title:
        title = subject[:80]

    return {
        "platform": platform,
        "event_type": event_type,
        "stage": stage,
        "company": company,
        "title": title,
    }


def _find_matching_application(conn: sqlite3.Connection, company: str, title: str) -> sqlite3.Row | None:
    app_key = _make_app_key(company, title)
    row = conn.execute("SELECT * FROM applications WHERE app_key = ?", (app_key,)).fetchone()
    if row:
        return row
    # Match flexivel por empresa + intersecao de palavras da vaga
    norm_c = _norm(company)
    norm_t_words = {w for w in _norm(title).split() if len(w) >= 4}
    candidates = conn.execute("SELECT * FROM applications").fetchall()
    for c in candidates:
        ec = _norm(c["company"])
        if norm_c and ec and (norm_c in ec or ec in norm_c):
            et_words = {w for w in _norm(c["title"]).split() if len(w) >= 4}
            if not norm_t_words or not et_words or len(norm_t_words & et_words) >= 2:
                return c
    return None


def ingest_emails(emails: list[dict[str, Any]], db_path: Path = DB_PATH) -> dict[str, Any]:
    """Processa lista de e-mails do Outlook (JSON do Zapier) e atualiza applications + jobs."""
    init_tracker_db(db_path)
    sync_applied_from_jobs(db_path)

    # Processa em ordem cronologica (mais antigo -> mais recente) para o estagio final ficar correto
    def _dt(m: dict[str, Any]) -> str:
        return m.get("receivedDateTime") or m.get("sentDateTime") or ""

    sorted_emails = sorted(emails, key=_dt)
    now = datetime.now(timezone.utc).isoformat()
    new_events: list[dict[str, Any]] = []
    skipped = 0

    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        for m in sorted_emails:
            msg_id = m.get("id") or ""
            if not msg_id:
                continue
            already = conn.execute("SELECT 1 FROM email_events WHERE message_id = ?", (msg_id,)).fetchone()
            if already:
                skipped += 1
                continue

            frm = m.get("from") or {}
            ea = frm.get("emailAddress", {}) if isinstance(frm, dict) else {}
            sender_name = ea.get("name", "")
            sender_addr = ea.get("address", "")
            subject = m.get("subject", "")
            preview = (m.get("bodyPreview") or "").replace("\r", " ").replace("\n", " ").strip()
            received_at = _dt(m) or now

            info = classify_email(sender_name, sender_addr, subject, preview)
            if info is None:
                continue

            app_row = _find_matching_application(conn, info["company"], info["title"])
            if app_row is None:
                app_key = _make_app_key(info["company"], info["title"])
                cur = conn.execute(
                    """
                    INSERT INTO applications (
                        app_key, company, title, platform, stage, applied_at,
                        last_update_at, last_email_subject, last_email_snippet
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        app_key,
                        info["company"],
                        info["title"],
                        info["platform"],
                        info["stage"],
                        received_at,
                        received_at,
                        subject[:200],
                        preview[:300],
                    ),
                )
                app_id = cur.lastrowid
                job_id = None
            else:
                app_id = app_row["id"]
                job_id = app_row["job_id"]
                cur_stage = app_row["stage"]
                new_stage = info["stage"]
                # Avanca o estagio se tiver prioridade maior ou igual e for mais recente
                if STAGE_PRIORITY.get(new_stage, 0) >= STAGE_PRIORITY.get(cur_stage, 0):
                    final_stage = new_stage
                else:
                    final_stage = cur_stage

                if received_at >= (app_row["last_update_at"] or ""):
                    conn.execute(
                        """
                        UPDATE applications
                        SET stage = ?, last_update_at = ?, last_email_subject = ?, last_email_snippet = ?
                        WHERE id = ?
                        """,
                        (final_stage, received_at, subject[:200], preview[:300], app_id),
                    )
                else:
                    conn.execute("UPDATE applications SET stage = ? WHERE id = ?", (final_stage, app_id))

                # Sincroniza tambem com a tabela jobs se houver link
                if job_id:
                    conn.execute(
                        """
                        UPDATE jobs
                        SET feedback_stage = ?, feedback_notes = ?, feedback_updated_at = ?
                        WHERE id = ?
                        """,
                        (final_stage, f"[{received_at[:10]}] {subject[:160]}", now, job_id),
                    )

            conn.execute(
                """
                INSERT INTO email_events (
                    message_id, application_id, received_at, sender_name, sender_address,
                    subject, preview, event_type, company_detected, title_detected, processed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    msg_id,
                    app_id,
                    received_at,
                    sender_name,
                    sender_addr,
                    subject[:250],
                    preview[:500],
                    info["event_type"],
                    info["company"],
                    info["title"],
                    now,
                ),
            )
            new_events.append(
                {
                    "received_at": received_at[:16],
                    "company": info["company"],
                    "title": info["title"],
                    "stage": info["stage"],
                    "event_type": info["event_type"],
                    "subject": subject,
                }
            )

    export_markdown_report(db_path)
    return {"new_events": new_events, "skipped_existing": skipped}


def export_markdown_report(db_path: Path = DB_PATH, out_path: Path = REPORT_MD_PATH) -> Path:
    init_tracker_db(db_path)
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        apps = conn.execute(
            "SELECT * FROM applications ORDER BY last_update_at DESC"
        ).fetchall()
        counts = dict(
            conn.execute("SELECT stage, COUNT(*) FROM applications GROUP BY stage").fetchall()
        )

    lines = [
        "# Painel de Candidaturas e Retornos",
        "",
        f"Atualizado em: `{datetime.now().strftime('%Y-%m-%d %H:%M')}`  |  Total rastreado: **{len(apps)}**",
        "",
        "## Resumo por Estágio",
        "",
    ]
    for st in ("entrevista", "proposta", "teste", "em_analise", "candidatado", "indicado", "rejeitada", "encerrada"):
        if counts.get(st):
            lines.append(f"- **{st}**: {counts[st]}")

    lines += [
        "",
        "## Candidaturas",
        "",
        "| Última Atualização | Empresa | Vaga | Estágio | Plataforma | Último E-mail |",
        "|---|---|---|---|---|---|",
    ]
    for a in apps:
        dt = (a["last_update_at"] or "")[:10]
        comp = (a["company"] or "").replace("|", "/")
        title = (a["title"] or "")[:65].replace("|", "/")
        stage = a["stage"] or ""
        plat = a["platform"] or ""
        subj = (a["last_email_subject"] or "—")[:65].replace("|", "/")
        lines.append(f"| {dt} | {comp} | {title} | `{stage}` | {plat} | {subj} |")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path


def list_applications(db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    init_tracker_db(db_path)
    sync_applied_from_jobs(db_path)
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM applications ORDER BY last_update_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]


def update_application_stage(
    app_id: int, stage: str, notes: str | None = None, db_path: Path = DB_PATH
) -> dict[str, Any] | None:
    init_tracker_db(db_path)
    now = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()
        if not row:
            return None
        new_notes = notes if notes is not None else (row["notes"] or "")
        conn.execute(
            "UPDATE applications SET stage = ?, notes = ?, last_update_at = ? WHERE id = ?",
            (stage, new_notes, now, app_id),
        )
        if row["job_id"]:
            conn.execute(
                "UPDATE jobs SET feedback_stage = ?, feedback_notes = ?, feedback_updated_at = ? WHERE id = ?",
                (stage, new_notes, now, row["job_id"]),
            )
        updated = conn.execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()
    export_markdown_report(db_path)
    return dict(updated) if updated else None


def get_funnel_stats(db_path: Path = DB_PATH) -> dict[str, Any]:
    apps = list_applications(db_path)
    total = len(apps)
    by_stage: dict[str, int] = {}
    by_platform: dict[str, dict[str, int]] = {}
    positive_stages = {"teste", "entrevista", "proposta"}
    responded_stages = {"em_analise", "teste", "entrevista", "proposta", "rejeitada", "encerrada"}

    for a in apps:
        st = a.get("stage") or "candidatado"
        by_stage[st] = by_stage.get(st, 0) + 1
        plat = (a.get("platform") or "Outros").strip() or "Outros"
        if plat.lower() == "gupy":
            plat = "Gupy"
        p = by_platform.setdefault(plat, {"total": 0, "responded": 0, "advanced": 0})
        p["total"] += 1
        if st in responded_stages:
            p["responded"] += 1
        if st in positive_stages:
            p["advanced"] += 1

    platform_rates = []
    for plat, d in sorted(by_platform.items(), key=lambda x: (-x[1]["total"], x[0])):
        resp_pct = round(100 * d["responded"] / d["total"]) if d["total"] else 0
        adv_pct = round(100 * d["advanced"] / d["total"]) if d["total"] else 0
        platform_rates.append(
            {
                "platform": plat,
                "total": d["total"],
                "responded": d["responded"],
                "advanced": d["advanced"],
                "response_rate_pct": resp_pct,
                "advance_rate_pct": adv_pct,
            }
        )

    total_resp = sum(1 for a in apps if (a.get("stage") or "") in responded_stages)
    total_adv = sum(1 for a in apps if (a.get("stage") or "") in positive_stages)
    return {
        "total": total,
        "by_stage": by_stage,
        "response_rate_pct": round(100 * total_resp / total) if total else 0,
        "advance_rate_pct": round(100 * total_adv / total) if total else 0,
        "platforms": platform_rates,
        "winning_keywords": load_winning_keywords(db_path),
    }


def load_winning_keywords(db_path: Path = DB_PATH) -> list[str]:
    """Feedback loop: extrai skills/palavras-chave presentes em vagas que avançaram (teste/entrevista/proposta)."""
    if not db_path.exists():
        return []
    init_tracker_db(db_path)
    keywords: dict[str, int] = {}
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT a.title, a.notes, j.matched_skills
            FROM applications a
            LEFT JOIN jobs j ON a.job_id = j.id
            WHERE a.stage IN ('teste', 'entrevista', 'proposta')
            """
        ).fetchall()
        for r in rows:
            if r["matched_skills"]:
                try:
                    for sk in json.loads(r["matched_skills"]):
                        k = str(sk).strip().lower()
                        if len(k) >= 3:
                            keywords[k] = keywords.get(k, 0) + 2
                except Exception:
                    pass
            text = f"{r['title'] or ''} {r['notes'] or ''}"
            for tok in re.findall(r"[a-zA-ZÀ-ÿ]{4,}", text.lower()):
                if tok not in {"para", "vaga", "analista", "remoto", "brasil", "programa", "trainee"}:
                    keywords[tok] = keywords.get(tok, 0) + 1
    ranked = sorted(keywords.items(), key=lambda x: (-x[1], x[0]))
    return [k for k, _ in ranked[:15]]


def _stage_outcome(stage: str) -> str:
    st = (stage or "").lower().strip()
    if st in {"teste", "entrevista", "proposta"}:
        return "positiva"
    if st in {"rejeitada", "encerrada"}:
        return "negativa"
    return "em_aberto"


def export_applications_csv(
    db_path: Path = DB_PATH,
    out_path: Path = CSV_EXPORT_PATH,
) -> Path:
    """Exporta todas as candidaturas (positivas, negativas e em aberto) para CSV enriquecido com dados de jobs."""
    init_tracker_db(db_path)
    sync_applied_from_jobs(db_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT
                a.id, a.company, a.title, a.platform, a.stage,
                a.applied_at, a.last_update_at, a.last_email_subject, a.notes,
                j.total_score AS job_score, j.work_mode, j.location,
                j.matched_skills, j.tailored_resume_path
            FROM applications a
            LEFT JOIN jobs j ON a.job_id = j.id
            ORDER BY a.last_update_at DESC
            """
        ).fetchall()

    fieldnames = [
        "id", "company", "title", "platform", "stage", "outcome",
        "applied_at", "last_update_at", "job_score", "work_mode", "location",
        "matched_skills", "tailored_resume_path", "last_email_subject", "notes",
    ]
    with out_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in rows:
            skills_str = ""
            if r["matched_skills"]:
                try:
                    skills_str = ", ".join(json.loads(r["matched_skills"]))
                except Exception:
                    skills_str = str(r["matched_skills"])
            writer.writerow(
                {
                    "id": r["id"],
                    "company": r["company"],
                    "title": r["title"],
                    "platform": r["platform"] or "",
                    "stage": r["stage"],
                    "outcome": _stage_outcome(r["stage"]),
                    "applied_at": r["applied_at"] or "",
                    "last_update_at": r["last_update_at"] or "",
                    "job_score": r["job_score"] if r["job_score"] is not None else "",
                    "work_mode": r["work_mode"] or "",
                    "location": r["location"] or "",
                    "matched_skills": skills_str,
                    "tailored_resume_path": r["tailored_resume_path"] or "",
                    "last_email_subject": r["last_email_subject"] or "",
                    "notes": r["notes"] or "",
                }
            )
    return out_path


def get_outcome_analytics(db_path: Path = DB_PATH) -> dict[str, Any]:
    """Cruza candidaturas positivas vs. negativas com score do matcher e trilha para calibrar estratégia."""
    init_tracker_db(db_path)
    sync_applied_from_jobs(db_path)
    from .resume_tailor import detect_track

    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT a.stage, a.company, a.title, a.platform,
                   j.total_score, j.description
            FROM applications a
            LEFT JOIN jobs j ON a.job_id = j.id
            """
        ).fetchall()

    counts = {"positiva": 0, "negativa": 0, "em_aberto": 0}
    pos_scores: list[float] = []
    neg_scores: list[float] = []
    by_track: dict[str, dict[str, int]] = {}

    for r in rows:
        out = _stage_outcome(r["stage"])
        counts[out] += 1
        score = r["total_score"]
        if score is not None:
            if out == "positiva":
                pos_scores.append(float(score))
            elif out == "negativa":
                neg_scores.append(float(score))

        track = detect_track(r["title"] or "", r["description"] or "")
        tr = by_track.setdefault(track, {"total": 0, "positiva": 0, "negativa": 0, "em_aberto": 0})
        tr["total"] += 1
        tr[out] += 1

    track_summary = []
    for tr_name, d in sorted(by_track.items(), key=lambda x: -x[1]["total"]):
        decided = d["positiva"] + d["negativa"]
        track_summary.append(
            {
                "track": tr_name,
                **d,
                "conversion_over_total_pct": round(100.0 * d["positiva"] / d["total"], 1) if d["total"] else 0.0,
                "conversion_over_decided_pct": round(100.0 * d["positiva"] / decided, 1) if decided else 0.0,
            }
        )

    return {
        "counts": counts,
        "avg_matcher_score_positive": round(sum(pos_scores) / len(pos_scores), 1) if pos_scores else None,
        "avg_matcher_score_negative": round(sum(neg_scores) / len(neg_scores), 1) if neg_scores else None,
        "by_track": track_summary,
        "winning_keywords": load_winning_keywords(db_path),
    }


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] == "--sync-only":
        init_tracker_db()
        added = sync_applied_from_jobs()
        out = export_markdown_report()
        csv_out = export_applications_csv()
        stats = get_funnel_stats()
        analytics = get_outcome_analytics()
        print(
            json.dumps(
                {
                    "synced_from_jobs": added,
                    "report": str(out),
                    "csv_report": str(csv_out),
                    "total_applications": stats["total"],
                    "outcome_analytics": analytics,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    raw_path = Path(sys.argv[1])
    min_date = sys.argv[2] if len(sys.argv) >= 3 else ""
    raw = raw_path.read_text(encoding="utf-8")
    idx = raw.rfind("}")
    data = json.loads(raw[: idx + 1])
    emails = data.get("results", [])
    if min_date:
        emails = [
            e for e in emails
            if (e.get("receivedDateTime") or e.get("sentDateTime") or "") >= min_date
        ]

    res = ingest_emails(emails)
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
