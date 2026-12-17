from __future__ import annotations

import html
import json
import os
import re
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "data" / "jobs.db"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
}

LUSGA_SCHEMA = """
CREATE TABLE IF NOT EXISTS lusga_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL,
    company TEXT NOT NULL,
    location TEXT DEFAULT 'Remoto',
    source TEXT NOT NULL,
    published_at TEXT DEFAULT '',
    description TEXT DEFAULT '',
    total_score REAL DEFAULT 0.0,
    matched_skills TEXT DEFAULT '[]',
    reasons TEXT DEFAULT '[]',
    status TEXT DEFAULT 'new',
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_lusga_status ON lusga_jobs(status);
CREATE INDEX IF NOT EXISTS idx_lusga_score ON lusga_jobs(total_score DESC);
"""

# Perfil extraído do CV do Lucas de Souza Costa (DS / ML Jr — 100% Remoto)
LUSGA_SKILLS = [
    ("python", 10),
    ("machine learning", 10),
    ("scikit-learn", 9),
    ("sklearn", 9),
    ("pandas", 8),
    ("numpy", 8),
    ("modelagem preditiva", 9),
    ("predictive modeling", 9),
    ("manutenção preditiva", 10),
    ("predictive maintenance", 10),
    ("ciência de dados", 8),
    ("data science", 8),
    ("sql", 8),
    ("power bi", 7),
    ("eda", 7),
    ("feature engineering", 8),
    ("matplotlib", 5),
    ("seaborn", 5),
    ("estatística", 7),
    ("statistics", 7),
    ("automação", 6),
    ("automation", 6),
    ("n8n", 7),
    ("selenium", 6),
    ("api", 5),
    ("git", 4),
    ("excel", 4),
    ("c++", 5),
    ("iot", 6),
    ("sensores", 6),
    ("dashboards", 5),
    ("kpi", 5),
    ("ml", 6),
    ("deep learning", 5),
]

SENIOR_BLOCKLIST = (
    "sênior",
    "senior",
    "sr.",
    " sr ",
    "especialista",
    "specialist",
    "staff",
    "principal",
    "lead",
    "tech lead",
    "head ",
    "gerente",
    "manager",
    "coordenador",
    "coordinator",
    "diretor",
    "director",
    "arquitet",
    "architect",
    "pleno/sênior",
    "pleno / sênior",
)

ROLE_CORE_KEYWORDS = (
    "cientista de dados",
    "data scientist",
    "machine learning",
    "ciência de dados",
    "ciencia de dados",
    "ml engineer",
    "pesquisa operacional",
    "inteligência artificial",
    "inteligencia artificial",
    "ai analyst",
    "analista de ia",
)

ROLE_SECONDARY_KEYWORDS = (
    "analista de dados",
    "data analyst",
    "analytics",
    "automação",
    "automation",
    "business intelligence",
    "bi ",
    "python",
)

JUNIOR_SIGNALS = (
    "júnior",
    "junior",
    "jr",
    " i ",
    " i-",
    " i|",
    "level 1",
    "entry",
    "associate",
    "trainee",
    "graduate",
    "recém-formado",
    "início de carreira",
)


def init_lusga_db(db_path: Path = DB_PATH) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(db_path)) as conn:
        conn.executescript(LUSGA_SCHEMA)


def _is_senior_or_excluded(title: str) -> bool:
    t = f" {(title or '').lower()} "
    if any(b in t for b in SENIOR_BLOCKLIST):
        return True
    if any(p in t for p in ("(pcd)", "exclusiva pcd", "pessoa com deficiência", "pessoas com deficiência")):
        return True
    if any(p in t for p in ("estágio", "estagio", "estagiário", "estagiario", "intern ", "internship")):
        return True
    return False


