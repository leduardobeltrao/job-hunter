# Job Hunter — Multi-Agent Job Search, ATS Resume Tailor & Assisted Apply

A local-first **3-agent system** built in Python to automate job discovery, calibrate realistic candidate fit (with explicit gap penalties), generate ATS-friendly tailored PDF resumes per job, and assist applications under a strict **human-in-the-loop** model.

## Architecture

```mermaid
flowchart LR
    A[Agent 1: Multi-Source Collector] --> B[Hybrid Matcher + Gap Penalties]
    B --> C[(SQLite CRM: jobs.db)]
    C --> D[Local FastAPI CRM Dashboard]
    D --> E[Agent 2: ATS PDF Resume + LinkedIn DM]
    E --> F[Agent 3: Playwright Pre-Filler · Human-in-the-Loop]
```

### Agent 1 — Daily Job Radar (`src/main.py` & `src/collectors/`)
- Collects from 8+ public/official sources in parallel: **Google Jobs (SerpAPI)**, **Adzuna**, **Greenhouse**, **Lever**, **Ashby**, **SmartRecruiters**, **Vagas.com.br**, **Himalayas**, **Remotive**, and **RemoteOK**.
- Cross-source deduplication & persistent SQLite history (`data/jobs.db`).
- **Calibrated Hybrid Scoring (`src/matcher.py`)**: scores title, skills (with diminishing returns), seniority, and location — while explicitly penalizing missing stack requirements and over-leveled years of experience.
- Scheduled Monday–Friday at 09:00 via Windows Task Scheduler (`scripts/register_schedule.ps1`) with native Windows Toast notifications.

### Agent 2 — ATS Resume Tailor & Outreach Kit (`src/resume_tailor.py`)
- Automatically detects job **language (PT/EN)** and **career track**.
- Reorders skills to surface ATS keywords from the job description, selects the most relevant projects/bullets (strictly grounded in real facts), and renders a clean vector PDF via headless Chrome.
- Generates a tailored LinkedIn recruiter DM and answers to common open-ended ATS form questions.
- Works 100% deterministically offline, with optional LLM polish (`GEMINI_API_KEY` or `OPENAI_API_KEY`).

### Agent 3 — Assisted Application Pre-Filler (`src/applier.py`)
- **Human-in-the-loop by design:** launches a visible Chrome window via Playwright, pre-fills standard contact fields, and attaches the tailored PDF resume — **never auto-submitting**, pausing for human review and final submission.

### Local CRM Dashboard (`src/server.py`)
- FastAPI + vanilla JS dashboard at `http://127.0.0.1:8765` to filter jobs, generate PDFs + DMs in 1 click, paste ad-hoc external jobs, trigger assisted pre-fill, track applications, and flag 5-day follow-ups.

---

## Quickstart

```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt

# 1. Copy example configs and customize with your own profile
copy .env.example .env
copy config\profile.example.json config\profile.json

# 2. Run Agent 1 (Job Radar)
.\.venv\Scripts\python.exe -m src.main

# 3. Launch Local CRM Dashboard (Agents 2 & 3)
.\.venv\Scripts\python.exe -m src.server
```

## Privacy & Security
- Secrets (`.env`), personal resume/profile files, SQLite database (`data/`), and generated PDFs (`output/`) are strictly excluded via `.gitignore`.
