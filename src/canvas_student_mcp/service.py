"""Business logic for read-only student Canvas LMS workflows (MCP-agnostic)."""

import asyncio
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import re
from typing import Any

from canvas_student_mcp.client import CanvasAPIError, CanvasClient
from canvas_student_mcp.course_resolver import CourseResolver
from canvas_student_mcp.formatting import html_to_markdown

_SAFE_FILENAME_RE = re.compile(r"[^a-zA-Z0-9._-]+")


class CanvasService:
    """High-level read-only student queries over CanvasClient and CourseResolver."""

    def __init__(
        self,
        client: CanvasClient,
        resolver: CourseResolver,
        cache_dir: Path | None = None,
        max_file_bytes: int = 25 * 1024 * 1024,
    ) -> None:
        self._client = client
        self._resolver = resolver
        self._cache_dir = cache_dir or (Path.home() / ".cache" / "canvas-student-mcp")
        self._max_file_bytes = max_file_bytes

    async def list_my_courses(self, refresh: bool = False) -> dict[str, Any]:
        """List active Canvas courses with IDs, codes, names, and term labels."""
        courses = await self._resolver.list_courses(force_refresh=refresh)
        return {
            "count": len(courses),
            "courses": [asdict(course) for course in courses],
        }

    async def get_course_syllabus(self, course: str) -> dict[str, Any]:
        """Fetch inline Markdown syllabus, plus up to 25 course files if short/empty."""
        resolved = await self._resolver.resolve(course)
        raw = await self._client.get(
            f"/courses/{resolved.id}",
            params={"include[]": "syllabus_body"},
        )

        syllabus_md = html_to_markdown(raw.get("syllabus_body"))
        candidate_files: list[dict[str, Any]] = []

        if len(syllabus_md) < 300:
            try:
                raw_files = await self._client.get(
                    f"/courses/{resolved.id}/files",
                    params={"per_page": 25},
                )
                if isinstance(raw_files, list):
                    candidate_files = [
                        {
                            "id": str(f.get("id", "")),
                            "display_name": f.get("display_name"),
                            "content_type": f.get("content-type"),
                            "size_bytes": f.get("size"),
                            "updated_at": f.get("updated_at"),
                            "url": f.get("url"),
                        }
                        for f in raw_files
                    ]
            except CanvasAPIError as exc:
                if exc.status_code != 403:
                    raise

        return {
            "course": asdict(resolved),
            "has_syllabus": bool(syllabus_md),
            "syllabus_markdown": (
                syllabus_md or "No inline syllabus posted on Canvas for this course."
            ),
            "candidate_course_files": candidate_files,
        }

    async def format_syllabus_resource(self, course: str) -> str:
        """Render a course syllabus (and any candidate files) as a Markdown document."""
        result = await self.get_course_syllabus(course)
        header = f"# {result['course']['course_code']} — {result['course']['name']}\n\n"
        body = result["syllabus_markdown"]
        candidates = result["candidate_course_files"]
        if candidates:
            file_lines = "\n".join(
                f"- {f['display_name']} (id={f['id']})" for f in candidates
            )
            body += f"\n\n## Candidate Course Files\n{file_lines}"
        return header + body

    async def get_study_briefing(self, days: int = 7) -> dict[str, Any]:
        """Combine upcoming planner items, missing work, and recent announcement titles."""
        if not 1 <= days <= 30:
            raise ValueError("`days` must be between 1 and 30.")

        now = datetime.now(timezone.utc)
        upcoming_end = now + timedelta(days=days)
        announcements_start = now - timedelta(days=days)

        courses = await self._resolver.list_courses()
        course_code_by_id = {c.id: c.course_code for c in courses}
        context_codes = [f"course_{c.id}" for c in courses]

        async def _fetch_announcements() -> list[Any]:
            if not context_codes:
                return []
            return await self._client.get_paginated(
                "/announcements",
                params={
                    "context_codes[]": context_codes,
                    "start_date": announcements_start.isoformat(),
                    "end_date": now.isoformat(),
                },
            )

        raw_planner, raw_missing, raw_announcements = await asyncio.gather(
            self._client.get_paginated(
                "/planner/items",
                params={
                    "start_date": now.isoformat(),
                    "end_date": upcoming_end.isoformat(),
                    "filter": "incomplete_items",
                },
            ),
            self._client.get_paginated("/users/self/missing_submissions"),
            _fetch_announcements(),
        )

        upcoming = [
            {
                "course_id": str(item.get("course_id", "")),
                "course_code": course_code_by_id.get(
                    str(item.get("course_id", "")), item.get("context_name", "")
                ),
                "item_id": str(item.get("plannable_id", "")),
                "type": item.get("plannable_type"),
                "title": (item.get("plannable") or {}).get("title"),
                "due_at": item.get("plannable_date"),
                "points_possible": (item.get("plannable") or {}).get("points_possible"),
                "submitted": bool((item.get("submissions") or {}).get("submitted")),
            }
            for item in raw_planner
        ]

        missing = [
            {
                "course_id": str(item.get("course_id", "")),
                "course_code": course_code_by_id.get(str(item.get("course_id", "")), ""),
                "assignment_id": str(item.get("id", "")),
                "title": item.get("name"),
                "due_at": item.get("due_at"),
                "points_possible": item.get("points_possible"),
            }
            for item in raw_missing
        ]

        announcements = [
            {
                "announcement_id": str(item.get("id", "")),
                "course_code": course_code_by_id.get(
                    str(item.get("context_code", "")).removeprefix("course_"), ""
                ),
                "title": item.get("title"),
                "posted_at": item.get("posted_at"),
                "updated_at": item.get("last_reply_at") or item.get("posted_at"),
            }
            for item in raw_announcements
        ]

        return {
            "window_days": days,
            "generated_at": now.isoformat(),
            "upcoming_count": len(upcoming),
            "missing_count": len(missing),
            "announcements_count": len(announcements),
            "upcoming": upcoming,
            "missing_submissions": missing,
            "recent_announcements": announcements,
        }

    async def get_course_modules(self, course: str) -> dict[str, Any]:
        """List a course's modules and nested items."""
        resolved = await self._resolver.resolve(course)
        raw_modules = await self._client.get_paginated(
            f"/courses/{resolved.id}/modules",
            params={"include[]": "items"},
        )

        modules = [
            {
                "module_id": str(mod.get("id", "")),
                "name": mod.get("name"),
                "position": mod.get("position"),
                "unlock_at": mod.get("unlock_at"),
                "items": [
                    {
                        "item_id": str(item.get("id", "")),
                        "title": item.get("title"),
                        "type": item.get("type"),
                        "content_id": (
                            str(item["content_id"])
                            if item.get("content_id") is not None
                            else None
                        ),
                        "html_url": item.get("html_url"),
                        "external_url": item.get("external_url"),
                    }
                    for item in (mod.get("items") or [])
                ],
            }
            for mod in raw_modules
        ]

        return {
            "course": asdict(resolved),
            "module_count": len(modules),
            "modules": modules,
        }

    async def get_assignment_details(
        self, course: str, assignment_id: str
    ) -> dict[str, Any]:
        """Fetch full uncapped Markdown instructions, rubric, and submission status."""
        resolved = await self._resolver.resolve(course)
        raw = await self._client.get(
            f"/courses/{resolved.id}/assignments/{assignment_id}",
            params={"include[]": "submission"},
        )

        sub = raw.get("submission") or {}
        rubric = [
            {
                "description": criterion.get("description"),
                "points": criterion.get("points"),
                "long_description": html_to_markdown(criterion.get("long_description")),
            }
            for criterion in (raw.get("rubric") or [])
        ]

        return {
            "course": asdict(resolved),
            "assignment_id": str(raw.get("id", assignment_id)),
            "name": raw.get("name"),
            "due_at": raw.get("due_at"),
            "updated_at": raw.get("updated_at"),
            "points_possible": raw.get("points_possible"),
            "submission_types": raw.get("submission_types") or [],
            "description_markdown": html_to_markdown(raw.get("description")),
            "rubric": rubric,
            "my_submission": {
                "workflow_state": sub.get("workflow_state"),
                "submitted_at": sub.get("submitted_at"),
                "score": sub.get("score"),
                "grade": sub.get("grade"),
                "late": bool(sub.get("late")),
                "missing": bool(sub.get("missing")),
            },
        }

    async def get_course_announcements(
        self, course: str, limit: int = 10
    ) -> dict[str, Any]:
        """Fetch full uncapped Markdown announcements for one course (no author PII)."""
        if not 1 <= limit <= 50:
            raise ValueError("`limit` must be between 1 and 50.")

        resolved = await self._resolver.resolve(course)
        raw_announcements = await self._client.get(
            "/announcements",
            params={
                "context_codes[]": [f"course_{resolved.id}"],
                "per_page": limit,
            },
        )

        items = raw_announcements if isinstance(raw_announcements, list) else []
        announcements = [
            {
                "announcement_id": str(item.get("id", "")),
                "title": item.get("title"),
                "posted_at": item.get("posted_at"),
                "updated_at": item.get("last_reply_at") or item.get("posted_at"),
                "message_markdown": html_to_markdown(item.get("message")),
            }
            for item in items[:limit]
        ]

        return {
            "course": asdict(resolved),
            "count": len(announcements),
            "announcements": announcements,
        }

    async def get_my_grades_summary(self, course: str | None = None) -> dict[str, Any]:
        """Fetch overall scores across active courses or per-assignment grades for one course."""
        if course is None:
            raw_courses = await self._client.get_paginated(
                "/courses",
                params={
                    "enrollment_state": "active",
                    "include[]": ["total_scores", "term"],
                },
            )
            summaries = []
            for raw in raw_courses:
                if "id" not in raw or not (raw.get("course_code") or raw.get("name")):
                    continue
                student_enrollment = next(
                    (
                        e
                        for e in (raw.get("enrollments") or [])
                        if e.get("type") == "student"
                    ),
                    {},
                )
                summaries.append(
                    {
                        "course_id": str(raw["id"]),
                        "course_code": str(raw.get("course_code", "")),
                        "name": str(raw.get("name", "")),
                        "term": (raw.get("term") or {}).get("name"),
                        "current_score": student_enrollment.get("computed_current_score"),
                        "current_grade": student_enrollment.get("computed_current_grade"),
                        "final_score": student_enrollment.get("computed_final_score"),
                        "final_grade": student_enrollment.get("computed_final_grade"),
                    }
                )
            return {
                "scope": "all_active_courses",
                "count": len(summaries),
                "courses": summaries,
            }

        resolved = await self._resolver.resolve(course)
        raw_assignments = await self._client.get_paginated(
            f"/courses/{resolved.id}/assignments",
            params={"include[]": "submission"},
        )

        assignments = []
        for item in raw_assignments:
            sub = item.get("submission") or {}
            assignments.append(
                {
                    "assignment_id": str(item.get("id", "")),
                    "name": item.get("name"),
                    "due_at": item.get("due_at"),
                    "points_possible": item.get("points_possible"),
                    "score": sub.get("score"),
                    "grade": sub.get("grade"),
                    "workflow_state": sub.get("workflow_state"),
                    "missing": bool(sub.get("missing")),
                    "late": bool(sub.get("late")),
                }
            )

        return {
            "scope": "course_assignments",
            "course": asdict(resolved),
            "count": len(assignments),
            "assignments": assignments,
        }

    async def list_course_files(
        self, course: str, search: str | None = None
    ) -> dict[str, Any]:
        """List downloadable files in a course with IDs, sizes, and updated_at timestamps."""
        resolved = await self._resolver.resolve(course)
        params: dict[str, Any] = {}
        if search and search.strip():
            params["search_term"] = search.strip()

        try:
            raw_files = await self._client.get_paginated(
                f"/courses/{resolved.id}/files",
                params=params,
            )
        except CanvasAPIError as exc:
            if exc.status_code == 403:
                raise CanvasAPIError(
                    403,
                    f"Files tab is disabled for {resolved.course_code} on Canvas; "
                    "try get_course_modules instead.",
                ) from exc
            raise

        files = [
            {
                "file_id": str(f.get("id", "")),
                "display_name": f.get("display_name"),
                "filename": f.get("filename"),
                "content_type": f.get("content-type"),
                "size_bytes": f.get("size"),
                "updated_at": f.get("updated_at"),
                "url": f.get("url"),
            }
            for f in raw_files
        ]

        return {
            "course": asdict(resolved),
            "count": len(files),
            "files": files,
        }

    async def get_course_page(
        self, course: str, page_url: str | None = None
    ) -> dict[str, Any]:
        """Fetch a course's Front Page (homepage) or a specific Canvas Wiki Page as Markdown."""
        resolved = await self._resolver.resolve(course)
        endpoint = (
            f"/courses/{resolved.id}/front_page"
            if not page_url
            else f"/courses/{resolved.id}/pages/{page_url.strip().lstrip('/')}"
        )

        try:
            raw = await self._client.get(endpoint)
        except CanvasAPIError as exc:
            if exc.status_code == 404 and not page_url:
                raise CanvasAPIError(
                    404,
                    f"{resolved.course_code} does not use a Wiki Front Page; "
                    "try get_course_syllabus, get_course_modules, or list_course_files instead.",
                ) from exc
            raise

        return {
            "course": asdict(resolved),
            "page_url": raw.get("url"),
            "title": raw.get("title"),
            "updated_at": raw.get("updated_at"),
            "body_markdown": html_to_markdown(raw.get("body")),
        }

    async def fetch_canvas_file(self, file_id: str) -> dict[str, Any]:
        """Fetch file metadata by ID, download to local cache, and return local_path + sha256."""
        cleaned_id = file_id.strip()
        if not cleaned_id:
            raise ValueError("`file_id` cannot be empty.")

        meta = await self._client.get(f"/files/{cleaned_id}")
        size_bytes = meta.get("size")
        if isinstance(size_bytes, int) and size_bytes > self._max_file_bytes:
            raise ValueError(
                f"File '{meta.get('display_name')}' ({size_bytes} bytes) exceeds "
                f"limit ({self._max_file_bytes} bytes)."
            )

        download_url = meta.get("url")
        if not download_url:
            raise CanvasAPIError(404, f"No download URL available for file {cleaned_id}.")

        display_name = str(meta.get("display_name") or meta.get("filename") or f"file_{cleaned_id}")
        safe_name = _SAFE_FILENAME_RE.sub("_", display_name).strip("._") or f"file_{cleaned_id}"
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        local_path = self._cache_dir / f"{cleaned_id}_{safe_name}"

        data = await self._client.download_bytes(download_url, max_bytes=self._max_file_bytes)
        local_path.write_bytes(data)
        sha256 = hashlib.sha256(data).hexdigest()

        return {
            "file_id": str(meta.get("id", cleaned_id)),
            "display_name": display_name,
            "content_type": meta.get("content-type"),
            "size_bytes": len(data),
            "updated_at": meta.get("updated_at"),
            "sha256": sha256,
            "local_path": str(local_path),
        }
