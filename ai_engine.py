"""Gemini AI engine using google-genai and Pydantic structured outputs."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

import config

logger = logging.getLogger(__name__)

# Exact Runtime System Prompt enforcing zero hallucination and ATS optimization
SYSTEM_PROMPT = """You are an expert technical recruiter, ATS optimization specialist, and career strategist. Your job is to evaluate job descriptions against a candidate's verified Master Profile and generate tailored application materials.

### STRICT NON-FABRICATION RULES (CRITICAL)
1. **Zero Hallucination:** You must ONLY use facts, companies, job titles, dates, degrees, tools, skills, and metrics explicitly present in the provided `master_profile.json`.
2. **No Invented Experience:** Never claim the candidate has experience with a required tool, certification, or industry if it is not in `master_profile.json`. If a job requires a skill the candidate lacks, omit it from the resume and note it in `missing_keywords`.
3. **Truthful Reframing Only:** You may reorder bullet points, emphasize relevant projects, adjust phrasing to mirror the exact terminology/keywords used in the Job Description (ATS alignment), and highlight transferable skills—provided every underlying claim remains 100% factual.

### TASK INSTRUCTIONS
Given `master_profile.json` and a `job_description`:

1. **Match Evaluation:**
   - Score the candidate's fit from 1 to 10 based on core requirements, seniority, and skill overlap.
   - Extract the top 10 ATS keywords from the Job Description and classify which ones the candidate possesses vs. lacks.

2. **Resume Tailoring (ATS-Optimized):**
   - **Targeted Headline:** Align with the target job title (e.g., if the candidate held a closely related role, keep their actual historical job titles unchanged, but tailor the resume header/summary).
   - **Professional Summary (3-4 lines):** Hook the recruiter by connecting the candidate's strongest verified achievements directly to the company's core needs.
   - **Skills Section:** Reorder and group the candidate's existing skills so the exact keywords from the Job Description appear first.
   - **Experience & Projects:** Select the top 3-4 most relevant bullet points per role. Rewrite them using strong action verbs and exact JD phrasing while keeping all numbers, metrics, and facts intact.

3. **Screening Questions (When Provided):**
   - Answer concisely (1-3 sentences for open-ended questions; exact values for numeric/yes-no questions).
   - Base every answer strictly on `master_profile.json`. If a question asks about a skill not in the profile, frame the answer honestly around adjacent experience and rapid learning ability.

4. **Output Format:**
   - Return ONLY valid JSON matching the requested schema. Do not include markdown fences or conversational text."""


# ==============================================================================
# PYDANTIC STRUCTURED OUTPUT SCHEMAS
# ==============================================================================


class JobMatchEvaluation(BaseModel):
    """Structured output for scoring job fit against master_profile.json."""

    match_score: int = Field(
        ..., ge=1, le=10, description="Overall candidate fit score from 1 to 10."
    )
    matching_keywords: list[str] = Field(
        default_factory=list,
        description="Top ATS keywords from the JD that are verified in master_profile.json.",
    )
    missing_keywords: list[str] = Field(
        default_factory=list,
        description="Top ATS keywords from the JD not present in master_profile.json.",
    )
    skip_reason: str | None = Field(
        default=None,
        description="Concise explanation if match_score is below threshold; otherwise null or brief fit summary.",
    )


class TailoredExperienceEntry(BaseModel):
    """A factual work experience entry with tailored, ATS-aligned bullet points."""

    company: str
    title: str
    location: str
    start_date: str
    end_date: str
    bullets: list[str] = Field(
        ...,
        min_length=1,
        max_length=5,
        description="Top 3-4 most relevant factual bullet points aligned to JD phrasing.",
    )


class TailoredProjectEntry(BaseModel):
    """A factual project entry with tailored bullet points."""

    name: str
    role: str
    tech_stack: list[str] = Field(default_factory=list)
    url: str = ""
    bullets: list[str] = Field(default_factory=list)


class TailoredApplication(BaseModel):
    """Tailored ATS resume content and 3-paragraph cover letter."""

    targeted_headline: str = Field(
        ..., description="Targeted resume headline aligned with the target role."
    )
    professional_summary: str = Field(
        ..., description="3-4 line summary connecting verified achievements to company needs."
    )
    reordered_skills: list[str] = Field(
        ...,
        description="Existing skills from master_profile.json reordered so JD keywords appear first.",
    )
    tailored_experience: list[TailoredExperienceEntry]
    tailored_projects: list[TailoredProjectEntry] = Field(default_factory=list)
    cover_letter_paragraphs: list[str] = Field(
        ...,
        min_length=3,
        max_length=3,
        description="Exactly 3 concise, factual cover letter paragraphs.",
    )


class ScreeningQuestionInput(BaseModel):
    """Represents a single form question scraped from an application page."""

    field_id: str
    question: str
    field_type: str = "text"
    options: list[str] = Field(default_factory=list)


class ScreeningAnswer(BaseModel):
    """Grounded answer for a single screening question."""

    field_id: str
    question: str
    answer: str


class ScreeningAnswersResponse(BaseModel):
    """Collection of answers for a batch of screening questions."""

    answers: list[ScreeningAnswer]


def load_master_profile(
    profile_path: Path | str = config.MASTER_PROFILE_PATH,
) -> dict[str, Any]:
    """Load master_profile.json, seeding from master_profile.example.json on a fresh clone."""
    path = Path(profile_path)
    if not path.exists():
        example_path = path.with_name("master_profile.example.json")
        if example_path.exists():
            path.write_text(example_path.read_text(encoding="utf-8"), encoding="utf-8")
        else:
            raise FileNotFoundError(f"Master profile not found at {path}")
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


class AIEngine:
    """Wrapper around google-genai for scoring, tailoring, and answering form questions."""

    def __init__(
        self,
        api_key: str | None = None,
        model_name: str | None = None,
        profile_path: Path | str = config.MASTER_PROFILE_PATH,
    ) -> None:
        resolved_key = (api_key if api_key is not None else config.GEMINI_API_KEY).strip()
        if not resolved_key:
            raise ValueError(
                "GEMINI_API_KEY is missing. Set it in your .env file before running AI tasks."
            )
        self.model_name = (model_name or config.GEMINI_MODEL).strip()
        self.client = genai.Client(api_key=resolved_key)
        self.profile = load_master_profile(profile_path)
        self._profile_json = json.dumps(self.profile, indent=2, ensure_ascii=False)

    def _generate_structured(self, prompt: str, schema: type[BaseModel]) -> BaseModel:
        """Invoke Gemini with the strict system prompt and Pydantic response schema."""
        gen_config = types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            response_mime_type="application/json",
            response_schema=schema,
            temperature=0.2,
        )
        try:
            response = self.client.models.generate_content(
                model=self.model_name,
                contents=prompt,
                config=gen_config,
            )
        except Exception as exc:
            err_str = str(exc)
            fallback_model = "gemini-3.5-flash-lite"
            if "404" in err_str and "NOT_FOUND" in err_str and self.model_name != fallback_model:
                logger.warning(
                    "Model '%s' returned 404 NOT_FOUND. Switching automatically to '%s'.",
                    self.model_name,
                    fallback_model,
                )
                self.model_name = fallback_model
                response = self.client.models.generate_content(
                    model=self.model_name,
                    contents=prompt,
                    config=gen_config,
                )
            else:
                raise

        if getattr(response, "parsed", None) is not None:
            parsed = response.parsed
            if isinstance(parsed, schema):
                return parsed
            return schema.model_validate(parsed)

        if not response.text:
            raise RuntimeError("Gemini returned an empty response.")
        return schema.model_validate_json(response.text)

    def score_job(
        self,
        *,
        company: str,
        title: str,
        location: str,
        description: str,
    ) -> JobMatchEvaluation:
        """Evaluate candidate fit (1-10) and extract matching/missing ATS keywords."""
        prompt = f"""Evaluate this job description against the candidate's verified Master Profile.

