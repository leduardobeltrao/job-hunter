from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from src.collectors.apify_linkedin_jobs import _build_linkedin_search_url
from src.collectors.firecrawl_alexandria import FirecrawlAlexandriaCollector
from src.collectors.linkedin import _compute_tpr_param
from src.hiring_manager_finder import (
    build_personalized_outreach,
    extract_company_domain,
    find_hiring_managers,
)


class TestFirecrawlAlexandriaIntegration(unittest.TestCase):
    def test_extract_company_domain_ignores_ats_and_keeps_corporate(self) -> None:
        self.assertEqual(extract_company_domain("https://boards.greenhouse.io/stripe/jobs/123"), "")
        self.assertEqual(extract_company_domain("https://www.linkedin.com/jobs/view/999"), "")
        self.assertEqual(extract_company_domain("https://careers.nubank.com.br/jobs/ai-engineer"), "nubank.com.br")
        self.assertEqual(extract_company_domain("https://www.seazone.com.br/carreiras"), "seazone.com.br")

    def test_find_hiring_managers_without_api_key_returns_helpful_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            with patch.dict(os.environ, {"FIRECRAWL_API_KEY": "", "MONID_API_KEY": ""}, clear=False):
                res = find_hiring_managers(
                    {"title": "AI Engineer", "company": "Acme Corp", "url": "https://acme.com/careers/1"},
                    db_path=db_path,
                )
            self.assertFalse(res["ok"])
            self.assertFalse(res["configured"])
            self.assertIn("FIRECRAWL_API_KEY", res["error"])
            self.assertIn("linkedin.com/search/results/people", res["linkedin_search_url"])

    def test_find_hiring_managers_fetches_normalizes_and_caches(self) -> None:
        fake_resp = MagicMock()
        fake_resp.status_code = 200
        fake_resp.json.return_value = {
            "alexandria": [
                {
                    "provider": "apollo",
                    "data": {
                        "people": [
                            {
                                "name": "Marina Silva",
                                "title": "Head of AI",
                                "organization_name": "Acme Corp",
                                "email": "marina@acme.com",
                                "linkedin_url": "https://linkedin.com/in/marina-silva",
                                "city": "São Paulo",
                                "country": "Brazil",
                            }
                        ]
                    },
                }
            ]
        }

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            job = {
                "title": "AI Engineer",
                "company": "Acme Corp",
                "url": "https://careers.acme.com/jobs/123",
                "description": "Build LLM agents in Python and SQL.",
            }
            with patch.dict(os.environ, {"FIRECRAWL_API_KEY": "fc-test-key", "MONID_API_KEY": ""}, clear=False):
                with patch("src.hiring_manager_finder.requests.post", return_value=fake_resp) as mock_post:
                    first = find_hiring_managers(job, db_path=db_path)
                    second = find_hiring_managers(job, db_path=db_path)

            self.assertEqual(mock_post.call_count, 1)
            self.assertTrue(first["ok"])
            self.assertFalse(first["cached"])
            self.assertEqual(len(first["contacts"]), 1)
            c = first["contacts"][0]
            self.assertEqual(c["name"], "Marina Silva")
            self.assertEqual(c["email"], "marina@acme.com")
            self.assertIn("Marina", c["outreach"]["dm"])
            self.assertIn("Marina", c["outreach"]["email_body"])

            # Segunda chamada deve vir do cache sem bater na API
            self.assertTrue(second["ok"])
            self.assertTrue(second["cached"])
            self.assertEqual(second["contacts"][0]["email"], "marina@acme.com")

    def test_outreach_language_pt_and_en(self) -> None:
        contact = {"name": "Carlos Mendes", "first_name": "Carlos", "company": "Stone"}
        pt = build_personalized_outreach(
            contact,
            {"title": "Engenheiro de IA", "company": "Stone", "description": "Atuação remota no Brasil com Python e SQL."},
        )
        en = build_personalized_outreach(
            contact,
            {
                "title": "AI Engineer",
                "company": "Stripe",
                "description": (
                    "We are looking for an AI Engineer to join our remote team. "
                    "Requirements: experience with Python, SQL, LLMs, and workflow automation. "
                    "Responsibilities include building production agents and collaborating with stakeholders."
                ),
            },
        )
        self.assertEqual(pt["lang"], "pt")
        self.assertIn("Olá, Carlos!", pt["dm"])
        self.assertEqual(en["lang"], "en")
        self.assertIn("Hi Carlos,", en["dm"])

    def test_collector_skips_without_key_and_respects_interval(self) -> None:
        collector = FirecrawlAlexandriaCollector()
        with patch.dict(os.environ, {"FIRECRAWL_API_KEY": ""}, clear=False):
            self.assertEqual(collector.fetch({"enabled": True}), [])

        fake_resp = MagicMock()
        fake_resp.status_code = 200
        fake_resp.raise_for_status.return_value = None
        fake_resp.json.return_value = {
            "alexandria": [
                {
                    "data": {
                        "data": [
                            {
                                "id": "ts-101",
                                "job_title": "AI Automation Engineer",
                                "company": "GlobalAI",
                                "final_url": "https://boards.greenhouse.io/globalai/jobs/101",
                                "location": "Remote - Brazil",
                                "remote": True,
                                "min_annual_salary_usd": 60000,
                                "max_annual_salary_usd": 85000,
                                "date_posted": "2026-12-10",
                                "description": "<p>Python, LLM, SQL</p>",
                                "technology_slugs": ["python", "sql"],
                            }
                        ]
                    }
                }
            ]
        }

        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.json"
            cfg = {
                "enabled": True,
                "min_interval_hours": 168,
                "max_queries_per_run": 1,
                "_state_path": str(state_path),
                "queries": [{"title_or": ["AI Automation Engineer"], "remote": True, "country_codes": ["BR"]}],
            }
            with patch.dict(os.environ, {"FIRECRAWL_API_KEY": "fc-test-key", "MONID_API_KEY": ""}, clear=False):
                with patch("src.collectors.firecrawl_alexandria.requests.post", return_value=fake_resp) as mock_post:
                    jobs_first = collector.fetch(cfg)
                    jobs_second = collector.fetch(cfg)

            self.assertEqual(mock_post.call_count, 1)
            self.assertEqual(len(jobs_first), 1)
            self.assertEqual(jobs_first[0].title, "AI Automation Engineer")
            self.assertEqual(jobs_first[0].salary, "USD 60,000–85,000/yr")
            self.assertEqual(jobs_second, [])

    def test_linkedin_tpr_hours_and_days(self) -> None:
        self.assertEqual(_compute_tpr_param(max_age_days=7), "r604800")
        self.assertEqual(_compute_tpr_param(max_age_days=7, max_age_hours=6), "r21600")
        self.assertEqual(_compute_tpr_param(max_age_days=7, max_age_hours=12), "r43200")
        self.assertEqual(_compute_tpr_param(max_age_days=0, max_age_hours=1), "r3600")
        url_6h = _build_linkedin_search_url("AI Engineer", "Brazil", True, max_age_days=7, max_age_hours=6)
        self.assertIn("f_TPR=r21600", url_6h)
        self.assertIn("f_WT=2", url_6h)
        self.assertIn("sortBy=DD", url_6h)
        url_7d = _build_linkedin_search_url("AI Engineer", "Brazil", False, max_age_days=7)
        self.assertIn("f_TPR=r604800", url_7d)
        self.assertNotIn("f_WT=2", url_7d)

    def test_find_hiring_managers_prefers_monid_free_api_and_caches(self) -> None:
        discover_resp = MagicMock()
        discover_resp.status_code = 200
        discover_resp.json.return_value = {
            "endpoints": [
                {
                    "provider": "monid-linkedin",
                    "endpoint": "/people/search",
                    "description": "Free LinkedIn people search",
                    "price": 0,
                }
            ]
        }
        run_resp = MagicMock()
        run_resp.status_code = 200
        run_resp.json.return_value = {
            "results": [
                {
                    "fullName": "Lucas Andrade",
                    "headline": "Engineering Manager",
                    "current_company": "Nubank",
                    "profile_url": "https://www.linkedin.com/in/lucas-andrade",
                    "location": "São Paulo, Brazil",
                }
            ]
        }

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            job = {
                "title": "AI Engineer",
                "company": "Nubank",
                "url": "https://boards.greenhouse.io/nubank/jobs/123",
                "description": "Python, SQL, AI agents.",
            }
            with patch.dict(os.environ, {"MONID_API_KEY": "monid_live_test", "FIRECRAWL_API_KEY": ""}, clear=False):
                with patch("src.hiring_manager_finder.requests.post", side_effect=[discover_resp, run_resp]) as mock_post:
                    first = find_hiring_managers(job, db_path=db_path)
                    second = find_hiring_managers(job, db_path=db_path)

            self.assertEqual(mock_post.call_count, 2)
            self.assertTrue(first["ok"])
            self.assertEqual(first["provider"], "monid_linkedin")
            self.assertFalse(first["cached"])
            self.assertEqual(first["contacts"][0]["name"], "Lucas Andrade")
            self.assertEqual(first["contacts"][0]["linkedin_url"], "https://www.linkedin.com/in/lucas-andrade")
            self.assertTrue(second["ok"])
            self.assertTrue(second["cached"])
            self.assertEqual(second["provider"], "monid_linkedin")


if __name__ == "__main__":
    unittest.main()
