"""Job discovery module powered by python-jobspy."""

from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any

from bs4 import BeautifulSoup
from jobspy import scrape_jobs
import requests

import config
from database import JobDatabase

logger = logging.getLogger(__name__)


def clean_description(raw_text: Any) -> str:
    """Strip HTML tags and normalize whitespace in a job description."""
    if raw_text is None:
        return ""
    text = str(raw_text).strip()
    if not text or text.lower() == "nan":
        return ""

    if "<" in text and ">" in text:
        soup = BeautifulSoup(text, "html.parser")
        text = soup.get_text(separator="\n")

    # Collapse excessive spaces/newlines while keeping paragraph readability
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    cleaned = "\n".join(line for line in lines if line)
    return cleaned.strip()


def _safe_str(val: Any) -> str:
    """Convert DataFrame cell value safely to string."""
    if val is None:
        return ""
    text = str(val).strip()
    return "" if text.lower() in {"nan", "none", "nat"} else text


def is_blacklisted(company: str, title: str, description: str) -> str | None:
    """Return a reason string if a job matches blacklisted companies or keywords."""
    company_lower = company.lower()
    for blocked_company in config.BLACKLISTED_COMPANIES:
        if blocked_company.strip() and blocked_company.lower() in company_lower:
            return f"Blacklisted company: {blocked_company}"

    haystack = f"{title}\n{description}".lower()
    for keyword in config.BLACKLISTED_KEYWORDS:
        if keyword.strip() and keyword.lower() in haystack:
            return f"Blacklisted keyword: {keyword}"

    return None


LOCATION_COUNTRY_HINTS: list[tuple[tuple[str, ...], str]] = [
    (("pakistan", "multan", "lahore", "karachi", "islamabad", "rawalpindi", "faisalabad"), "Pakistan"),
    (("united kingdom", "london", "manchester", "birmingham", "uk"), "UK"),
    (("united arab emirates", "dubai", "abu dhabi", "uae"), "UAE"),
    (("canada", "toronto", "vancouver", "montreal", "ottawa"), "Canada"),
    (("india", "bangalore", "bengaluru", "mumbai", "delhi", "hyderabad", "pune"), "India"),
    (("germany", "berlin", "munich", "hamburg", "frankfurt"), "Germany"),
    (("australia", "sydney", "melbourne", "brisbane"), "Australia"),
]


def fetch_description_from_url(url: str, timeout: int = 12) -> str:
    """Fetch and clean readable job description text from any public job URL."""
    if not url or not url.startswith(("http://", "https://")):
        return ""
    try:
        resp = requests.get(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                )
            },
            timeout=timeout,
        )
        if resp.status_code != 200 or not resp.text:
            return ""
        soup = BeautifulSoup(resp.text, "html.parser")
        for tag in soup(["script", "style", "noscript", "header", "footer", "nav"]):
            tag.decompose()
        # Prefer LinkedIn/common job description containers if present
        container = (
            soup.select_one(".description__text, .show-more-less-html__markup, #jobDescriptionText, main, article")
            or soup.body
            or soup
        )
        text = clean_description(container.get_text(separator="\n"))
        return text[:12000]
    except Exception:
        return ""


def scrape_remotive_jobs(search_term: str, limit: int = 10) -> list[dict[str, str]]:
    """Fetch remote jobs from Remotive's public JSON API."""
    try:
        resp = requests.get(
            "https://remotive.com/api/remote-jobs",
            params={"search": search_term, "limit": limit},
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=12,
        )
        if resp.status_code != 200:
            return []
        data = resp.json()
        results: list[dict[str, str]] = []
        for item in data.get("jobs", [])[:limit]:
            url = _safe_str(item.get("url"))
            title = _safe_str(item.get("title"))
            company = _safe_str(item.get("company_name")) or "Unknown Company"
            location = _safe_str(item.get("candidate_required_location")) or "Remote"
            desc = clean_description(item.get("description"))
            if url and title:
                results.append(
                    {
                        "url": url,
                        "title": title,
                        "company": company,
                        "location": location,
                        "site": "remotive",
                        "raw_id": _safe_str(item.get("id")),
                        "description": desc,
                    }
                )
        return results
    except Exception as exc:
        logger.warning("Remotive scrape failed for '%s': %s", search_term, exc)
        return []


def infer_country_indeed(location: str, default_country: str) -> str:
    """Infer Indeed country parameter from city/country name when applicable."""
    loc_lower = location.lower()
    for keywords, country in LOCATION_COUNTRY_HINTS:
        if any(kw in loc_lower for kw in keywords):
            return country
    return default_country


