from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

from ..models import Job
from .base import BaseCollector, strip_html


FIRECRAWL_SCRAPE_URL = "https://api.firecrawl.dev/v2/scrape"
BASE_DIR = Path(__file__).resolve().parent.parent.parent
STATE_PATH = BASE_DIR / "data" / "firecrawl_alexandria_state.json"


def _extract_job_items(payload: Any) -> list[dict[str, Any]]:
    """Extrai a lista de vagas de diferentes envelopes da API Firecrawl Alexandria."""
    if not payload:
        return []
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if not isinstance(payload, dict):
        return []

    alex = payload.get("alexandria")
    if isinstance(alex, list) and alex:
        first = alex[0]
        if isinstance(first, dict):
            return _extract_job_items(first.get("data") or first.get("result") or first)
    if isinstance(payload.get("data"), dict):
        inner = payload["data"]
        if "alexandria" in inner:
            return _extract_job_items(inner)
        for key in ("data", "jobs", "results", "items"):
            val = inner.get(key)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
    for key in ("data", "jobs", "results", "items"):
        val = payload.get(key)
        if isinstance(val, list):
            return [x for x in val if isinstance(x, dict)]
    return []


def _format_salary(item: dict[str, Any]) -> str:
    if item.get("salary_string"):
        return str(item["salary_string"]).strip()
    min_sal = item.get("min_annual_salary_usd") or item.get("min_annual_salary")
    max_sal = item.get("max_annual_salary_usd") or item.get("max_annual_salary")
    currency = item.get("salary_currency") or "USD"
    if min_sal and max_sal:
        return f"{currency} {int(min_sal):,}–{int(max_sal):,}/yr"
    if min_sal:
        return f"{currency} {int(min_sal):,}+/yr"
    return str(item.get("salary") or "").strip()


class FirecrawlAlexandriaCollector(BaseCollector):
    """Coletor opcional via Firecrawl Alexandria (provider TheirStack) com proteção de créditos."""

    name = "firecrawl_alexandria"

    def _should_skip_by_interval(self, min_interval_hours: float, state_path: Path) -> bool:
        if min_interval_hours <= 0 or not state_path.exists():
            return False
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
            last_run = datetime.fromisoformat(state.get("last_run_at", ""))
            if last_run.tzinfo is None:
                last_run = last_run.replace(tzinfo=timezone.utc)
            return datetime.now(timezone.utc) - last_run < timedelta(hours=min_interval_hours)
        except Exception:
            return False

    def _save_run_state(self, state_path: Path, queries_executed: int, jobs_found: int) -> None:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "last_run_at": datetime.now(timezone.utc).isoformat(),
            "queries_executed": queries_executed,
            "jobs_found": jobs_found,
        }
        state_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def fetch(self, config: dict[str, Any]) -> list[Job]:
        api_key = os.getenv("FIRECRAWL_API_KEY", "").strip()
        if not api_key:
            return []

        state_path = Path(config.get("_state_path") or STATE_PATH)
        min_interval_hours = float(config.get("min_interval_hours", 168))
        if not config.get("force", False) and self._should_skip_by_interval(min_interval_hours, state_path):
            return []

        queries = config.get("queries") or [
            {"title_or": ["AI Engineer", "AI Automation Engineer"], "remote": True, "country_codes": ["BR"]},
            {"title_or": ["Analytics Engineer", "GTM Engineer", "RevOps"], "remote": True, "country_codes": ["BR"]},
        ]
        max_queries = int(config.get("max_queries_per_run", 3))
        limit_per_query = int(config.get("limit_per_query", 15))
        max_age_days = int(config.get("max_age_days", 14))
        provider = str(config.get("provider") or "theirstack")
        capability = str(config.get("capability") or "jobs/search")

        collected: list[Job] = []
        seen_ids: set[str] = set()
        executed = 0

        for q in queries[:max_queries]:
            options: dict[str, Any] = {
                "posted_at_max_age_days": max_age_days,
                "limit": limit_per_query,
            }
            if isinstance(q, str):
                options["job_title_or"] = [q]
                options["remote"] = True
            elif isinstance(q, dict):
                if q.get("title_or"):
                    options["job_title_or"] = q["title_or"]
                if q.get("remote") is not None:
                    options["remote"] = bool(q["remote"])
                if q.get("country_codes"):
                    options["job_country_code_or"] = q["country_codes"]
                if q.get("min_salary_usd"):
                    options["min_salary_usd"] = int(q["min_salary_usd"])

            try:
                resp = requests.post(
                    FIRECRAWL_SCRAPE_URL,
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "alexandria": {
                            "provider": provider,
                            "capability": capability,
                            "options": options,
                        }
                    },
                    timeout=30,
                )
                resp.raise_for_status()
                items = _extract_job_items(resp.json())
                executed += 1
            except Exception as exc:
                print(f"[AVISO] firecrawl_alexandria query falhou: {exc}")
                continue

            for item in items:
                title = str(item.get("job_title") or item.get("title") or "").strip()
                url = str(item.get("final_url") or item.get("url") or item.get("source_url") or "").strip()
                if not title or not url:
                    continue
                ext_id = str(item.get("id") or url)
                if ext_id in seen_ids:
                    continue
                seen_ids.add(ext_id)

                company_obj = item.get("company_object") if isinstance(item.get("company_object"), dict) else {}
                company = str(
                    item.get("company")
                    or item.get("company_name")
                    or company_obj.get("name")
                    or "Empresa"
                ).strip()
                location = str(item.get("location") or item.get("short_location") or "Remoto").strip()
                is_remote = bool(item.get("remote") or "remote" in location.lower() or "remoto" in location.lower())
                work_mode = "remote" if is_remote else ("hybrid" if bool(item.get("hybrid")) else "unknown")
                country = str(item.get("country") or item.get("country_code") or ("Brasil" if "BR" in str(options.get("job_country_code_or", "")) else "Internacional"))
                desc = strip_html(str(item.get("description") or ""))
                published_at = str(item.get("date_posted") or item.get("posted_at") or "").strip()
                salary = _format_salary(item)
                tags = item.get("technology_slugs") or item.get("tags") or []

                collected.append(
                    Job(
                        external_id=ext_id,
                        source=self.name,
                        title=title,
                        company=company,
                        location=location,
                        work_mode=work_mode,
                        url=url,
                        description=desc,
                        salary=salary,
                        published_at=published_at,
                        country=country,
                        raw_tags=[str(t) for t in tags[:10]] if isinstance(tags, list) else [],
                    )
                )

        if executed > 0:
            self._save_run_state(state_path, executed, len(collected))
        return collected
