"""ATS-friendly HTML-to-PDF resume renderer using Jinja2 and Playwright."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape
from playwright.sync_api import sync_playwright

import config


def sanitize_filename_part(value: str, max_len: int = 40) -> str:
    """Sanitize a string into a safe cross-platform filename segment."""
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", value.strip())
    cleaned = cleaned.strip("_")
    if not cleaned:
        return "Unknown"
    return cleaned[:max_len].strip("_") or "Unknown"


def build_resume_filename(company: str, role: str, personal_info: dict[str, Any]) -> str:
    """Build `{Company}_{Role}_{FirstName}_{LastName}.pdf` safely."""
    first_name = personal_info.get("first_name") or personal_info.get("full_name", "Candidate").split()[0]
    last_name = personal_info.get("last_name") or (
        personal_info.get("full_name", "").split()[-1]
        if len(personal_info.get("full_name", "").split()) > 1
        else "Resume"
    )
    parts = [
        sanitize_filename_part(company),
        sanitize_filename_part(role),
        sanitize_filename_part(str(first_name), 25),
        sanitize_filename_part(str(last_name), 25),
    ]
    return "_".join(parts) + ".pdf"


def render_resume_html(
    *,
    master_profile: dict[str, Any],
    tailored_data: dict[str, Any],
    templates_dir: Path | str = config.TEMPLATES_DIR,
    template_name: str = "resume.html",
) -> str:
    """Render the single-column ATS resume HTML from master_profile and tailored_data."""
    env = Environment(
        loader=FileSystemLoader(str(templates_dir)),
        autoescape=select_autoescape(["html", "xml"]),
    )
    template = env.get_template(template_name)

    personal_info = master_profile.get("personal_info", {})
    contact_items = [
        personal_info.get("location"),
        personal_info.get("phone"),
        personal_info.get("email"),
        personal_info.get("linkedin"),
        personal_info.get("github"),
        personal_info.get("portfolio"),
    ]
    contact_items = [str(item).strip() for item in contact_items if item and str(item).strip()]

    context = {
        "personal_info": personal_info,
        "contact_items": contact_items,
        "targeted_headline": tailored_data.get("targeted_headline", ""),
        "professional_summary": tailored_data.get("professional_summary", ""),
        "reordered_skills": tailored_data.get("reordered_skills", []),
        "tailored_experience": tailored_data.get("tailored_experience", []),
        "tailored_projects": tailored_data.get("tailored_projects", []),
        "education": master_profile.get("education", []),
        "certifications": master_profile.get("certifications", []),
    }
    return template.render(**context)


def render_resume_pdf(
    *,
    company: str,
    role: str,
    master_profile: dict[str, Any],
    tailored_data: dict[str, Any],
    output_dir: Path | str = config.OUTPUT_RESUMES_DIR,
    templates_dir: Path | str = config.TEMPLATES_DIR,
) -> Path:
    """Render tailored HTML to an A4 PDF via Playwright Chromium."""
    output_path_dir = Path(output_dir)
    output_path_dir.mkdir(parents=True, exist_ok=True)

    personal_info = master_profile.get("personal_info", {})
    filename = build_resume_filename(company, role, personal_info)
    pdf_path = output_path_dir / filename

    html_content = render_resume_html(
        master_profile=master_profile,
        tailored_data=tailored_data,
        templates_dir=templates_dir,
    )

    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True)
        except Exception:
            browser = p.chromium.launch(headless=True, channel="chromium")
        try:
            page = browser.new_page()
            page.set_content(html_content, wait_until="load")
            page.pdf(
                path=str(pdf_path),
                format="A4",
                print_background=True,
                margin={
                    "top": "14mm",
                    "right": "15mm",
                    "bottom": "14mm",
                    "left": "15mm",
                },
            )
        finally:
            browser.close()

    return pdf_path


def save_cover_letter(
    *,
    company: str,
    role: str,
    master_profile: dict[str, Any],
    cover_letter_paragraphs: list[str],
    output_dir: Path | str = config.OUTPUT_COVER_LETTERS_DIR,
) -> Path:
    """Save the 3-paragraph cover letter as a clean UTF-8 text file."""
    output_path_dir = Path(output_dir)
    output_path_dir.mkdir(parents=True, exist_ok=True)

    personal_info = master_profile.get("personal_info", {})
    pdf_name = build_resume_filename(company, role, personal_info)
    txt_name = pdf_name.replace(".pdf", "_CoverLetter.txt")
    txt_path = output_path_dir / txt_name

    full_name = personal_info.get("full_name", "")
    body = "\n\n".join(p.strip() for p in cover_letter_paragraphs if p.strip())
    letter_text = f"Dear Hiring Team at {company},\n\n{body}\n\nSincerely,\n{full_name}\n"

    txt_path.write_text(letter_text, encoding="utf-8")
    return txt_path