def run_scraper(
    db: JobDatabase,
    *,
    job_titles: list[str] | None = None,
    locations: list[str] | None = None,
    is_remote: bool | None = None,
    results_wanted: int | None = None,
    hours_old: int | None = None,
    country_indeed: str | None = None,
    stop_event: threading.Event | None = None,
    out_job_ids: list[str] | None = None,
) -> dict[str, int]:
    """
    Fetch fresh jobs via python-jobspy across configured (or overridden) titles
    and locations, filter blacklisted/duplicate entries, and store new jobs in SQLite.
    """
    stats = {
        "queries_run": 0,
        "raw_fetched": 0,
        "filtered_out": 0,
        "duplicates_skipped": 0,
        "saved_new": 0,
    }

    titles_to_search = job_titles if job_titles is not None else config.JOB_TITLES
    locs_to_search = locations if locations is not None else config.LOCATIONS
    remote_flag = is_remote if is_remote is not None else config.IS_REMOTE
    wanted_count = results_wanted if results_wanted is not None else config.RESULTS_WANTED
    hours_window = hours_old if hours_old is not None else config.HOURS_OLD
    base_country = country_indeed or config.COUNTRY_INDEED

    for title in titles_to_search:
        for location in locs_to_search:
            if stop_event is not None and stop_event.is_set():
                logger.info("Stop requested; ending scrape.")
                db.export_csv()
                return stats

            resolved_country = infer_country_indeed(location, base_country)
            configured_sites = list(config.JOB_SITES)
            include_remotive = "remotive" in configured_sites
            sites_to_use = [s for s in configured_sites if s != "remotive"]

            # ZipRecruiter only supports USA/Canada and causes 307/403 errors elsewhere
            if resolved_country.lower() not in {"usa", "us", "canada"}:
                sites_to_use = [s for s in sites_to_use if s != "zip_recruiter"]
            if resolved_country.lower() == "pakistan":
                sites_to_use = [s for s in sites_to_use if s != "glassdoor"]
            if not sites_to_use and not include_remotive:
                sites_to_use = ["linkedin", "indeed", "google", "bayt"]

            stats["queries_run"] += 1
            logger.info(
                "Scraping jobs for title='%s', location='%s', country='%s', hours=%d, sites=%s",
                title,
                location,
                resolved_country,
                hours_window,
                sites_to_use + (["remotive"] if include_remotive else []),
            )

            df = None
            if sites_to_use:
                try:
                    df = scrape_jobs(
                        site_name=sites_to_use,
                        search_term=title,
                        location=location,
                        results_wanted=wanted_count,
                        hours_old=hours_window,
                        is_remote=remote_flag,
                        country_indeed=resolved_country,
                        linkedin_fetch_description=False,
                    )
                except Exception as exc:
                    logger.warning(
                        "Multi-site scrape error for '%s' in '%s': %s. Retrying per-site...",
                        title,
                        location,
                        exc,
                    )
                    import pandas as pd

                    frames = []
                    for single_site in sites_to_use:
                        try:
                            sub_df = scrape_jobs(
                                site_name=[single_site],
                                search_term=title,
                                location=location,
                                results_wanted=wanted_count,
                                hours_old=hours_window,
                                is_remote=remote_flag,
                                country_indeed=resolved_country,
                                linkedin_fetch_description=False,
                            )
                            if sub_df is not None and not sub_df.empty:
                                frames.append(sub_df)
                        except Exception as sub_exc:
                            logger.warning("Site '%s' failed: %s", single_site, sub_exc)
                    if frames:
                        df = pd.concat(frames, ignore_index=True)

            normalized_rows: list[dict[str, str]] = []
            if df is not None and not df.empty:
                for _, row in df.iterrows():
                    job_url = _safe_str(row.get("job_url_direct")) or _safe_str(row.get("job_url"))
                    company = _safe_str(row.get("company")) or "Unknown Company"
                    job_title = _safe_str(row.get("title")) or title
                    job_location = _safe_str(row.get("location")) or location
                    site = _safe_str(row.get("site"))
                    raw_id = _safe_str(row.get("id"))
                    description = clean_description(row.get("description"))
                    normalized_rows.append(
                        {
                            "url": job_url,
                            "company": company,
                            "title": job_title,
                            "location": job_location,
                            "site": site,
                            "raw_id": raw_id,
                            "description": description,
                        }
                    )

            if include_remotive and (remote_flag or "remote" in location.lower()):
                normalized_rows.extend(scrape_remotive_jobs(title, limit=wanted_count))

            if not normalized_rows:
                logger.info("No listings returned for '%s' in '%s'.", title, location)
                continue

            stats["raw_fetched"] += len(normalized_rows)

            for item in normalized_rows:
                job_url = item["url"]
                company = item["company"]
                job_title = item["title"]
                job_location = item["location"]
                site = item["site"]
                raw_id = item["raw_id"]
                description = item["description"]

                if not job_url:
                    stats["filtered_out"] += 1
                    continue

                if len(description) < 40:
                    fetched_desc = fetch_description_from_url(job_url)
                    if len(fetched_desc) >= 40:
                        description = fetched_desc
                    else:
                        description = (
                            f"Job Title: {job_title}\n"
                            f"Company: {company}\n"
                            f"Location: {job_location}\n"
                            f"Source: {site}\n"
                            f"URL: {job_url}"
                        )

                blacklist_reason = is_blacklisted(company, job_title, description)
                if blacklist_reason:
                    logger.debug(
                        "Filtered out '%s' at '%s' (%s)",
                        job_title,
                        company,
                        blacklist_reason,
                    )
                    stats["filtered_out"] += 1
                    continue

                inserted_id = db.insert_job(
                    url=job_url,
                    company=company,
                    title=job_title,
                    description=description,
                    site=site,
                    location=job_location,
                    raw_id=raw_id,
                    status="scraped",
                    auto_export=False,
                )
                if inserted_id:
                    stats["saved_new"] += 1
                    if out_job_ids is not None:
                        out_job_ids.append(inserted_id)
                else:
                    stats["duplicates_skipped"] += 1

            time.sleep(2)

    db.export_csv()
    return stats
