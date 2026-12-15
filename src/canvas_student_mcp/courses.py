"""Lazy in-memory course resolver mapping human course codes to Canvas IDs."""

from dataclasses import dataclass

from canvas_student_mcp.client import CanvasClient


@dataclass(frozen=True)
class CourseSummary:
    """Minimal read-only metadata for an active Canvas course."""

    id: str
    course_code: str
    name: str


class CourseResolutionError(Exception):
    """Raised when a course identifier matches zero or multiple active courses."""


class CourseResolver:
    """Resolves Canvas course IDs, exact codes, or substrings using a lazy cache.

    Fetches active courses once on first lookup and keeps them in memory
    for the lifetime of the server process.
    """

    def __init__(self, client: CanvasClient) -> None:
        self._client = client
        self._courses: list[CourseSummary] | None = None

    async def list_courses(self, force_refresh: bool = False) -> list[CourseSummary]:
        """Return active courses, fetching from Canvas only on cache miss or refresh."""
        if self._courses is None or force_refresh:
            raw_courses = await self._client.get_paginated(
                "/courses",
                params={"enrollment_state": "active"},
            )
            self._courses = [
                CourseSummary(
                    id=str(course["id"]),
                    course_code=str(course.get("course_code", "")),
                    name=str(course.get("name", "")),
                )
                for course in raw_courses
                if "id" in course and (course.get("course_code") or course.get("name"))
            ]
        return list(self._courses)

    async def resolve(self, identifier: str) -> CourseSummary:
        """Resolve a Canvas ID, exact course code, or unambiguous substring.

        Matching priority:
        1. Exact course ID (e.g. "345678")
        2. Exact case-insensitive course_code (e.g. "MAT237Y1-Y-20269")
        3. Case-insensitive substring on course_code or name (e.g. "mat237")

        Raises CourseResolutionError if zero or multiple active courses match.
        """
        cleaned = identifier.strip()
        if not cleaned:
            raise CourseResolutionError("Course identifier cannot be empty.")

        courses = await self.list_courses()
        lowered = cleaned.lower()

        for course in courses:
            if course.id == cleaned:
                return course

        for course in courses:
            if course.course_code.lower() == lowered:
                return course

        matches = [
            course
            for course in courses
            if lowered in course.course_code.lower() or lowered in course.name.lower()
        ]

        if len(matches) == 1:
            return matches[0]

        if len(matches) > 1:
            options = ", ".join(f"{c.course_code} (id={c.id})" for c in matches)
            raise CourseResolutionError(
                f"Ambiguous course '{cleaned}': matches {options}. "
                "Please specify a more specific course code or ID."
            )

        available = ", ".join(c.course_code for c in courses) or "none"
        raise CourseResolutionError(
            f"Course '{cleaned}' not found. Active courses: {available}."
        )
