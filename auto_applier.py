"""Playwright auto-applier with persistent sessions, rate limiting, and Human-in-the-Loop review."""

from __future__ import annotations

import json
import logging
import random
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from playwright.sync_api import BrowserContext, Locator, Page, sync_playwright

import config
from ai_engine import AIEngine, ScreeningQuestionInput, load_master_profile
from database import JobDatabase

logger = logging.getLogger(__name__)

# Patterns mapping form field labels/names/placeholders to master_profile.personal_info keys
STANDARD_FIELD_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("first_name", ("first name", "first_name", "fname", "given name")),
    ("last_name", ("last name", "last_name", "lname", "family name", "surname")),
    ("full_name", ("full name", "your name", "candidate name", "name")),
    ("email", ("email", "e-mail")),
    ("phone", ("phone", "mobile", "telephone", "cell")),
    ("linkedin", ("linkedin", "linked in")),
    ("github", ("github", "git hub")),
    ("portfolio", ("portfolio", "website", "personal site", "blog", "url")),
    ("location", ("location", "city", "address", "where are you located")),
]


def _human_delay(
    min_sec: float,
    max_sec: float,
    stop_event: threading.Event | None = None,
) -> bool:
    """Sleep for a randomized duration to mimic human pacing. Returns False if stopped."""
    delay = random.uniform(min_sec, max_sec)
    logger.info("Waiting %.1f seconds before next page load...", delay)
    if stop_event is not None:
        return not stop_event.wait(delay)
    time.sleep(delay)
    return True


def _human_type(locator: Locator, text: str) -> None:
    """Clear an input and type text with randomized keystroke delays."""
    locator.click(timeout=5000)
    locator.fill("")
    delay_ms = random.randint(config.MIN_TYPING_DELAY_MS, config.MAX_TYPING_DELAY_MS)
    locator.press_sequentially(text, delay=delay_ms)


def _extract_label_text(page: Page, element: Locator) -> str:
    """Best-effort extraction of an input's visible label, aria-label, or placeholder."""
    try:
        aria = element.get_attribute("aria-label") or ""
        placeholder = element.get_attribute("placeholder") or ""
        name_attr = element.get_attribute("name") or ""
        el_id = element.get_attribute("id") or ""

        label_text = ""
        if el_id:
            label_loc = page.locator(f'label[for="{el_id}"]').first
            if label_loc.count() > 0:
                label_text = label_loc.inner_text(timeout=1000).strip()

        if not label_text:
            parent_label = element.locator("xpath=ancestor::label[1]")
            if parent_label.count() > 0:
                label_text = parent_label.inner_text(timeout=1000).strip()

        if not label_text:
            container = element.locator(
                "xpath=ancestor::div[contains(@class,'field') or contains(@class,'question') or contains(@class,'form-group')][1]"
            )
            if container.count() > 0:
                lbl = container.locator("label, legend, .label").first
                if lbl.count() > 0:
                    label_text = lbl.inner_text(timeout=1000).strip()

        combined = label_text or aria or placeholder or name_attr or el_id
        return re.sub(r"\s+", " ", combined).strip()
    except Exception:
        return ""


def _match_standard_field(label: str, personal_info: dict[str, Any]) -> str | None:
    """Match a field label to a value in personal_info, or return None."""
    lower = label.lower()
    if not lower:
        return None

    for key, patterns in STANDARD_FIELD_RULES:
        if any(pat in lower for pat in patterns):
            # Avoid matching "company name" or "school name" as candidate full_name
            if key == "full_name" and any(
                bad in lower for bad in ("company", "school", "university", "employer", "file")
            ):
                return None
            val = personal_info.get(key)
            if val:
                return str(val).strip()
    return None


def _should_auto_submit(url: str) -> bool:
    """Check whether auto-submission is enabled globally or via whitelisted domain."""
    if config.AUTO_SUBMIT:
        return True
    hostname = (urlparse(url).hostname or "").lower()
    return any(
        hostname == domain.lower() or hostname.endswith("." + domain.lower())
        for domain in config.AUTO_SUBMIT_WHITELIST
    )


def _click_apply_entry_button(page: Page) -> None:
    """If on a job listing page, click an Apply / Easy Apply button if visible."""
    apply_selectors = [
        'button:has-text("Easy Apply")',
        'button:has-text("Apply Now")',
        'a:has-text("Apply Now")',
        'button:has-text("Apply for this job")',
        'a:has-text("Apply for this job")',
        'button:has-text("Apply")',
        'a:has-text("Apply")',
    ]
    for selector in apply_selectors:
        loc = page.locator(selector).first
        try:
            if loc.count() > 0 and loc.is_visible(timeout=1500):
                loc.click(timeout=5000)
                page.wait_for_timeout(2000)
                return
        except Exception:
            continue


