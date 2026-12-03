"""CLI orchestrator for the Job Assistant automation pipeline."""

from __future__ import annotations

import argparse
import logging
import sys
import threading
from typing import Any

import config
from ai_engine import AIEngine, load_master_profile
from auto_applier import open_login_session, run_auto_applier
from database import JobDatabase
from pdf_builder import render_resume_pdf, save_cover_letter
from scraper import fetch_description_from_url, run_scraper


def configure_logging(verbose: bool = False) -> None:
    """Configure clean console logging."""
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%H:%M:%S",
    )


def run_tailor_stage(
    db: JobDatabase,
    ai_engine: AIEngine,
    limit: int | None = None,
    stop_event: threading.Event | None = None,
    job_ids: list[str] | None = None,
    force_tailor: bool = False,
) -> dict[str, int]:
    """Score 'scraped' jobs and generate tailored PDFs & cover letters for high matches."""
    stats = {
        "evaluated": 0,
        "skipped_low_match": 0,
        "tailored_ready": 0,
        "errors": 0,
    }

    if job_ids is not None:
        jobs = [j for jid in job_ids if (j := db.get_job(jid)) is not None]
        if limit is not None and limit > 0:
            jobs = jobs[:limit]
    else:
        jobs = db.get_jobs_by_status("scraped", limit=limit)
    if not jobs:
        logging.info("No 'scraped' jobs waiting for scoring/tailoring.")
        return stats

    master_profile = load_master_profile()

    for idx, job in enumerate(jobs, start=1):
        if stop_event is not None and stop_event.is_set():
            logging.info("Stop requested; ending tailoring stage.")
            break
        stats["evaluated"] += 1
        job_id = job["job_id"]
        company = job["company"]
        title = job["title"]
        location = job.get("location") or ""
        description = job.get("description") or ""
        if len(description) < 120 and job.get("url"):
            fetched = fetch_description_from_url(job["url"])
            if len(fetched) > len(description):
                description = fetched

        logging.info("[%d/%d] Scoring '%s' at '%s'...", idx, len(jobs), title, company)
        try:
            evaluation = ai_engine.score_job(
                company=company,
                title=title,
                location=location,
                description=description,
            )
        except Exception as exc:
            logging.error("Scoring failed for %s (%s): %s", company, title, exc)
            db.update_job_status(job_id, "failed", error_message=f"Scoring error: {exc}")
            stats["errors"] += 1
            continue

        if evaluation.match_score < config.MIN_MATCH_SCORE and not force_tailor:
            reason = evaluation.skip_reason or (
                f"Match score {evaluation.match_score}/10 below threshold {config.MIN_MATCH_SCORE}/10."
            )
            db.update_job_scoring(
                job_id,
                match_score=evaluation.match_score,
                matching_keywords=evaluation.matching_keywords,
                missing_keywords=evaluation.missing_keywords,
                skip_reason=reason,
                status="skipped",
            )
            stats["skipped_low_match"] += 1
            logging.info(
                "  -> Skipped (score %d/10): %s", evaluation.match_score, reason
            )
            continue

        db.update_job_scoring(
            job_id,
            match_score=evaluation.match_score,
            matching_keywords=evaluation.matching_keywords,
            missing_keywords=evaluation.missing_keywords,
            skip_reason=evaluation.skip_reason,
            status="scraped",
        )
        if evaluation.match_score < config.MIN_MATCH_SCORE:
            logging.info(
                "  -> Score %d/10 (below threshold %d/10), tailoring anyway as requested...",
                evaluation.match_score,
                config.MIN_MATCH_SCORE,
            )
        else:
            logging.info(
                "  -> High match (%d/10)! Tailoring resume & cover letter...",
                evaluation.match_score,
            )

        try:
            tailored = ai_engine.tailor_application(
                company=company,
                title=title,
                location=location,
                description=description,
                matching_keywords=evaluation.matching_keywords,
            )
            tailored_dict = tailored.model_dump()

            pdf_path = render_resume_pdf(
                company=company,
                role=title,
                master_profile=master_profile,
                tailored_data=tailored_dict,
            )
            cover_path = save_cover_letter(
                company=company,
                role=title,
                master_profile=master_profile,
                cover_letter_paragraphs=tailored.cover_letter_paragraphs,
            )

            db.update_job_tailored(
                job_id,
                tailored_data=tailored_dict,
                tailored_pdf_path=str(pdf_path),
                cover_letter_path=str(cover_path),
            )
            stats["tailored_ready"] += 1
            logging.info("  -> Generated PDF: %s", pdf_path)
        except Exception as exc:
            logging.error("Tailoring/PDF failed for %s (%s): %s", company, title, exc)
            db.update_job_status(job_id, "failed", error_message=f"Tailor/PDF error: {exc}")
            stats["errors"] += 1

    return stats


def print_summary(stage_results: dict[str, dict[str, Any]], db: JobDatabase) -> None:
    """Print a clean terminal progress summary of this run and overall DB state."""
    print("\n" + "=" * 64)
    print("JOB ASSISTANT PIPELINE SUMMARY")
    print("=" * 64)

    for stage_name, metrics in stage_results.items():
        print(f"\n[{stage_name}]")
        for key, value in metrics.items():
            print(f"  - {key.replace('_', ' ').title()}: {value}")

    counts = db.get_summary_counts()
    print("\n[Database Totals]")
    for status, cnt in counts.items():
        print(f"  - {status}: {cnt}")
    print(f"\nCSV Log Exported: {config.CSV_LOG_PATH}")
    print("=" * 64 + "\n")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Automated Job Discovery, ATS Resume Tailoring, and Playwright Auto-Applier"
    )
    parser.add_argument("--scrape", action="store_true", help="Scrape fresh jobs into jobs.db")
    parser.add_argument(
        "--tailor",
        action="store_true",
        help="Score scraped jobs with Gemini and build tailored PDF resumes",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Open tailored jobs in Playwright and fill application forms",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Run the full pipeline: --scrape -> --tailor -> --apply",
    )
    parser.add_argument(
        "--login",
        action="store_true",
        help="Open persistent browser profile so you can log into job boards manually",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional max number of jobs to process in --tailor or --apply",
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true", help="Enable debug logging"
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    configure_logging(args.verbose)

    if not any([args.scrape, args.tailor, args.apply, args.all, args.login]):
        parse_args(["--help"])
        return 0

    if args.login:
        open_login_session()
        if not any([args.scrape, args.tailor, args.apply, args.all]):
            return 0

    db = JobDatabase()
    stage_results: dict[str, dict[str, Any]] = {}

    run_scrape = args.scrape or args.all
    run_tailor = args.tailor or args.all
    run_apply = args.apply or args.all

    if run_scrape:
        stage_results["Scrape"] = run_scraper(db)

    ai_engine: AIEngine | None = None
    if run_tailor or run_apply:
        try:
            ai_engine = AIEngine()
        except Exception as exc:
            logging.error("Failed to initialize Gemini AI Engine: %s", exc)
            return 1

    if run_tailor and ai_engine is not None:
        stage_results["Tailor"] = run_tailor_stage(db, ai_engine, limit=args.limit)

    if run_apply and ai_engine is not None:
        stage_results["Apply"] = run_auto_applier(db, ai_engine, limit=args.limit)

    print_summary(stage_results, db)
    return 0


if __name__ == "__main__":
    sys.exit(main())
