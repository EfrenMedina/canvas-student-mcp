"""Offline unit tests for CourseResolver lazy caching and ambiguity handling."""

import httpx
import pytest
import respx

from canvas_student_mcp.client import CanvasClient
from canvas_student_mcp.config import Settings
from canvas_student_mcp.course_resolver import CourseResolutionError, CourseResolver

SAMPLE_COURSES = [
    {
        "id": "101",
        "course_code": "MAT237Y1-Y-20269",
        "name": "Multivariable Calculus",
        "term": {"name": "2026-2027 Fall-Winter"},
    },
    {
        "id": "102",
        "course_code": "CSC207H1-F-20269",
        "name": "Software Design",
        "term": {"name": "2026 Fall"},
    },
    {
        "id": "103",
        "course_code": "CSC236H1-F-20269",
        "name": "Intro to Theory of Computation",
        "term": {"name": "2026 Fall"},
    },
    {
        "id": "105",
        "course_code": "CSC111H1-S-20261",
        "name": "Foundations of CS II",
        "term": {"name": "2026 Winter"},
    },
    {"id": "104", "access_restricted_by_date": True},
]

COURSES_PARAMS = {
    "enrollment_state": "active",
    "include[]": "term",
    "per_page": "100",
}


@pytest.fixture
def test_settings() -> Settings:
    return Settings(
        canvas_base_url="https://canvas.test",
        canvas_api_token="test-secret-token",
    )


@pytest.mark.asyncio
@respx.mock
async def test_lazy_cache_fetches_once_across_lookups(test_settings: Settings) -> None:
    route = respx.get(
        "https://canvas.test/api/v1/courses",
        params=COURSES_PARAMS,
    ).mock(return_value=httpx.Response(200, json=SAMPLE_COURSES))

    async with CanvasClient(test_settings) as client:
        resolver = CourseResolver(client)
        assert route.call_count == 0  # lazy: nothing fetched on init

        mat = await resolver.resolve("mat237")
        mat_spaced = await resolver.resolve("MAT 237")
        csc = await resolver.resolve("102")

        assert mat.id == "101"
        assert mat.term == "2026-2027 Fall-Winter"
        assert mat_spaced.id == "101"
        assert csc.course_code == "CSC207H1-F-20269"
        assert route.call_count == 1  # cached after first lookup

        await resolver.list_courses(force_refresh=True)
        assert route.call_count == 2


@pytest.mark.asyncio
@respx.mock
async def test_resolves_by_course_number_and_ignores_trailing_suffix_digits(
    test_settings: Settings,
) -> None:
    respx.get(
        "https://canvas.test/api/v1/courses",
        params=COURSES_PARAMS,
    ).mock(return_value=httpx.Response(200, json=SAMPLE_COURSES))

    async with CanvasClient(test_settings) as client:
        resolver = CourseResolver(client)

        assert (await resolver.resolve("237")).id == "101"
        assert (await resolver.resolve("111")).id == "105"

        # Trailing campus/credit/term digits like "1", "H1", "20269" must NOT match.
        for bad_query in ("1", "H1", "20269", "20261"):
            with pytest.raises(CourseResolutionError):
                await resolver.resolve(bad_query)


@pytest.mark.asyncio
@respx.mock
async def test_skips_restricted_stub_courses(test_settings: Settings) -> None:
    respx.get(
        "https://canvas.test/api/v1/courses",
        params=COURSES_PARAMS,
    ).mock(return_value=httpx.Response(200, json=SAMPLE_COURSES))

    async with CanvasClient(test_settings) as client:
        resolver = CourseResolver(client)
        courses = await resolver.list_courses()

    assert [c.id for c in courses] == ["101", "102", "103", "105"]


@pytest.mark.asyncio
@respx.mock
async def test_ambiguous_department_raises_with_candidates(test_settings: Settings) -> None:
    respx.get(
        "https://canvas.test/api/v1/courses",
        params=COURSES_PARAMS,
    ).mock(return_value=httpx.Response(200, json=SAMPLE_COURSES))

    async with CanvasClient(test_settings) as client:
        resolver = CourseResolver(client)
        with pytest.raises(CourseResolutionError) as exc_info:
            await resolver.resolve("CSC")

    msg = str(exc_info.value)
    assert "Ambiguous" in msg
    assert "CSC207H1-F-20269" in msg
    assert "CSC236H1-F-20269" in msg


@pytest.mark.asyncio
@respx.mock
async def test_unknown_course_raises_listing_active_courses(test_settings: Settings) -> None:
    respx.get(
        "https://canvas.test/api/v1/courses",
        params=COURSES_PARAMS,
    ).mock(return_value=httpx.Response(200, json=SAMPLE_COURSES))

    async with CanvasClient(test_settings) as client:
        resolver = CourseResolver(client)
        with pytest.raises(CourseResolutionError) as exc_info:
            await resolver.resolve("PHY151")

    assert "MAT237Y1-Y-20269" in str(exc_info.value)