def _score_lusga_job(title: str, company: str, description: str, location: str) -> tuple[float, list[str], list[str]]:
    t_low = f" {(title or '').lower()} "
    d_low = (description or "").lower()
    hay = f"{t_low} {d_low}"

    score = 0.0
    reasons: list[str] = []

    # 1. Aderência do cargo (até 42 pts)
    if any(k in t_low for k in ROLE_CORE_KEYWORDS):
        score += 36.0
        reasons.append("Cargo core DS/ML")
    elif any(k in t_low for k in ROLE_SECONDARY_KEYWORDS):
        score += 24.0
        reasons.append("Cargo correlato Dados/Python")
    else:
        return 0.0, [], []

    # 2. Senioridade Júnior / Entry-level (até 20 pts)
    if any(j in t_low for j in JUNIOR_SIGNALS) or t_low.strip().endswith(" i"):
        score += 20.0
        reasons.append("Nível Júnior / Entry")
    elif "pleno" in t_low or "mid-level" in t_low or " ii" in t_low:
        score += 6.0
        reasons.append("Nível Pleno (stretch)")
    else:
        score += 12.0
        reasons.append("Sem restrição sênior")

    # 3. Skills do CV do Lucas (até 30 pts)
    matched: list[str] = []
    skill_pts = 0.0
    for kw, weight in LUSGA_SKILLS:
        pat = rf"(?<![a-zà-ÿ0-9]){re.escape(kw)}(?![a-zà-ÿ0-9])"
        if re.search(pat, hay):
            matched.append(kw)
            skill_pts += weight
    score += min(30.0, skill_pts * 0.9)
    if matched:
        reasons.append(f"{len(matched)} skills do CV")

    # 4. Bônus 100% remoto + setor industrial/energia/predictive
    score += 10.0
    reasons.append("100% Remoto")
    if any(w in hay for w in ("industrial", "manutenção", "manutencao", "sensores", "energia", "óleo", "oleo", "petróleo", "turbomáquina", "iot", "engenharia")):
        score += 4.0
        reasons.append("Bônus Indústria/Engenharia")

    return min(99.0, round(score, 1)), matched[:10], reasons


def _fetch_linkedin_guest_remote() -> list[dict[str, Any]]:
    queries = [
        ("Cientista de Dados Junior", "Brazil"),
        ("Data Scientist Junior", "Brazil"),
        ("Cientista de Dados I", "Brazil"),
        ("Machine Learning Junior", "Brazil"),
        ("Analista de Dados Junior Python", "Brazil"),
        ("Junior Data Scientist", "Latin America"),
    ]
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for kw, loc in queries:
        try:
            r = requests.get(
                "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search",
                params={
                    "keywords": kw,
                    "location": loc,
                    "f_WT": "2",  # 100% Remoto
                    "f_TPR": "r1209600",  # últimos 14 dias
                    "start": 0,
                },
                headers=HEADERS,
                timeout=12,
            )
            if r.status_code != 200:
                continue
            cards = re.findall(
                r'<a[^>]+class="base-card__full-link[^"]*"[^>]+href="([^"]+)"[^>]*>.*?'
                r'<h3[^>]*>(.*?)</h3>.*?<h4[^>]*>(.*?)</h4>.*?'
                r'(?:<time[^>]*datetime="([^"]+)"[^>]*>)?',
                r.text,
                re.S,
            )
            for raw_url, raw_title, raw_comp, dt in cards[:12]:
                url = raw_url.split("?")[0].strip()
                if not url or url in seen:
                    continue
                title = re.sub(r"<[^>]+>", "", raw_title).strip()
                company = re.sub(r"<[^>]+>", "", raw_comp).strip()
                if not title or _is_senior_or_excluded(title):
                    continue
                seen.add(url)
                out.append(
                    {
                        "url": url,
                        "title": title,
                        "company": company or "Empresa (LinkedIn)",
                        "location": f"Remoto ({'LATAM / USD' if loc == 'Latin America' else 'Brasil'})",
                        "source": "linkedin",
                        "published_at": (dt or "")[:10],
                        "description": f"{title} {company} {kw}",
                    }
                )
            time.sleep(0.8)
        except Exception:
            continue
    return out