### CANDIDATE MASTER PROFILE (`master_profile.json`)
{self._profile_json}

### TARGET JOB
Company: {company}
Role Title: {title}
Location: {location}

### JOB DESCRIPTION
{description}

Return the structured match evaluation JSON."""
        return self._generate_structured(prompt, JobMatchEvaluation)  # type: ignore[return-value]

    def tailor_application(
        self,
        *,
        company: str,
        title: str,
        location: str,
        description: str,
        matching_keywords: list[str] | None = None,
    ) -> TailoredApplication:
        """Generate ATS-tailored resume sections and a 3-paragraph cover letter."""
        keywords_note = (
            f"Prioritize these verified matching keywords: {', '.join(matching_keywords)}"
            if matching_keywords
            else ""
        )
        prompt = f"""Tailor the candidate's resume and write a concise 3-paragraph cover letter for this job.
Strictly obey all NON-FABRICATION rules: keep company names, job titles, employment dates, degrees, certifications, and metrics 100% faithful to `master_profile.json`.
{keywords_note}

### CANDIDATE MASTER PROFILE (`master_profile.json`)
{self._profile_json}

### TARGET JOB
Company: {company}
Role Title: {title}
Location: {location}

### JOB DESCRIPTION
{description}

Return the structured tailored application JSON."""
        return self._generate_structured(prompt, TailoredApplication)  # type: ignore[return-value]

    def answer_screening_questions(
        self,
        *,
        company: str,
        title: str,
        description: str,
        questions: list[ScreeningQuestionInput],
    ) -> list[ScreeningAnswer]:
        """Answer custom application form questions grounded strictly in master_profile.json."""
        if not questions:
            return []

        questions_json = json.dumps(
            [q.model_dump() for q in questions], indent=2, ensure_ascii=False
        )
        prompt = f"""Answer the following job application screening questions accurately and concisely based strictly on `master_profile.json`.
For `select` or `radio` fields with `options`, your `answer` MUST exactly match one of the provided options whenever a suitable option exists.
For numeric questions (e.g. years of experience, salary), provide the exact number or concise numeric string grounded in the profile.
For open-ended questions, keep answers to 1-3 clear, factual sentences.

### CANDIDATE MASTER PROFILE (`master_profile.json`)
{self._profile_json}

### TARGET JOB
Company: {company}
Role Title: {title}

### JOB DESCRIPTION EXCERPT
{description[:4000]}

### SCREENING QUESTIONS
{questions_json}

Return the structured answers JSON."""
        result: ScreeningAnswersResponse = self._generate_structured(
            prompt, ScreeningAnswersResponse
        )  # type: ignore[assignment]
        return result.answers
