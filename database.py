"""SQLite persistence and CSV synchronization for job tracking."""

from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import config

VALID_STATUSES = (
    "scraped",
    "skipped",
    "tailored",
    "ready_for_review",
    "applied",
    "failed",
)

CSV_COLUMNS = [
    "job_id",
    "company",
    "title",
    "location",
    "site",
    "match_score",
    "status",
    "tailored_pdf_path",
    "cover_letter_path",
    "url",
    "skip_reason",
    "error_message",
    "timestamp",
]


def utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_job_id(url: str, raw_id: str | None = None) -> str:
    """Create a deterministic job_id from a raw board ID or URL hash."""
    if raw_id and str(raw_id).strip() and str(raw_id).lower() != "nan":
        cleaned = str(raw_id).strip()
        if len(cleaned) <= 64:
            return cleaned
    return hashlib.sha256(url.strip().encode("utf-8")).hexdigest()[:24]


class JobDatabase:
    """Manages SQLite state tracking and automatic CSV log exports."""

    def __init__(
        self,
        db_path: Path | str = config.DB_PATH,
        csv_path: Path | str = config.CSV_LOG_PATH,
    ) -> None:
        self.db_path = Path(db_path)
        self.csv_path = Path(csv_path)
        self.init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def init_db(self) -> None:
        """Create tables and indexes if they do not already exist."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY,
                    url TEXT UNIQUE NOT NULL,
                    site TEXT,
                    company TEXT NOT NULL,
                    title TEXT NOT NULL,
                    location TEXT,
                    description TEXT,
                    match_score INTEGER,
                    matching_keywords TEXT,
                    missing_keywords TEXT,
                    skip_reason TEXT,
                    tailored_data TEXT,
                    tailored_pdf_path TEXT,
                    cover_letter_path TEXT,
                    status TEXT NOT NULL CHECK(
                        status IN ('scraped', 'skipped', 'tailored', 'ready_for_review', 'applied', 'failed')
                    ),
                    error_message TEXT,
                    timestamp TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_url ON jobs(url)")
            conn.commit()

    def job_exists(self, url: str, job_id: str | None = None) -> bool:
        """Check whether a job URL or job_id is already stored."""
        normalized_url = url.strip()
        with self._connect() as conn:
            if job_id:
                row = conn.execute(
                    "SELECT 1 FROM jobs WHERE url = ? OR job_id = ? LIMIT 1",
                    (normalized_url, job_id),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT 1 FROM jobs WHERE url = ? LIMIT 1",
                    (normalized_url,),
                ).fetchone()
            return row is not None

    def insert_job(
        self,
        *,
        url: str,
        company: str,
        title: str,
        description: str,
        site: str = "",
        location: str = "",
        raw_id: str | None = None,
        status: str = "scraped",
        auto_export: bool = True,
    ) -> str | None:
        """Insert a new job listing. Returns job_id if inserted, None if duplicate."""
        if status not in VALID_STATUSES:
            raise ValueError(f"Invalid job status: {status}")

        normalized_url = url.strip()
        if not normalized_url:
            return None

        job_id = make_job_id(normalized_url, raw_id)
        if self.job_exists(normalized_url, job_id):
            return None

        now = utc_now_iso()
        try:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO jobs (
                        job_id, url, site, company, title, location, description,
                        status, timestamp
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        job_id,
                        normalized_url,
                        site.strip(),
                        company.strip(),
                        title.strip(),
                        location.strip(),
                        description.strip(),
                        status,
                        now,
                    ),
                )
                conn.commit()
        except sqlite3.IntegrityError:
            return None

        if auto_export:
            self.export_csv()
        return job_id

    def get_jobs_by_status(
        self,
        statuses: str | list[str] | tuple[str, ...],
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch jobs matching one or more statuses, ordered oldest-first."""
        if isinstance(statuses, str):
            status_list = [statuses]
        else:
            status_list = list(statuses)

        for st in status_list:
            if st not in VALID_STATUSES:
                raise ValueError(f"Invalid job status: {st}")

        placeholders = ", ".join("?" for _ in status_list)
        query = f"SELECT * FROM jobs WHERE status IN ({placeholders}) ORDER BY timestamp ASC"
        params: list[Any] = list(status_list)
        if limit is not None and limit > 0:
            query += " LIMIT ?"
            params.append(limit)

        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
            return [dict(row) for row in rows]

    def get_all_jobs(
        self,
        status_filter: str | None = None,
        search_query: str = "",
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        """Fetch jobs ordered newest-first, optionally filtered by status and search text."""
        clauses: list[str] = []
        params: list[Any] = []
        if status_filter and status_filter != "all":
            if status_filter not in VALID_STATUSES:
                raise ValueError(f"Invalid job status: {status_filter}")
            clauses.append("status = ?")
            params.append(status_filter)

        q = search_query.strip().lower()
        if q:
            clauses.append("(LOWER(company) LIKE ? OR LOWER(title) LIKE ? OR LOWER(location) LIKE ?)")
            like_q = f"%{q}%"
            params.extend([like_q, like_q, like_q])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        query = f"SELECT * FROM jobs {where_sql} ORDER BY timestamp DESC LIMIT ?"
        params.append(limit)

        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
            return [dict(row) for row in rows]

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        """Fetch a single job record by job_id."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            return dict(row) if row else None

    def update_job_scoring(
        self,
        job_id: str,
        *,
        match_score: int,
        matching_keywords: list[str],
        missing_keywords: list[str],
        skip_reason: str | None = None,
        status: str = "scraped",
    ) -> None:
        """Persist Gemini match evaluation results for a job."""
        if status not in VALID_STATUSES:
            raise ValueError(f"Invalid job status: {status}")

        with self._connect() as conn:
            conn.execute(
                """
                UPDATE jobs
                SET match_score = ?,
                    matching_keywords = ?,
                    missing_keywords = ?,
                    skip_reason = ?,
                    status = ?,
                    timestamp = ?
                WHERE job_id = ?
                """,
                (
                    int(match_score),
                    json.dumps(matching_keywords, ensure_ascii=False),
                    json.dumps(missing_keywords, ensure_ascii=False),
                    skip_reason,
                    status,
                    utc_now_iso(),
                    job_id,
                ),
            )
            conn.commit()
        self.export_csv()

    def update_job_tailored(
        self,
        job_id: str,
        *,
        tailored_data: dict[str, Any],
        tailored_pdf_path: str,
        cover_letter_path: str | None = None,
    ) -> None:
        """Store tailored resume/cover letter output and mark job as tailored."""
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE jobs
                SET tailored_data = ?,
                    tailored_pdf_path = ?,
                    cover_letter_path = ?,
                    status = 'tailored',
                    error_message = NULL,
                    timestamp = ?
                WHERE job_id = ?
                """,
                (
                    json.dumps(tailored_data, ensure_ascii=False),
                    tailored_pdf_path,
                    cover_letter_path,
                    utc_now_iso(),
                    job_id,
                ),
            )
            conn.commit()
        self.export_csv()

    def update_job_status(
        self,
        job_id: str,
        status: str,
        error_message: str | None = None,
    ) -> None:
        """Update the lifecycle status of a job and sync applications_log.csv."""
        if status not in VALID_STATUSES:
            raise ValueError(f"Invalid job status: {status}")

        with self._connect() as conn:
            conn.execute(
                """
                UPDATE jobs
                SET status = ?,
                    error_message = ?,
                    timestamp = ?
                WHERE job_id = ?
                """,
                (status, error_message, utc_now_iso(), job_id),
            )
            conn.commit()
        self.export_csv()

    def requeue_failed_jobs(self) -> int:
        """Reset all 'failed' jobs back to 'scraped' and clear error messages."""
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE jobs
                SET status = 'scraped',
                    error_message = NULL,
                    timestamp = ?
                WHERE status = 'failed'
                """,
                (utc_now_iso(),),
            )
            conn.commit()
            updated = int(cur.rowcount or 0)
        if updated:
            self.export_csv()
        return updated

    def count_applications_today(self) -> int:
        """Count jobs processed into ready_for_review or applied today (UTC)."""
        today_prefix = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM jobs
                WHERE status IN ('ready_for_review', 'applied')
                  AND timestamp LIKE ?
                """,
                (f"{today_prefix}%",),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    def get_summary_counts(self) -> dict[str, int]:
        """Return counts grouped by status for CLI reporting."""
        counts = {status: 0 for status in VALID_STATUSES}
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM jobs GROUP BY status"
            ).fetchall()
            for row in rows:
                counts[row["status"]] = int(row["cnt"])
        return counts

    def export_csv(self) -> Path:
        """Export all tracked jobs to applications_log.csv."""
        self.csv_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT {', '.join(CSV_COLUMNS)} FROM jobs ORDER BY timestamp DESC"
            ).fetchall()

        with self.csv_path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
            writer.writeheader()
            for row in rows:
                writer.writerow(dict(row))

        return self.csv_path
