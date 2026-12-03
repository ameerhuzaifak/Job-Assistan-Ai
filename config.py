"""Configuration settings for the Job Assistant automation pipeline."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

# Base project directory
BASE_DIR = Path(__file__).resolve().parent


def _load_env_fallback(env_path: Path) -> None:
    """Minimal .env loader used if python-dotenv is not installed yet."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


try:
    from dotenv import load_dotenv

    load_dotenv(BASE_DIR / ".env")
except ImportError:
    _load_env_fallback(BASE_DIR / ".env")


def _parse_bool(value: str | None, default: bool = False) -> bool:
    """Parse an environment variable string into a boolean."""
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


# ==============================================================================
# API & AI MODEL CONFIGURATION
# ==============================================================================
GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()

# ==============================================================================
# FILE & DIRECTORY PATHS
# ==============================================================================
DB_PATH: Path = BASE_DIR / "jobs.db"
CSV_LOG_PATH: Path = BASE_DIR / "applications_log.csv"
MASTER_PROFILE_PATH: Path = BASE_DIR / "master_profile.json"
USER_SETTINGS_PATH: Path = BASE_DIR / "user_settings.json"
TEMPLATES_DIR: Path = BASE_DIR / "templates"
RESUME_TEMPLATE_PATH: Path = TEMPLATES_DIR / "resume.html"
OUTPUT_DIR: Path = BASE_DIR / "output"
OUTPUT_RESUMES_DIR: Path = OUTPUT_DIR / "resumes"
OUTPUT_COVER_LETTERS_DIR: Path = OUTPUT_DIR / "cover_letters"
BROWSER_PROFILE_DIR: Path = BASE_DIR / "browser_profile"

# ==============================================================================
# JOB SCRAPING PARAMETERS (python-jobspy)
# ==============================================================================
# Supported sites: "linkedin", "indeed", "glassdoor", "google", "zip_recruiter"
JOB_SITES: list[str] = ["linkedin", "indeed", "glassdoor", "google"]

JOB_TITLES: list[str] = [
    "Software Engineer",
    "Backend Engineer",
    "Python Developer",
    "AI Engineer",
]

LOCATIONS: list[str] = [
    "San Francisco, CA",
    "New York, NY",
    "Remote",
]

IS_REMOTE: bool = True
RESULTS_WANTED: int = 20  # Per title/location query
HOURS_OLD: int = 24       # Only fetch jobs posted in the last N hours
COUNTRY_INDEED: str = "USA"

# Filters applied right after scraping
BLACKLISTED_COMPANIES: list[str] = [
    # "Example Staffing Agency",
]
BLACKLISTED_KEYWORDS: list[str] = [
    "unpaid",
    "commission only",
    "security clearance required",
    "ts/sci",
]

# ==============================================================================
# MATCHING & TAILORING THRESHOLDS
# ==============================================================================
MIN_MATCH_SCORE: int = int(os.getenv("MIN_MATCH_SCORE", "7"))  # Scale: 1 to 10

# ==============================================================================
# PLAYWRIGHT AUTO-APPLIER GUARDRAILS
# ==============================================================================
# Keep False for Human-in-the-Loop review before clicking final Submit
AUTO_SUBMIT: bool = _parse_bool(os.getenv("AUTO_SUBMIT"), default=False)

# Optional domain whitelist when AUTO_SUBMIT is False (e.g. ["boards.greenhouse.io", "jobs.lever.co"])
AUTO_SUBMIT_WHITELIST: list[str] = []

# Anti-bot rate limiting & human-like pacing
MAX_APPLICATIONS_PER_DAY: int = 20  # Recommended: 15-25 targeted jobs/day
MIN_PAGE_DELAY_SECONDS: float = 15.0
MAX_PAGE_DELAY_SECONDS: float = 45.0
MIN_TYPING_DELAY_MS: int = 35
MAX_TYPING_DELAY_MS: int = 110
HEADLESS_BROWSER: bool = False  # Keep False so you can log in and review forms visually


def reload_settings() -> None:
    """Reload .env and optional user_settings.json overrides into module globals."""
    global GEMINI_API_KEY, GEMINI_MODEL, JOB_SITES, JOB_TITLES, LOCATIONS
    global IS_REMOTE, RESULTS_WANTED, HOURS_OLD, BLACKLISTED_COMPANIES
    global BLACKLISTED_KEYWORDS, MIN_MATCH_SCORE, AUTO_SUBMIT
    global AUTO_SUBMIT_WHITELIST, MAX_APPLICATIONS_PER_DAY

    env_path = BASE_DIR / ".env"
    try:
        from dotenv import load_dotenv

        load_dotenv(env_path, override=True)
    except ImportError:
        if env_path.exists():
            for raw_line in env_path.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                os.environ[key.strip()] = value.strip().strip('"').strip("'")

    GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
    GEMINI_MODEL = os.getenv("GEMINI_MODEL", GEMINI_MODEL).strip()
    if "AUTO_SUBMIT" in os.environ:
        AUTO_SUBMIT = _parse_bool(os.environ.get("AUTO_SUBMIT"), default=False)
    if "MIN_MATCH_SCORE" in os.environ:
        try:
            MIN_MATCH_SCORE = int(os.environ["MIN_MATCH_SCORE"])
        except ValueError:
            pass

    if USER_SETTINGS_PATH.exists():
        try:
            data: dict[str, Any] = json.loads(
                USER_SETTINGS_PATH.read_text(encoding="utf-8")
            )
            if "job_sites" in data:
                JOB_SITES = [str(x).strip() for x in data["job_sites"] if str(x).strip()]
            if "job_titles" in data:
                JOB_TITLES = [str(x).strip() for x in data["job_titles"] if str(x).strip()]
            if "locations" in data:
                LOCATIONS = [str(x).strip() for x in data["locations"] if str(x).strip()]
            if "is_remote" in data:
                IS_REMOTE = bool(data["is_remote"])
            if "results_wanted" in data:
                RESULTS_WANTED = int(data["results_wanted"])
            if "hours_old" in data:
                HOURS_OLD = int(data["hours_old"])
            if "country_indeed" in data and str(data["country_indeed"]).strip():
                globals()["COUNTRY_INDEED"] = str(data["country_indeed"]).strip()
            if "blacklisted_companies" in data:
                BLACKLISTED_COMPANIES = [
                    str(x).strip() for x in data["blacklisted_companies"] if str(x).strip()
                ]
            if "blacklisted_keywords" in data:
                BLACKLISTED_KEYWORDS = [
                    str(x).strip() for x in data["blacklisted_keywords"] if str(x).strip()
                ]
            if "min_match_score" in data:
                MIN_MATCH_SCORE = int(data["min_match_score"])
            if "auto_submit" in data:
                AUTO_SUBMIT = bool(data["auto_submit"])
            if "auto_submit_whitelist" in data:
                AUTO_SUBMIT_WHITELIST = [
                    str(x).strip() for x in data["auto_submit_whitelist"] if str(x).strip()
                ]
            if "max_applications_per_day" in data:
                MAX_APPLICATIONS_PER_DAY = int(data["max_applications_per_day"])
        except Exception:
            pass


reload_settings()