def _upload_resume(page: Page, pdf_path: Path) -> bool:
    """Upload the tailored PDF resume to the first visible/available file input."""
    if not pdf_path.exists():
        logger.warning("Tailored PDF does not exist: %s", pdf_path)
        return False

    file_inputs = page.locator('input[type="file"]')
    count = file_inputs.count()
    for idx in range(count):
        file_input = file_inputs.nth(idx)
        label = _extract_label_text(page, file_input).lower()
        # Skip dedicated cover letter file inputs if a resume input exists
        if "cover" in label and count > 1:
            continue
        try:
            file_input.set_input_files(str(pdf_path))
            logger.info("Uploaded tailored resume PDF: %s", pdf_path.name)
            return True
        except Exception as exc:
            logger.debug("File upload attempt %d failed: %s", idx, exc)
    return False


def _fill_form_fields(
    page: Page,
    *,
    job: dict[str, Any],
    master_profile: dict[str, Any],
    ai_engine: AIEngine,
) -> int:
    """Fill standard profile fields, cover letter, and AI-answered screening questions."""
    personal_info = master_profile.get("personal_info", {})
    tailored_raw = job.get("tailored_data") or "{}"
    try:
        tailored_data = json.loads(tailored_raw)
    except json.JSONDecodeError:
        tailored_data = {}

    cover_paragraphs = tailored_data.get("cover_letter_paragraphs", [])
    cover_letter_text = "\n\n".join(cover_paragraphs) if cover_paragraphs else ""

    filled_count = 0
    unfilled_questions: list[tuple[ScreeningQuestionInput, Locator]] = []

    # 1. Inspect text/email/tel/url/number inputs and textareas
    inputs = page.locator(
        'input[type="text"], input[type="email"], input[type="tel"], '
        'input[type="url"], input[type="number"], input:not([type]), textarea'
    )
    total_inputs = min(inputs.count(), 40)

    for idx in range(total_inputs):
        el = inputs.nth(idx)
        try:
            if not el.is_visible(timeout=500) or not el.is_enabled(timeout=500):
                continue
            current_val = (el.input_value(timeout=500) or "").strip()
            if current_val:
                continue
        except Exception:
            continue

        label = _extract_label_text(page, el)
        tag_name = el.evaluate("node => node.tagName.toLowerCase()")
        input_type = (el.get_attribute("type") or "text").lower()

        if tag_name == "textarea" and "cover letter" in label.lower() and cover_letter_text:
            try:
                _human_type(el, cover_letter_text)
                filled_count += 1
                continue
            except Exception:
                pass

        standard_val = _match_standard_field(label, personal_info)
        if standard_val:
            try:
                _human_type(el, standard_val)
                filled_count += 1
                continue
            except Exception:
                pass

        if label:
            field_id = f"field_{idx}"
            q_type = "textarea" if tag_name == "textarea" else (
                "number" if input_type == "number" else "text"
            )
            unfilled_questions.append(
                (
                    ScreeningQuestionInput(
                        field_id=field_id,
                        question=label,
                        field_type=q_type,
                    ),
                    el,
                )
            )

    # 2. Inspect <select> dropdowns
    selects = page.locator("select")
    total_selects = min(selects.count(), 25)
    for idx in range(total_selects):
        sel = selects.nth(idx)
        try:
            if not sel.is_visible(timeout=500) or not sel.is_enabled(timeout=500):
                continue
            label = _extract_label_text(page, sel)
            options = [
                opt.inner_text(timeout=500).strip()
                for opt in sel.locator("option").all()
            ]
            clean_options = [o for o in options if o and not o.lower().startswith("select")]
            if label and clean_options:
                unfilled_questions.append(
                    (
                        ScreeningQuestionInput(
                            field_id=f"select_{idx}",
                            question=label,
                            field_type="select",
                            options=clean_options[:25],
                        ),
                        sel,
                    )
                )
        except Exception:
            continue

    # 3. Ask Gemini to answer collected custom questions
    if unfilled_questions:
        q_models = [item[0] for item in unfilled_questions]
        locator_map = {item[0].field_id: (item[0], item[1]) for item in unfilled_questions}

        answers = ai_engine.answer_screening_questions(
            company=job["company"],
            title=job["title"],
            description=job.get("description") or "",
            questions=q_models,
        )

        for ans in answers:
            entry = locator_map.get(ans.field_id)
            if not entry or not ans.answer.strip():
                continue
            q_meta, loc = entry
            try:
                if q_meta.field_type == "select":
                    try:
                        loc.select_option(label=ans.answer.strip())
                        filled_count += 1
                    except Exception:
                        # Fallback: partial case-insensitive match on option text
                        matched = next(
                            (
                                opt
                                for opt in q_meta.options
                                if ans.answer.strip().lower() in opt.lower()
                            ),
                            None,
                        )
                        if matched:
                            loc.select_option(label=matched)
                            filled_count += 1
                else:
                    _human_type(loc, ans.answer.strip())
                    filled_count += 1
            except Exception as exc:
                logger.debug("Failed to fill %s (%s): %s", ans.field_id, ans.question, exc)

    return filled_count