def _fetch_gupy_remote() -> list[dict[str, Any]]:
    terms = ["Cientista de Dados", "Data Scientist", "Machine Learning", "Analista de Dados Junior"]
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for term in terms:
        try:
            r = requests.get(
                "https://portal.api.gupy.io/api/v1/jobs",
                params={"jobName": term, "isRemoteWork": "true", "limit": 25},
                headers=HEADERS,
                timeout=10,
            )
            if r.status_code != 200:
                continue
            for j in r.json().get("data", []):
                url = (j.get("jobUrl") or "").strip()
                title = (j.get("name") or "").strip()
                if not url or url in seen or not title or _is_senior_or_excluded(title):
                    continue
                if not j.get("isRemoteWork"):
                    continue
                seen.add(url)
                out.append(
                    {
                        "url": url,
                        "title": title,
                        "company": (j.get("careerPageName") or "Empresa (Gupy)").strip(),
                        "location": "Remoto (Brasil)",
                        "source": "gupy",
                        "published_at": (j.get("publishedDate") or "")[:10],
                        "description": (j.get("description") or "")[:2500],
                    }
                )
        except Exception:
            continue
    return out


def _fetch_remotive_ds() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        r = requests.get(
            "https://remotive.com/api/remote-jobs",
            params={"category": "data", "limit": 40},
            headers=HEADERS,
            timeout=12,
        )
        if r.status_code != 200:
            return out
        for j in r.json().get("jobs", []):
            title = (j.get("title") or "").strip()
            url = (j.get("url") or "").strip()
            loc = (j.get("candidate_required_location") or "Worldwide").strip()
            if not title or not url or _is_senior_or_excluded(title):
                continue
            loc_low = loc.lower()
            if not any(ok in loc_low for ok in ("worldwide", "anywhere", "latam", "latin", "brazil", "americas")):
                continue
            desc = re.sub(r"<[^>]+>", " ", j.get("description") or "")
            out.append(
                {
                    "url": url,
                    "title": title,
                    "company": (j.get("company_name") or "Remote Company").strip(),
                    "location": f"Remoto ({loc})",
                    "source": "remotive",
                    "published_at": (j.get("publication_date") or "")[:10],
                    "description": desc[:2500],
                }
            )
    except Exception:
        pass
    return out


