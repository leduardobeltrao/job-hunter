from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone


def parse_published_date(raw: str | None, now: datetime | None = None) -> datetime | None:
    """Converte strings de data (ISO, DD/MM/YYYY, 'há 3 dias', '2 weeks ago', etc.) em datetime UTC."""
    if not raw:
        return None
    text = raw.strip()
    if not text:
        return None

    ref = now or datetime.now(timezone.utc)

    # 1. ISO 8601 (ex: 2026-12-03, 2026-11-25T14:53:00-05:00, 2026-11-17T16:13:54.885Z)
    iso_candidate = text.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        pass

    # 2. Formato brasileiro DD/MM/YYYY (ex: vagas.com.br)
    m_br = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", text)
    if m_br:
        day, month, year = int(m_br.group(1)), int(m_br.group(2)), int(m_br.group(3))
        try:
            return datetime(year, month, day, tzinfo=timezone.utc)
        except ValueError:
            return None

    low = text.lower()

    # 3. Palavras-chave diretas
    if any(k in low for k in ("hoje", "today", "just now", "agora", "minutos", "minute", "min ago")):
        return ref
    if any(k in low for k in ("ontem", "yesterday")):
        return ref - timedelta(days=1)

    # 4. Relativas em português: "há 5 dias", "há mais de 30 dias", "há 2 semanas", "há 1 mês", "há 12 horas"
    m_pt = re.search(
        r"(?:há|ha)\s+(?:mais\s+de\s+)?(\d+)\s*\+?\s*(hora|horas|dia|dias|semana|semanas|mês|mes|meses|ano|anos)",
        low,
    )
    if m_pt:
        val = int(m_pt.group(1))
        unit = m_pt.group(2)
        if "hora" in unit:
            return ref - timedelta(hours=val)
        if "dia" in unit:
            return ref - timedelta(days=val)
        if "semana" in unit:
            return ref - timedelta(days=val * 7)
        if "mês" in unit or "mes" in unit:
            return ref - timedelta(days=val * 30)
        if "ano" in unit:
            return ref - timedelta(days=val * 365)

    # 5. Relativas em inglês: "3 days ago", "30+ days ago", "2 weeks ago", "1 month ago", "5 hours ago"
    m_en = re.search(
        r"(\d+)\s*\+?\s*(hour|hours|day|days|week|weeks|month|months|year|years)\s+ago",
        low,
    )
    if m_en:
        val = int(m_en.group(1))
        unit = m_en.group(2)
        if "hour" in unit:
            return ref - timedelta(hours=val)
        if "day" in unit:
            return ref - timedelta(days=val)
        if "week" in unit:
            return ref - timedelta(days=val * 7)
        if "month" in unit:
            return ref - timedelta(days=val * 30)
        if "year" in unit:
            return ref - timedelta(days=val * 365)

    return None


def get_job_age_days(raw: str | None, now: datetime | None = None) -> int | None:
    dt = parse_published_date(raw, now=now)
    if dt is None:
        return None
    ref = now or datetime.now(timezone.utc)
    delta = ref - dt
    return max(0, delta.days)


def is_job_fresh(raw: str | None, max_age_days: int, allow_unknown: bool = True, now: datetime | None = None) -> bool:
    if max_age_days <= 0:
        return True
    age = get_job_age_days(raw, now=now)
    if age is None:
        return allow_unknown
    return age <= max_age_days


def normalize_published_at(raw: str | None, now: datetime | None = None) -> str:
    """Retorna YYYY-MM-DD se a data for reconhecível, ou a string original caso contrário."""
    dt = parse_published_date(raw, now=now)
    if dt is None:
        return (raw or "").strip()
    return dt.strftime("%Y-%m-%d")