def _attempt_submit(page: Page) -> bool:
    """Click a visible Submit button when AUTO_SUBMIT is enabled."""
    submit_selectors = [
        'button[type="submit"]:has-text("Submit")',
        'button:has-text("Submit Application")',
        'button:has-text("Submit")',
        'input[type="submit"]',
    ]
    for selector in submit_selectors:
        btn = page.locator(selector).first
        try:
            if btn.count() > 0 and btn.is_visible(timeout=1500) and btn.is_enabled(timeout=1500):
                btn.click(timeout=5000)
                page.wait_for_timeout(3000)
                return True
        except Exception:
            continue
    return False


def open_login_session(
    start_urls: list[str] | None = None,
    wait_callback: Callable[[], None] | None = None,
    done_event: threading.Event | None = None,
) -> None:
    """
    Launch the persistent Playwright browser profile so the user can manually sign
    into LinkedIn, Indeed, and other boards once and persist cookies safely.
    """
    config.BROWSER_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    urls = start_urls or ["https://www.linkedin.com/login", "https://secure.indeed.com/auth"]

    with sync_playwright() as p:
        context: BrowserContext = p.chromium.launch_persistent_context(
            user_data_dir=str(config.BROWSER_PROFILE_DIR),
            headless=False,
            viewport={"width": 1366, "height": 900},
        )
        if done_event is not None:
            context.on("close", lambda *_a: done_event.set())
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(urls[0], wait_until="domcontentloaded")
            for extra_url in urls[1:]:
                extra_page = context.new_page()
                extra_page.goto(extra_url, wait_until="domcontentloaded")

            if wait_callback is not None:
                wait_callback()
            else:
                input(
                    "\nBrowser opened with persistent profile './browser_profile'.\n"
                    "Log into LinkedIn / Indeed / Glassdoor in the browser window, "
                    "then press Enter here to save sessions and close..."
                )
        finally:
            try:
                context.close()
            except Exception:
                # User already closed the browser window manually; session is still persisted
                pass


def _apply_single_job_on_page(
    page: Page,
    *,
    db: JobDatabase,
    ai_engine: AIEngine,
    master_profile: dict[str, Any],
    job: dict[str, Any],
    review_callback: Callable[[dict[str, Any]], str] | None = None,
) -> tuple[str, bool]:
    """
    Navigate to a single job URL, fill the application form, and handle
    auto-submit or Human-in-the-Loop review. Returns (outcome, should_stop).
    """
    job_id = job["job_id"]
    url = job["url"]
    pdf_path = Path(job.get("tailored_pdf_path") or "")

    try:
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(2000)

        _click_apply_entry_button(page)
        _upload_resume(page, pdf_path)
        filled = _fill_form_fields(
            page,
            job=job,
            master_profile=master_profile,
            ai_engine=ai_engine,
        )
        logger.info("Filled %d form fields for %s.", filled, job["company"])

        if _should_auto_submit(page.url):
            submitted = _attempt_submit(page)
            if submitted:
                db.update_job_status(job_id, "applied")
                logger.info("Auto-submitted application for %s.", job["company"])
                return "applied", False
            db.update_job_status(
                job_id,
                "ready_for_review",
                error_message="Auto-submit enabled, but Submit button was not found.",
            )
            return "ready_for_review", False

        db.update_job_status(job_id, "ready_for_review")
        if review_callback is not None:
            choice = review_callback(job).strip().lower()
        else:
            choice = input(
                f"\n[Human-in-the-Loop] Review form for '{job['title']}' at '{job['company']}'.\n"
                "Click Submit manually in the browser if everything looks accurate.\n"
                "Press Enter if you submitted (marks 'applied'), "
                "'s' to keep 'ready_for_review', or 'f' to mark 'failed': "
            ).strip().lower()

        if choice in ("", "applied"):
            db.update_job_status(job_id, "applied")
            return "applied", False
        if choice in ("f", "failed"):
            db.update_job_status(
                job_id, "failed", error_message="Marked failed during manual review."
            )
            return "failed", False
        if choice == "stop":
            return "ready_for_review", True
        return "ready_for_review", False

    except Exception as exc:
        logger.error("Failed processing %s (%s): %s", job["company"], url, exc)
        db.update_job_status(job_id, "failed", error_message=str(exc))
        return "failed", False


