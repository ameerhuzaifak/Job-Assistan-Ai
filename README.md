# Job Assistant AI — Job Discovery, ATS Resume Tailor & Playwright Auto-Applier

A desktop-first Python 3.10+ application that discovers jobs across multiple boards, evaluates role fit using the Google Gemini API (`google-genai`) with strict non-fabrication guardrails, generates single-column ATS-optimized PDF resumes and cover letters via Playwright, and pre-fills application forms with persistent browser sessions and Human-in-the-Loop review.

## Key Features

- **Modern Desktop GUI (`gui.py` + `launch_gui.bat`):** Double-click launcher, KPI status dashboard, instant **Search & Build CVs** bar, **`+ Paste Any Job / URL`** importer (for Rozee.pk, Mustakbil, Upwork, or company career pages), live color-coded logs, and built-in settings & CV profile editors.
- **Multi-Board Discovery (`scraper.py`):** Supports LinkedIn, Indeed, Glassdoor, Google Jobs, Bayt, and Remotive, with automatic country inference, blacklist filtering, and SQLite deduplication (`jobs.db` + `applications_log.csv`).
- **Zero-Hallucination Gemini AI Engine (`ai_engine.py`):** Uses `google-genai` Pydantic structured outputs (`gemini-3.5-flash-lite` default) to score job fit (1–10), tailor summaries/skills/bullets strictly from your verified `master_profile.json`, draft 3-paragraph cover letters, and answer screening questions.
- **ATS-Friendly PDF Renderer (`pdf_builder.py` & `templates/resume.html`):** Clean single-column HTML/CSS layout rendered to A4 PDF via headless Chromium.
- **Persistent Playwright Auto-Applier (`auto_applier.py`):** Reuses `./browser_profile` login sessions, enforces daily rate limits and randomized human-like delays, uploads your tailored PDF, and pauses for manual review before submission (`AUTO_SUBMIT = False` by default).

## Project Structure

- `gui.py` & `launch_gui.bat` — Tkinter desktop dashboard and Windows one-click launcher.
- `main.py` — CLI orchestrator (`--scrape`, `--tailor`, `--apply`, `--all`, `--login`).
- `config.py` — Environment configuration, thresholds, and rate-limit guardrails.
- `database.py` — SQLite persistence (`jobs.db`) and `applications_log.csv` sync.
- `scraper.py` — Multi-board job discovery and URL description fetcher.
- `ai_engine.py` — `google-genai` scoring, tailoring, and screening question solver.
- `pdf_builder.py` & `templates/resume.html` — ATS PDF resume & cover letter generator.
- `auto_applier.py` — Persistent-session Playwright form filler with Human-in-the-Loop review.
- `master_profile.example.json` — Template candidate profile (copy to `master_profile.json` or edit inside the GUI).

## Quick Start

1. **Clone the repository and launch the GUI:**
   ```powershell
   git clone https://github.com/<your-username>/job-assistant-ai.git
   cd job-assistant-ai
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   playwright install chromium
   ```
   Or double-click **`launch_gui.bat`** and click **Install Dependencies & Chromium** if prompted.

2. **Configure API Key & Profile:**
   - Copy `.env.example` to `.env` and add your `GEMINI_API_KEY` (or enter it in the **Search & AI Settings** tab in the GUI).
   - Copy `master_profile.example.json` to `master_profile.json` and update it with your factual experience (or edit it directly in the **Master Profile (CV)** tab).

3. **Run:**
   - Double-click **`launch_gui.bat`** for the desktop GUI, or use the CLI:
     ```powershell
     python main.py --login
     python main.py --all --limit 5
     ```

## Privacy & Guardrails

- `.gitignore` excludes `.env`, `master_profile.json`, `user_settings.json`, `jobs.db`, `applications_log.csv`, `browser_profile/`, and `output/` so your API keys, personal CV details, and browser cookies are never committed to GitHub.
- `AUTO_SUBMIT` defaults to `False` so every pre-filled application is reviewed by you before final submission.
