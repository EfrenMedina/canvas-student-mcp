"""Lazy in-memory course resolver mapping human course codes to Canvas IDs."""

from dataclasses import dataclass
import re

from canvas_student_mcp.client import CanvasClient

# Matches leading department + 3-4 digit course number (e.g. "CSC111H1-S-20261" -> ("csc", "111")).
# Intentionally ignores trailing campus/credit/term suffixes like "H1", "Y1", or "20269".
_COURSE_CODE_RE = re.compile(r"^([a-zA-Z]{2,5})\s*[-_]?\s*(\d{3,4})")


def _parse_code_parts(course_code: str) -> tuple[str, str] | None:
    """Extract lowercase (department, course_number) from a course code, or None."""
    match = _COURSE_CODE_RE.match(course_code.strip())
    if not match:
        return None
    return match.group(1).lower(), match.group(2)


@dataclass(frozen=True)
class CourseSummary:
    """Minimal read-only metadata for an active Canvas course."""

    id: str
    course_code: str
    name: str
    term: str | None = None


class CourseResolutionError(Exception):
    """Raised when a course identifier matches zero or multiple active courses."""


class CourseResolver:
    """Resolves Canvas course IDs, exact codes, or course numbers using a lazy cache.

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
                params={"enrollment_state": "active", "include[]": "term"},
            )
            self._courses = [
                CourseSummary(
                    id=str(course["id"]),
                    course_code=str(course.get("course_code", "")),
                    name=str(course.get("name", "")),
                    term=(course.get("term") or {}).get("name"),
                )
                for course in raw_courses
                if "id" in course and (course.get("course_code") or course.get("name"))
            ]
        return list(self._courses)

    async def resolve(self, identifier: str) -> CourseSummary:
        """Resolve a Canvas ID, course code, course number, or course name.

        Matching priority:
        1. Exact Canvas ID (e.g. "101")
        2. Exact full course_code (e.g. "MAT237Y1-Y-20269")
        3. Exact dept + course number (e.g. "mat237" or "MAT 237")
        4. Exact course number only (e.g. "237", "111") — ignores trailing H1/Y1/term digits
        5. Exact department (e.g. "MAT") or course name substring (e.g. "multivariable")

        Raises CourseResolutionError if zero or multiple active courses match.
        """
        cleaned = identifier.strip()
        if not cleaned:
            raise CourseResolutionError("Course identifier cannot be empty.")

        courses = await self.list_courses()
        lowered = cleaned.lower()
        normalized_query = re.sub(r"[\s_-]+", "", lowered)

        # 1. Exact Canvas ID
        for course in courses:
            if course.id == cleaned:
                return course

        # 2. Exact full course_code
        for course in courses:
            if course.course_code.lower() == lowered:
                return course

        # 3. Exact dept + course number (e.g. "mat237" / "MAT 237")
        short_code_matches = [
            course
            for course in courses
            if (parts := _parse_code_parts(course.course_code)) is not None
            and f"{parts[0]}{parts[1]}" == normalized_query
        ]
        if short_code_matches:
            return self._pick_unique(cleaned, short_code_matches)

        # 4. Exact course number (e.g. "237", "111") — never matches trailing H1/Y1/term digits
        if cleaned.isdigit():
            number_matches = [
                course
                for course in courses
                if (parts := _parse_code_parts(course.course_code)) is not None
                and parts[1] == cleaned
            ]
            if number_matches:
                return self._pick_unique(cleaned, number_matches)

        # 5. Exact department code or course name substring
        fallback_matches = [
            course
            for course in courses
            if (
                (parts := _parse_code_parts(course.course_code)) is not None
                and parts[0] == lowered
            )
            or lowered in course.name.lower()
        ]
        if fallback_matches:
            return self._pick_unique(cleaned, fallback_matches)

        available = ", ".join(c.course_code for c in courses) or "none"
        raise CourseResolutionError(
            f"Course '{cleaned}' not found. Active courses: {available}."
        )

    @staticmethod
    def _pick_unique(query: str, matches: list[CourseSummary]) -> CourseSummary:
        if len(matches) == 1:
            return matches[0]
        options = ", ".join(f"{c.course_code} (id={c.id})" for c in matches)
        raise CourseResolutionError(
            f"Ambiguous course '{query}': matches {options}. "
            "Please specify a more specific course code or ID."
        )