def _run_jobs_batch(
    db: JobDatabase,
    ai_engine: AIEngine,
    jobs: list[dict[str, Any]],
    *,
    review_callback: Callable[[dict[str, Any]], str] | None = None,
    stop_event: threading.Event | None = None,
) -> dict[str, int]:
    """Run Playwright persistent browser session over an explicit list of jobs."""
    stats = {
        "attempted": 0,
        "ready_for_review": 0,
        "applied": 0,
        "failed": 0,
        "skipped_rate_limit": 0,
    }
    if not jobs:
        return stats

    master_profile = load_master_profile()
    config.BROWSER_PROFILE_DIR.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(config.BROWSER_PROFILE_DIR),
            headless=config.HEADLESS_BROWSER,
            viewport={"width": 1366, "height": 900},
        )
        try:
            page = context.pages[0] if context.pages else context.new_page()

            for idx, job in enumerate(jobs):
                if stop_event is not None and stop_event.is_set():
                    logger.info("Stop requested; ending auto-applier batch.")
                    break

                if idx > 0:
                    proceed = _human_delay(
                        config.MIN_PAGE_DELAY_SECONDS,
                        config.MAX_PAGE_DELAY_SECONDS,
                        stop_event=stop_event,
                    )
                    if not proceed:
                        logger.info("Stop requested during delay; ending auto-applier batch.")
                        break

                stats["attempted"] += 1
                logger.info(
                    "Opening [%d/%d] %s — %s (%s)",
                    idx + 1,
                    len(jobs),
                    job["company"],
                    job["title"],
                    job["url"],
                )
                outcome, should_stop = _apply_single_job_on_page(
                    page,
                    db=db,
                    ai_engine=ai_engine,
                    master_profile=master_profile,
                    job=job,
                    review_callback=review_callback,
                )
                stats[outcome] = stats.get(outcome, 0) + 1
                if should_stop:
                    break
        finally:
            try:
                context.close()
            except Exception:
                pass

    return stats


def apply_single_job(
    db: JobDatabase,
    ai_engine: AIEngine,
    job_id: str,
    *,
    review_callback: Callable[[dict[str, Any]], str] | None = None,
    stop_event: threading.Event | None = None,
) -> dict[str, int]:
    """Open and pre-fill a single selected job in Playwright."""
    job = db.get_job(job_id)
    if not job:
        raise ValueError(f"Job not found: {job_id}")
    return _run_jobs_batch(
        db,
        ai_engine,
        [job],
        review_callback=review_callback,
        stop_event=stop_event,
    )


def run_auto_applier(
    db: JobDatabase,
    ai_engine: AIEngine,
    *,
    limit: int | None = None,
    review_callback: Callable[[dict[str, Any]], str] | None = None,
    stop_event: threading.Event | None = None,
) -> dict[str, int]:
    """
    Process 'tailored' jobs using Playwright persistent browser context, respecting
    daily rate limits, randomized delays, and Human-in-the-Loop review defaults.
    """
    already_today = db.count_applications_today()
    remaining_quota = max(0, config.MAX_APPLICATIONS_PER_DAY - already_today)
    if remaining_quota == 0:
        logger.warning(
            "Daily limit reached (%d/%d applications today). Stopping.",
            already_today,
            config.MAX_APPLICATIONS_PER_DAY,
        )
        return {
            "attempted": 0,
            "ready_for_review": 0,
            "applied": 0,
            "failed": 0,
            "skipped_rate_limit": 0,
        }

    effective_limit = min(limit, remaining_quota) if limit else remaining_quota
    jobs = db.get_jobs_by_status("tailored", limit=effective_limit)
    if not jobs:
        logger.info("No 'tailored' jobs queued for application.")
        return {
            "attempted": 0,
            "ready_for_review": 0,
            "applied": 0,
            "failed": 0,
            "skipped_rate_limit": 0,
        }

    return _run_jobs_batch(
        db,
        ai_engine,
        jobs,
        review_callback=review_callback,
        stop_event=stop_event,
    )
