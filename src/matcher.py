from __future__ import annotations

import json
import os
import re
from typing import Any

import requests

from .models import Job, MatchResult


def _has_term(text: str, term: str) -> bool:
    t = term.lower().strip()
    if not t:
        return False
    # Usa fronteira de palavra para termos simples (evita "rust" em "trust", "scala" em "scalable", "sap" em "whatsapp")
    if " " not in t and all(ch.isalnum() or ch in "+#.-" for ch in t):
        return re.search(rf"(?<![a-zà-ÿ0-9]){re.escape(t)}(?![a-zà-ÿ0-9])", text) is not None
    return t in text


class JobMatcher:
    def __init__(self, profile: dict[str, Any], resume_text: str = "") -> None:
        self.profile = profile
        self.resume_text = resume_text

    def score_job(self, job: Job) -> MatchResult:
        title_low = job.title.lower()
        loc_low = f"{job.location} {job.country}".lower()
        full_text = f"{job.title} {job.company} {job.location} {' '.join(job.raw_tags)} {job.description}".lower()

        # 1. Exclusões óbvias por título
        for bad in self.profile.get("exclude_title_keywords", []):
            if bad.lower() in title_low:
                return MatchResult(
                    job=job,
                    total_score=0.0,
                    content_score=0.0,
                    title_score=0.0,
                    skills_score=0.0,
                    seniority_score=0.0,
                    location_score=0.0,
                    location_bucket="excluded",
                    excluded=True,
                    exclude_reason=f"Título excluído ({bad})",
                )

        reasons: list[str] = []

        # 2. Score de Título (0 - 30)
        roles = self.profile.get("target_roles", {})
        title_score = 0.0
        matched_tier = None
        for term in roles.get("tier_1_core", []):
            if _has_term(title_low, term):
                title_score = 30.0
                matched_tier = f"Cargo core ({term})"
                break
        if title_score == 0.0:
            for term in roles.get("tier_2_strong", []):
                if _has_term(title_low, term):
                    title_score = 23.0
                    matched_tier = f"Cargo forte ({term})"
                    break
        if title_score == 0.0:
            for term in roles.get("tier_3_adjacent", []):
                if _has_term(title_low, term):
                    title_score = 15.0
                    matched_tier = f"Cargo adjacente ({term})"
                    break
        if title_score == 0.0:
            for kw in ("ai", "ia", "dados", "data", "analytics", "automação", "automation", "llm", "ml", "processos", "ambiental", "químic", "quimic"):
                if _has_term(title_low, kw):
                    title_score = 11.0
                    matched_tier = f"Sinal no título ({kw})"
                    break

        if matched_tier:
            reasons.append(matched_tier)

        # 3. Score de Skills (0 - 35) com retorno decrescente + compensação p/ descrições curtas
        skills_cfg = self.profile.get("skills", {})
        matched_skills: list[str] = []
        raw_skill_pts = 0.0

        for skill in skills_cfg.get("core_ai_automation", []):
            if _has_term(full_text, skill):
                matched_skills.append(skill)
                raw_skill_pts += 3.8

        for skill in skills_cfg.get("chemical_process_env", []):
            if _has_term(full_text, skill):
                matched_skills.append(skill)
                raw_skill_pts += 3.5

        for skill in skills_cfg.get("data_bi_cloud", []):
            if _has_term(full_text, skill):
                matched_skills.append(skill)
                raw_skill_pts += 2.2

        for skill in skills_cfg.get("management_business", []):
            if _has_term(full_text, skill):
                matched_skills.append(skill)
                raw_skill_pts += 1.8

        dedup_skills = list(dict.fromkeys(matched_skills))
        # Retorno decrescente: evita inflar 35/35 só por palavras genéricas
        if raw_skill_pts <= 20.0:
            skills_score = raw_skill_pts
        else:
            skills_score = 20.0 + (raw_skill_pts - 20.0) * 0.45
        skills_score = min(35.0, skills_score)

        # Compensação justa quando a fonte traz snippet curto (<350 chars) mas o título é forte
        if len(job.description or "") < 350 and title_score >= 23.0 and skills_score < 16.0:
            skills_score = 16.0
            reasons.append("Descrição curta (score conservador)")

        if title_score == 0.0 and skills_score < 12.0:
            return MatchResult(
                job=job,
                total_score=0.0,
                content_score=0.0,
                title_score=0.0,
                skills_score=skills_score,
                seniority_score=0.0,
                location_score=0.0,
                location_bucket="excluded",
                matched_skills=dedup_skills[:10],
                excluded=True,
                exclude_reason="Baixa aderência de título e competências",
            )

        if dedup_skills:
            reasons.append(f"{len(dedup_skills)} skills em comum")

        # 4. Senioridade realista (Pleno / Coordenador / Associate / Especialista = ideal; Sênior = stretch real)
        sen_cfg = self.profile.get("seniority_preferences", {})
        seniority_score = 6.0
        if any(p.lower() in title_low for p in sen_cfg.get("hardcore_swe_penalties", [])):
            seniority_score = -14.0
            reasons.append("SWE Sênior puro (acima do foco)")
        elif any(_has_term(title_low, s) for s in sen_cfg.get("preferred", []) + ["associate"]):
            seniority_score = 10.0
            reasons.append("Senioridade ideal")
        elif any(_has_term(title_low, s) for s in sen_cfg.get("moderate_senior", [])):
            seniority_score = -4.0
            reasons.append("Nível Sênior (stretch)")
        elif any(_has_term(title_low, s) for s in sen_cfg.get("deprioritized", [])):
            seniority_score = -8.0
            reasons.append("Senioridade abaixo do perfil")

        # 5. Penalidades honestas por GAPS (anos de experiência exigidos + stack fora do currículo)
        gap_penalty = 0.0
        missing_hints: list[str] = []

        exp_years = [
            int(m)
            for m in re.findall(r"(?<!\d)(\d{1,2})\s*\+?\s*(?:anos|years)\s*(?:de\s+experiência|of\s+experience|exp|ou\s+mais)?", full_text)
            if 1 <= int(m) <= 20
        ]
        if exp_years:
            max_req_years = max(exp_years)
            if max_req_years >= 8:
                gap_penalty += 16.0
                missing_hints.append(f"Exige {max_req_years}+ anos exp.")
                reasons.append(f"Exige {max_req_years}+ anos")
            elif max_req_years >= 6:
                gap_penalty += 9.0
                missing_hints.append(f"Exige {max_req_years}+ anos exp.")
                reasons.append(f"Exige {max_req_years}+ anos")
            elif max_req_years >= 5:
                gap_penalty += 4.0
                missing_hints.append("Exige 5+ anos exp.")

        # Ferramentas pesadas que NÃO constam no currículo atual
        non_resume_stack = [
            "java", "c#", ".net", "golang", "rust", "ruby", "php", "scala",
            "spark", "kafka", "airflow", "dbt", "snowflake", "terraform",
            "pytorch", "tensorflow", "fine-tuning", "rlhf",
            "aspen", "hysys", "autocad", "revit", "sap ", "salesforce",
            "react", "angular", "vue", "typescript", "node.js", "swift", "kotlin",
            "florestal", "agronomia", "biologia", "geologia"
        ]
        missing_tools = [t.strip() for t in non_resume_stack if _has_term(full_text, t)]
        if missing_tools:
            tool_pen = min(15.0, len(missing_tools) * 2.5)
            gap_penalty += tool_pen
            missing_hints.extend(missing_tools[:5])
            reasons.append(f"Gaps: {', '.join(missing_tools[:3])}")

        # Score de conteúdo normalizado (0 - 100) já descontando gaps
        content_raw = max(0.0, title_score + skills_score + seniority_score - gap_penalty)
        content_score = round(min(100.0, (content_raw / 75.0) * 100.0), 1)

        # 6. Localização & Modelo (Remoto, Estado do RJ, ou Fora do RJ se muito bom)
        loc_cfg = self.profile.get("location_preferences", {})
        remote_kws = loc_cfg.get("remote_keywords", [])
        rj_kws = loc_cfg.get("rj_keywords", [])
        out_min = float(loc_cfg.get("out_of_state_min_content_score", 62))

        is_remote = job.work_mode == "remote" or any(_has_term(loc_low, k) for k in remote_kws)
        is_rj = any(_has_term(loc_low, k) for k in rj_kws)

        if is_remote:
            location_bucket = "remote"
            location_score = 12.0
            reasons.append("Remoto")
        elif is_rj:
            location_bucket = "rj"
            location_score = 11.0
            reasons.append("Estado do RJ")
        else:
            if content_score >= out_min:
                location_bucket = "out_of_state_highlight"
                location_score = 3.0
                reasons.append("Destaque fora do RJ (alto fit)")
            else:
                return MatchResult(
                    job=job,
                    total_score=0.0,
                    content_score=content_score,
                    title_score=title_score,
                    skills_score=skills_score,
                    seniority_score=seniority_score,
                    location_score=0.0,
                    location_bucket="out_of_state_filtered",
                    matched_skills=dedup_skills[:10],
                    missing_hints=missing_hints[:6],
                    excluded=True,
                    exclude_reason="Fora do RJ sem fit excepcional",
                )

        # Total calibrado (máx realista ~92% com zero gaps)
        raw_total = title_score + skills_score + seniority_score + location_score - gap_penalty
        total_score = round(max(0.0, min(94.0, raw_total)), 1)

        return MatchResult(
            job=job,
            total_score=total_score,
            content_score=content_score,
            title_score=title_score,
            skills_score=round(skills_score, 1),
            seniority_score=seniority_score,
            location_score=location_score,
            location_bucket=location_bucket,
            matched_skills=dedup_skills[:12],
            missing_hints=missing_hints[:6],
            reasons=reasons,
        )

    def enrich_with_llm(self, matches: list[MatchResult], top_n: int = 10) -> None:
        """Opcional: se GEMINI_API_KEY ou OPENAI_API_KEY existir no .env, enriquece as top N vagas."""
        gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
        openai_key = os.getenv("OPENAI_API_KEY", "").strip()
        if not gemini_key and not openai_key:
            return

        targets = matches[:top_n]
        if not targets:
            return

        resume_excerpt = (self.resume_text or self.profile.get("summary", ""))[:3500]
        jobs_payload = [
            {
                "idx": i,
                "title": m.job.title,
                "company": m.job.company,
                "location": m.job.location,
                "description": m.job.description[:1200],
            }
            for i, m in enumerate(targets)
        ]

        prompt = (
            "Você é um recrutador técnico analisando vagas para o candidato abaixo.\n"
            f"CURRÍCULO:\n{resume_excerpt}\n\n"
            f"VAGAS (JSON):\n{json.dumps(jobs_payload, ensure_ascii=False)}\n\n"
            "Responda APENAS um JSON válido no formato de lista: "
            '[{"idx": 0, "summary": "1 frase direta explicando o fit", "resume_tip": "1 frase com o que destacar no currículo para essa vaga"}]'
        )

        try:
            if gemini_key:
                model = os.getenv("LLM_MODEL", "").strip() or "gemini-2.5-flash"
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={gemini_key}"
                resp = requests.post(
                    url,
                    json={
                        "contents": [{"parts": [{"text": prompt}]}],
                        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
                    },
                    timeout=30,
                )
                resp.raise_for_status()
                text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
            else:
                model = os.getenv("LLM_MODEL", "").strip() or "gpt-4o-mini"
                resp = requests.post(
                    "https://api.openai.com/v1/chat/completions",
                    headers={"Authorization": f"Bearer {openai_key}", "Content-Type": "application/json"},
                    json={
                        "model": model,
                        "temperature": 0.2,
                        "messages": [{"role": "user", "content": prompt}],
                    },
                    timeout=30,
                )
                resp.raise_for_status()
                text = resp.json()["choices"][0]["message"]["content"]

            # Extrai JSON mesmo se vier cercado por markdown
            cleaned = re.sub(r"^```json\s*|\s*```$", "", text.strip(), flags=re.IGNORECASE)
            items = json.loads(cleaned)
            if isinstance(items, list):
                for item in items:
                    idx = item.get("idx")
                    if isinstance(idx, int) and 0 <= idx < len(targets):
                        targets[idx].llm_summary = item.get("summary")
                        targets[idx].llm_resume_tips = item.get("resume_tip")
        except Exception:
            # Falha na LLM nunca deve quebrar o pipeline diário
            return
