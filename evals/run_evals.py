from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.matcher import JobMatcher
from src.models import Job
from src.resume_tailor import detect_language, generate_tailored_kit


def _check_configs() -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []

    # 1. candidate_profile current_salary_brl == 6000 (ancoragem definida pelo usuário em 16/12/2026)
    cp = json.loads((BASE_DIR / "config" / "candidate_profile.json").read_text(encoding="utf-8"))
    cur_sal = str((cp.get("compensation") or {}).get("current_salary_brl") or "")
    checks.append({
        "id": "C01",
        "suite": "config",
        "desc": "candidate_profile.json current_salary_brl usa ancoragem definida (6000)",
        "passed": cur_sal == "6000",
        "detail": f"current_salary_brl={cur_sal!r} (esperado '6000')",
    })

    # 2. resume_master.json datas sem barra (Mmm YYYY - Mmm YYYY)
    rm = json.loads((BASE_DIR / "config" / "resume_master.json").read_text(encoding="utf-8"))
    bad_dates = []
    for exp in rm.get("experiences", []):
        for key in ("period_pt", "period_en"):
            val = str(exp.get(key) or "")
            if "/" in val:
                bad_dates.append(f"{exp['id']}.{key}={val}")
    checks.append({
        "id": "C02",
        "suite": "config",
        "desc": "resume_master.json usa formato de data ATS sem barra (ex: Oct 2026 - Present)",
        "passed": len(bad_dates) == 0,
        "detail": "OK" if not bad_dates else f"Datas com barra: {bad_dates}",
    })

    # 3. auto_applier.py usa chave correta 'ats_report' (não 'ats_eval')
    ap_src = (BASE_DIR / "src" / "auto_applier.py").read_text(encoding="utf-8")
    has_bad_key = 'kit.get("ats_eval")' in ap_src
    checks.append({
        "id": "C03",
        "suite": "code",
        "desc": "auto_applier.py lê kit['ats_report'] corretamente (sem bug 'ats_eval')",
        "passed": not has_bad_key,
        "detail": "OK" if not has_bad_key else "Bug encontrado: kit.get('ats_eval') em auto_applier.py",
    })

    # 4. server.py sem SyntaxWarning de escape sequence (\s)
    srv_src = (BASE_DIR / "src" / "server.py").read_text(encoding="utf-8")
    has_bad_esc = ".replace(/\\s*\\(Post LinkedIn\\)" in srv_src and ".replace(/\\\\s*\\\\(Post LinkedIn\\\\)" not in srv_src
    checks.append({
        "id": "C04",
        "suite": "code",
        "desc": "server.py sem invalid escape sequence (\\s) no HTML/JS inline",
        "passed": not has_bad_esc,
        "detail": "OK" if not has_bad_esc else "Invalid escape sequence \\s em PANEL_HTML (linha ~883)",
    })

    return checks


def run_evals(golden_path: Path | None = None) -> dict[str, Any]:
    gpath = golden_path or (BASE_DIR / "evals" / "golden_set.jsonl")
    cases = [
        json.loads(line)
        for line in gpath.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

    profile = json.loads((BASE_DIR / "config" / "profile.json").read_text(encoding="utf-8"))
    matcher = JobMatcher(profile=profile, resume_text="")

    results: list[dict[str, Any]] = _check_configs()

    for case in cases:
        cid = case["id"]
        suite = case["suite"]
        desc = case["desc"]
        exp = case["expect"]

        if suite == "matcher":
            jdata = case["job"]
            job = Job(
                external_id=cid,
                source=jdata.get("source", "linkedin"),
                title=jdata["title"],
                company=jdata.get("company", "Co"),
                location=jdata.get("location", ""),
                work_mode=jdata.get("work_mode", "unknown"),
                url=jdata.get("url", "https://example.com"),
                description=jdata.get("description", ""),
                country=jdata.get("country", "Brasil"),
                raw_tags=jdata.get("raw_tags", []),
            )
            res = matcher.score_job(job)
            failures: list[str] = []
            if "excluded" in exp and res.excluded != exp["excluded"]:
                failures.append(f"excluded={res.excluded} (esperado {exp['excluded']}; score={res.total_score}, reason={res.exclude_reason})")
            if "min_score" in exp and (res.excluded or res.total_score < exp["min_score"]):
                failures.append(f"score={res.total_score} < min={exp['min_score']} (excluded={res.excluded})")
            if "max_score" in exp and not res.excluded and res.total_score > exp["max_score"]:
                failures.append(f"score={res.total_score} > max={exp['max_score']}")
            results.append({
                "id": cid,
                "suite": suite,
                "desc": desc,
                "passed": len(failures) == 0,
                "detail": f"score={res.total_score} excluded={res.excluded}" if not failures else "; ".join(failures),
            })

        elif suite == "tailor":
            jdata = case["job"]
            kit = generate_tailored_kit(jdata, run_ats_loop=False)
            ats = kit.get("ats_report") or {}
            html_path = Path(kit["html_path"])
            html_txt = html_path.read_text(encoding="utf-8", errors="ignore")
            m_sum = re.search(r'<p class="summary">(.*?)</p>', html_txt, re.DOTALL)
            sum_low = (m_sum.group(1) if m_sum else "").lower()

            failures = []
            if "lang" in exp and kit.get("lang") != exp["lang"]:
                failures.append(f"lang={kit.get('lang')} != {exp['lang']}")
            if "max_pages" in exp and int(ats.get("pages") or 0) > exp["max_pages"]:
                failures.append(f"pages={ats.get('pages')} > {exp['max_pages']}")
            if "min_ats" in exp and float(ats.get("ats_score") or 0.0) < exp["min_ats"]:
                failures.append(f"ats_score={ats.get('ats_score')} < {exp['min_ats']}")
            for bad_term in exp.get("forbid_summary_terms", []):
                if bad_term.lower() in sum_low:
                    failures.append(f"summary contém termo overqualified '{bad_term}'")
            for req_term in exp.get("require_html_terms", []):
                if req_term not in html_txt:
                    failures.append(f"HTML não contém label padrão '{req_term}'")
            if exp.get("forbid_pt_leaks") and ats.get("pt_leaks"):
                failures.append(f"pt_leaks={ats.get('pt_leaks')}")

            # Cleanup temp _EVAL_ folder
            if "_eval_" in html_path.parent.name.lower():
                shutil.rmtree(html_path.parent, ignore_errors=True)

            results.append({
                "id": cid,
                "suite": suite,
                "desc": desc,
                "passed": len(failures) == 0,
                "detail": (
                    f"ats={ats.get('ats_score')} doc={ats.get('doc_quality_score')} fit={ats.get('job_fit_score')} pages={ats.get('pages')}"
                    if not failures
                    else "; ".join(failures)
                ),
            })

    total = len(results)
    passed = sum(1 for r in results if r["passed"])
    score_pct = round((passed / total) * 100.0, 1) if total else 0.0
    return {
        "total": total,
        "passed": passed,
        "failed": total - passed,
        "pass_rate_pct": score_pct,
        "results": results,
    }


def main() -> None:
    report = run_evals()
    print(f"=== JOB-HUNTER DEEPEVAL SUITE: {report['passed']}/{report['total']} ({report['pass_rate_pct']}%) ===")
    for r in report["results"]:
        icon = "PASS" if r["passed"] else "FAIL"
        print(f"[{icon}] {r['id']} ({r['suite']}): {r['desc']}")
        if not r["passed"]:
            print(f"       -> {r['detail']}")
    if report["failed"] > 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
