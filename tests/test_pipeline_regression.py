"""Testes de regressão do pipeline ATS, geração de CV 1-página, tracker CSV/analytics e interview-tutor."""
from __future__ import annotations

import json
import shutil
import unittest
from pathlib import Path

from src.ats_optimizer import extract_job_keywords, score_resume_for_job
from src.email_tracker import export_applications_csv, get_outcome_analytics
from src.interview_tutor_helper import cmd_context, cmd_list
from src.matcher import JobMatcher
from src.models import Job
from src.resume_tailor import generate_tailored_kit


class TestPipelineRegression(unittest.TestCase):
    def _cleanup_kit(self, kit: dict) -> None:
        html_p = Path(kit["html_path"])
        if html_p.exists() and "_REGRESSION_" in html_p.parent.name:
            shutil.rmtree(html_p.parent, ignore_errors=True)

    def test_extract_job_keywords_ai_agents(self) -> None:
        kws = extract_job_keywords(
            "Senior AI Engineer - LLM Agents",
            "Build Python AI agents with LangGraph, RAG, FastAPI, Docker, AWS, SQL and weekly evals.",
            "ai_agents",
        )
        self.assertIn("python", kws)
        self.assertIn("rag", kws)
        self.assertIn("evals", kws)

    def test_tailored_kit_ai_en_one_page_and_no_pt_leak(self) -> None:
        job = {
            "title": "AI Engineer - Multi-Agent Systems",
            "company": "_REGRESSION_AI_",
            "location": "Remote",
            "country": "United States",
            "url": "https://example.com/job/1",
            "description": (
                "We are hiring an AI Engineer to build production LLM agents in Python, "
                "FastAPI, SQL, PostgreSQL, AWS, Docker, RAG, prompt engineering and evals."
            ),
        }
        kit = generate_tailored_kit(job, force_lang="en", force_track="ai_agents", run_ats_loop=True)
        try:
            self.assertTrue(kit["pdf_generated"], "PDF deveria ter sido gerado")
            rep = kit["ats_report"]
            self.assertIsNotNone(rep)
            self.assertEqual(rep["pages"], 1, f"CV EN estourou 1 página: {rep['pages']}")
            self.assertEqual(rep["pt_leaks"], [], f"Vazamento de PT no CV EN: {rep['pt_leaks']}")
            self.assertEqual(rep["duplicate_skills"], [], f"Skills duplicadas: {rep['duplicate_skills']}")
            self.assertGreaterEqual(rep["ats_score"], 75.0)
            self.assertTrue(Path(kit["ats_path"]).exists())
        finally:
            self._cleanup_kit(kit)

    def test_tailored_kit_chem_pt_one_page(self) -> None:
        job = {
            "title": "Engenheiro Químico - Processos Industriais e Utilidades",
            "company": "_REGRESSION_CHEM_",
            "location": "Rio de Janeiro, RJ",
            "country": "Brasil",
            "url": "https://example.com/job/2",
            "description": (
                "Atuação em processos industriais, utilidades, osmose reversa, tratamento de efluentes, "
                "licenciamento ambiental, ISO 9001, ISO 14001, Lean Six Sigma Green Belt, Power BI e Python."
            ),
        }
        kit = generate_tailored_kit(job, force_lang="pt", force_track="chemical_process_env", run_ats_loop=True)
        try:
            self.assertTrue(kit["pdf_generated"])
            rep = kit["ats_report"]
            self.assertIsNotNone(rep)
            self.assertEqual(rep["pages"], 1, f"CV PT Eng. Química estourou 1 página: {rep['pages']}")
            self.assertEqual(rep["duplicate_skills"], [])
            self.assertGreaterEqual(rep["ats_score"], 75.0)
        finally:
            self._cleanup_kit(kit)

    def test_tracker_csv_and_analytics(self) -> None:
        csv_path = export_applications_csv()
        self.assertTrue(csv_path.exists())
        analytics = get_outcome_analytics()
        self.assertIn("counts", analytics)
        self.assertIn("by_track", analytics)

    def test_interview_tutor_helper(self) -> None:
        listed = cmd_list(limit=5)
        self.assertIn("applications", listed)
        ctx = cmd_context()
        self.assertIn("candidate_evidence", ctx)
        self.assertIsNotNone(ctx["candidate_evidence"].get("experiences"))

    def test_location_filter_blocks_non_rj_onsite_and_fake_remote(self) -> None:
        profile = json.loads(
            (Path(__file__).resolve().parent.parent / "config" / "profile.json").read_text(encoding="utf-8")
        )
        matcher = JobMatcher(profile=profile)

        # 1. Falso "Remoto (Araucária, PR)" terminando em "Presencial" (Mercado Envios)
        fake_remote_pr = Job(
            external_id="reg-1",
            source="linkedin",
            title="Analista Pleno de Melhoria Contínua - Mercado Envios",
            company="Mercado Livre",
            location="Remoto (Araucária, PR)",
            work_mode="remote",
            url="https://example.com/1",
            description="Implementar projetos de melhoria contínua com Lean, DMAIC, PDCA, Kaizen, 5S e GenAI. O melhor está chegando! Presencial",
            country="Brasil",
        )
        res_pr = matcher.score_job(fake_remote_pr)
        self.assertTrue(res_pr.excluded, "Vaga presencial em Araucária/PR marcada como Remoto deveria ser excluída")

        # 2. Falso "Remoto (Barueri, SP)" com Vale-Transporte / Local de trabalho: Local (Porto)
        fake_remote_sp = Job(
            external_id="reg-2",
            source="linkedin",
            title="Analista de Planejamento e Processos Operacionais Pleno",
            company="Porto",
            location="Remoto (Barueri, SP)",
            work_mode="remote",
            url="https://example.com/2",
            description=(
                "Melhoria contínua de processos com Lean Six Sigma, Power BI, SQL e KPIs. "
                "Benefícios: Vale-Transporte. Local de trabalho: Local (Atuamos com modelos híbridos)."
            ),
            country="Brasil",
        )
        res_sp_fake = matcher.score_job(fake_remote_sp)
        self.assertTrue(res_sp_fake.excluded, "Vaga híbrida/presencial em Barueri/SP deveria ser excluída")

        # 3. Presencial em SP mesmo com fit alto -> deve ser excluída (foco presencial é RJ)
        onsite_sp = Job(
            external_id="reg-3",
            source="linkedin",
            title="AI Engineer Pleno",
            company="Empresa SP",
            location="São Paulo, SP",
            work_mode="onsite",
            url="https://example.com/3",
            description="Construir agentes de IA em Python, LLM, RAG, FastAPI, Docker, AWS e SQL.",
            country="Brasil",
        )
        res_sp = matcher.score_job(onsite_sp)
        self.assertTrue(res_sp.excluded, "Vaga presencial em SP deveria ser excluída")

        # 4. Presencial no RJ -> deve ser aprovada no bucket rj
        onsite_rj = Job(
            external_id="reg-4",
            source="linkedin",
            title="Analista de Processos Pleno - Melhoria Contínua",
            company="Empresa RJ",
            location="Rio de Janeiro, RJ",
            work_mode="onsite",
            url="https://example.com/4",
            description="Atuação presencial no Rio de Janeiro com Lean Six Sigma, Power BI, Python, SQL e melhoria contínua.",
            country="Brasil",
        )
        res_rj = matcher.score_job(onsite_rj)
        self.assertFalse(res_rj.excluded, "Vaga presencial no RJ deveria ser aprovada")
        self.assertEqual(res_rj.location_bucket, "rj")

        # 5. Remoto real no Brasil -> deve ser aprovada no bucket remote
        true_remote = Job(
            external_id="reg-5",
            source="linkedin",
            title="AI Engineer Pleno",
            company="Empresa Remota",
            location="Remoto (Brasil)",
            work_mode="remote",
            url="https://example.com/5",
            description="Vaga 100% remota para construir agentes de IA com Python, LLMs, RAG, FastAPI e SQL.",
            country="Brasil",
        )
        res_rem = matcher.score_job(true_remote)
        self.assertFalse(res_rem.excluded, "Vaga 100% remota deveria ser aprovada")
        self.assertEqual(res_rem.location_bucket, "remote")


if __name__ == "__main__":
    unittest.main()