def run_lusga_hunt(db_path: Path = DB_PATH, min_score: float = 48.0) -> dict[str, Any]:
    """Busca vagas 100% remotas para o perfil do Lucas (Data Science / ML Jr) e salva na tabela isolada lusga_jobs."""
    init_lusga_db(db_path)
    raw_jobs = _fetch_linkedin_guest_remote() + _fetch_gupy_remote() + _fetch_remotive_ds()

    now = datetime.now(timezone.utc).isoformat()
    inserted = 0
    updated = 0
    approved = 0

    with sqlite3.connect(str(db_path)) as conn:
        for item in raw_jobs:
            score, matched, reasons = _score_lusga_job(
                item["title"], item["company"], item.get("description") or "", item.get("location") or ""
            )
            if score < min_score:
                continue
            approved += 1
            existing = conn.execute("SELECT id, status FROM lusga_jobs WHERE url = ?", (item["url"],)).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO lusga_jobs
                    (url, title, company, location, source, published_at, description, total_score, matched_skills, reasons, status, first_seen_at, last_seen_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', ?, ?)
                    """,
                    (
                        item["url"],
                        item["title"],
                        item["company"],
                        item["location"],
                        item["source"],
                        item.get("published_at") or "",
                        item.get("description") or "",
                        score,
                        json.dumps(matched, ensure_ascii=False),
                        json.dumps(reasons, ensure_ascii=False),
                        now,
                        now,
                    ),
                )
                inserted += 1
            else:
                conn.execute(
                    """
                    UPDATE lusga_jobs
                    SET total_score = ?, matched_skills = ?, reasons = ?, last_seen_at = ?
                    WHERE id = ?
                    """,
                    (
                        score,
                        json.dumps(matched, ensure_ascii=False),
                        json.dumps(reasons, ensure_ascii=False),
                        now,
                        existing[0],
                    ),
                )
                updated += 1
        conn.commit()

    return {
        "fetched": len(raw_jobs),
        "approved": approved,
        "new": inserted,
        "updated": updated,
    }


def list_lusga_jobs(db_path: Path = DB_PATH, limit: int = 120) -> list[dict[str, Any]]:
    init_lusga_db(db_path)
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT * FROM lusga_jobs
            ORDER BY
                CASE status WHEN 'new' THEN 0 WHEN 'sent' THEN 1 ELSE 2 END,
                total_score DESC,
                published_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


def update_lusga_status(job_id: int, status: str, db_path: Path = DB_PATH) -> bool:
    init_lusga_db(db_path)
    with sqlite3.connect(str(db_path)) as conn:
        cur = conn.execute("UPDATE lusga_jobs SET status = ? WHERE id = ?", (status, job_id))
        conn.commit()
        return cur.rowcount > 0


def build_telegram_digest(db_path: Path = DB_PATH, limit: int = 8) -> dict[str, Any]:
    """Gera mensagem pronta para envio via Telegram Bot API (ou copiar para WhatsApp)."""
    jobs = [j for j in list_lusga_jobs(db_path, limit=50) if j.get("status") == "new"][:limit]
    if not jobs:
        return {"count": 0, "text": "Nenhuma vaga nova remota para o Lusga no momento.", "html": "Nenhuma vaga nova remota para o Lusga no momento.", "jobs": []}
    lines = ["🚀 *Vagas Remotas — Data Science / ML Jr (Lusga)*\n"]
    html_lines = ["🚀 <b>Vagas Remotas — Data Science / ML Jr (Lusga)</b>"]
    for idx, j in enumerate(jobs, 1):
        score = int(round(float(j.get("total_score") or 0)))
        lines.append(
            f"{idx}. *[{score}%]* {j['title']} — _{j['company']}_\n"
            f"   📍 {j['location']} · {j['source']}\n"
            f"   🔗 {j['url']}"
        )
        title_h = html.escape(str(j["title"]))
        comp_h = html.escape(str(j["company"]))
        loc_h = html.escape(str(j["location"]))
        src_h = html.escape(str(j["source"]))
        url_h = html.escape(str(j["url"]), quote=True)
        html_lines.append(
            f"{idx}. <b>[{score}%]</b> {title_h} — <i>{comp_h}</i>\n"
            f"   📍 {loc_h} · {src_h}\n"
            f"   🔗 <a href=\"{url_h}\">Ver vaga</a>"
        )
    return {
        "count": len(jobs),
        "text": "\n\n".join(lines),
        "html": "\n\n".join(html_lines),
        "jobs": [{"id": j["id"], "title": j["title"], "company": j["company"], "url": j["url"], "score": j["total_score"]} for j in jobs],
    }


def send_telegram_digest(db_path: Path = DB_PATH, limit: int = 8, mark_sent: bool = True) -> dict[str, Any]:
    """Envia o digest via Telegram Bot API quando TELEGRAM_BOT_TOKEN e LUSGA_TELEGRAM_CHAT_ID estiverem no .env."""
    load_dotenv(BASE_DIR / ".env", override=True)
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("LUSGA_TELEGRAM_CHAT_ID", "").strip()
    digest = build_telegram_digest(db_path, limit=limit)
    if not token or not chat_id:
        return {"ok": False, "detail": "Defina TELEGRAM_BOT_TOKEN e LUSGA_TELEGRAM_CHAT_ID no .env", "digest": digest}
    if digest["count"] == 0:
        return {"ok": True, "sent": 0, "detail": "Nenhuma vaga nova para enviar."}
    resp = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat_id, "text": digest["html"], "parse_mode": "HTML", "disable_web_page_preview": True},
        timeout=15,
    )
    ok = resp.status_code == 200
    if ok and mark_sent:
        job_ids = [int(j["id"]) for j in digest["jobs"] if j.get("id") is not None]
        if job_ids:
            with sqlite3.connect(str(db_path)) as conn:
                conn.executemany("UPDATE lusga_jobs SET status = 'sent' WHERE id = ?", [(jid,) for jid in job_ids])
                conn.commit()
    detail = ""
    if not ok:
        try:
            detail = resp.json().get("description", resp.text)
        except Exception:
            detail = resp.text
    return {"ok": ok, "status_code": resp.status_code, "sent": digest["count"] if ok else 0, "detail": detail}


def main() -> None:
    load_dotenv(BASE_DIR / ".env", override=True)
    hunt = run_lusga_hunt()
    send = send_telegram_digest(limit=8)
    print(f"[LUSGA] hunt={hunt} | telegram={send}")


if __name__ == "__main__":
    main()
