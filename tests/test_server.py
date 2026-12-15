"""Offline unit & contract tests for the Canvas Student MCP server."""

from types import SimpleNamespace

import httpx
import pytest
import respx
from mcp.server.mcpserver.exceptions import ToolError

from canvas_student_mcp.client import CanvasClient
from canvas_student_mcp.config import Settings
from canvas_student_mcp.course_resolver import CourseResolver
from canvas_student_mcp.server import (
    AppContext,
    get_course_syllabus,
    get_study_briefing,
    list_my_courses,
    mcp,
)

COURSES_PARAMS = {
    "enrollment_state": "active",
    "include[]": "term",
    "per_page": "100",
}

SAMPLE_COURSES = [
    {
        "id": "101",
        "course_code": "MAT237Y1 Y",
        "name": "Multivariable Calculus with Proofs",
        "term": {"name": "2026-2027 Fall-Winter"},
    },
    {
        "id": "102",
        "course_code": "CSC207H1F",
        "name": "Software Design",
        "term": {"name": "2026 Fall"},
    },
    {
        "id": "103",
        "course_code": "CSC236H1F",
        "name": "Intro to Theory of Computation",
        "term": {"name": "2026 Fall"},
    },
]


def _make_ctx(app: AppContext) -> SimpleNamespace:
    """Build a minimal fake MCP Context exposing request_context.lifespan_context."""
    return SimpleNamespace(request_context=SimpleNamespace(lifespan_context=app))


@pytest.fixture
def test_settings() -> Settings:
    return Settings(
        canvas_base_url="https://canvas.test",
        canvas_api_token="test-secret-token",
    )


@pytest.mark.asyncio
async def test_all_registered_tools_are_strictly_read_only() -> None:
    """Contract test: every MCP tool must declare readOnlyHint=True and destructiveHint=False."""
    tools = await mcp.list_tools()
    assert len(tools) >= 3
    for tool in tools:
        assert tool.annotations is not None, f"Tool {tool.name} missing ToolAnnotations"
        assert tool.annotations.read_only_hint is True, f"Tool {tool.name} must be read-only"
        assert tool.annotations.destructive_hint is False, f"Tool {tool.name} must be non-destructive"


@pytest.mark.asyncio
@respx.mock
async def test_list_my_courses_returns_structured_list(test_settings: Settings) -> None:
    respx.get("https://canvas.test/api/v1/courses", params=COURSES_PARAMS).mock(
        return_value=httpx.Response(200, json=SAMPLE_COURSES)
    )

    async with CanvasClient(test_settings) as client:
        ctx = _make_ctx(AppContext(client=client, resolver=CourseResolver(client)))
        result = await list_my_courses(ctx)  # type: ignore[arg-type]

    assert result["count"] == 3
    assert result["courses"][0]["id"] == "101"
    assert result["courses"][0]["term"] == "2026-2027 Fall-Winter"


@pytest.mark.asyncio
@respx.mock
async def test_get_course_syllabus_inline_markdown_skips_file_search(
    test_settings: Settings,
) -> None:
    respx.get("https://canvas.test/api/v1/courses", params=COURSES_PARAMS).mock(
        return_value=httpx.Response(200, json=SAMPLE_COURSES)
    )
    long_html = "<h2>Grading</h2><p>" + ("Detailed policy text. " * 20) + "</p>"
    respx.get(
        "https://canvas.test/api/v1/courses/101",
        params={"include[]": "syllabus_body"},
    ).mock(return_value=httpx.Response(200, json={"id": "101", "syllabus_body": long_html}))

    files_route = respx.get("https://canvas.test/api/v1/courses/101/files").mock(
        return_value=httpx.Response(200, json=[])
    )

    async with CanvasClient(test_settings) as client:
        ctx = _make_ctx(AppContext(client=client, resolver=CourseResolver(client)))
        result = await get_course_syllabus(ctx, course="mat237")  # type: ignore[arg-type]

    assert result["has_syllabus"] is True
    assert "## Grading" in result["syllabus_markdown"]
    assert result["candidate_course_files"] == []
    assert files_route.call_count == 0


@pytest.mark.asyncio
@respx.mock
async def test_get_course_syllabus_falls_back_to_candidate_files(
    test_settings: Settings,
) -> None:
    respx.get("https://canvas.test/api/v1/courses", params=COURSES_PARAMS).mock(
        return_value=httpx.Response(200, json=SAMPLE_COURSES)
    )
    respx.get(
        "https://canvas.test/api/v1/courses/101",
        params={"include[]": "syllabus_body"},
    ).mock(
        return_value=httpx.Response(
            200, json={"id": "101", "syllabus_body": "<p>See attached PDF.</p>"}
        )
    )
    respx.get(
        "https://canvas.test/api/v1/courses/101/files",
        params={"per_page": "25"},
    ).mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "id": "9001",
                    "display_name": "MAT237_Course_Outline_2026.pdf",
                    "content-type": "application/pdf",
                    "size": 245000,
                    "updated_at": "2026-09-02T12:00:00Z",
                    "url": "https://canvas.test/files/9001/download",
                }
            ],
        )
    )

    async with CanvasClient(test_settings) as client:
        ctx = _make_ctx(AppContext(client=client, resolver=CourseResolver(client)))
        result = await get_course_syllabus(ctx, course="237")  # type: ignore[arg-type]

    assert len(result["candidate_course_files"]) == 1
    assert result["candidate_course_files"][0]["display_name"] == "MAT237_Course_Outline_2026.pdf"


@pytest.mark.asyncio
@respx.mock
async def test_get_course_syllabus_handles_403_files_tab_disabled(
    test_settings: Settings,
) -> None:
    respx.get("https://canvas.test/api/v1/courses", params=COURSES_PARAMS).mock(
        return_value=httpx.Response(200, json=SAMPLE_COURSES)
    )
    respx.get(
        "https://canvas.test/api/v1/courses/101",
        params={"include[]": "syllabus_body"},
    ).mock(return_value=httpx.Response(200, json={"id": "101", "syllabus_body": None}))
    respx.get(
        "https://canvas.test/api/v1/courses/101/files",
        params={"per_page": "25"},
    ).mock(return_value=httpx.Response(403, text="Files tab disabled"))

    async with CanvasClient(test_settings) as client:
        ctx = _make_ctx(AppContext(client=client, resolver=CourseResolver(client)))
        result = await get_course_syllabus(ctx, course="mat237")  # type: ignore[arg-type]

    assert result["has_syllabus"] is False
    assert result["candidate_course_files"] == []


@pytest.mark.asyncio
@respx.mock
async def test_get_course_syllabus_ambiguous_raises_tool_error(
    test_settings: Settings,
) -> None:
    respx.get("https://canvas.test/api/v1/courses", params=COURSES_PARAMS).mock(
        return_value=httpx.Response(200, json=SAMPLE_COURSES)
    )

    async with CanvasClient(test_settings) as client:
        ctx = _make_ctx(AppContext(client=client, resolver=CourseResolver(client)))
        with pytest.raises(ToolError) as exc_info:
            await get_course_syllabus(ctx, course="CSC")  # type: ignore[arg-type]

    assert "Ambiguous" in str(exc_info.value)


@pytest.mark.asyncio
@respx.mock
async def test_get_study_briefing_combines_all_three_sources(
    test_settings: Settings,
) -> None:
    respx.get("https://canvas.test/api/v1/courses", params=COURSES_PARAMS).mock(
        return_value=httpx.Response(200, json=SAMPLE_COURSES)
    )
    respx.get("https://canvas.test/api/v1/planner/items").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "course_id": "101",
                    "plannable_id": "777",
                    "plannable_type": "assignment",
                    "plannable_date": "2026-12-18T23:59:00Z",
                    "plannable": {"title": "Problem Set 8", "points_possible": 20},
                    "submissions": {"submitted": False},
                }
            ],
        )
    )
    respx.get("https://canvas.test/api/v1/users/self/missing_submissions").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "id": "555",
                    "course_id": "103",
                    "name": "Quiz 4",
                    "due_at": "2026-12-10T23:59:00Z",
                    "points_possible": 10,
                }
            ],
        )
    )
    respx.get("https://canvas.test/api/v1/announcements").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "id": "888",
                    "context_code": "course_101",
                    "title": "Final Exam Rooms",
                    "posted_at": "2026-12-13T15:00:00Z",
                    "author": {"display_name": "Prof Secret"},
                    "message": "<p>Room is <b>EX100</b>.</p>",
                }
            ],
        )
    )

    async with CanvasClient(test_settings) as client:
        ctx = _make_ctx(AppContext(client=client, resolver=CourseResolver(client)))
        result = await get_study_briefing(ctx, days=7)  # type: ignore[arg-type]

    assert result["upcoming_count"] == 1
    assert result["upcoming"][0]["course_code"] == "MAT237Y1 Y"
    assert result["upcoming"][0]["item_id"] == "777"
    assert result["missing_count"] == 1
    assert result["missing_submissions"][0]["course_code"] == "CSC236H1F"
    assert result["announcements_count"] == 1
    assert result["recent_announcements"][0]["announcement_id"] == "888"
    assert "**EX100**" in result["recent_announcements"][0]["preview_markdown"]
    # Privacy check: author name must not be leaked in announcement output
    assert "Prof Secret" not in str(result["recent_announcements"])


@pytest.mark.asyncio
@respx.mock
async def test_get_study_briefing_fails_fast_on_endpoint_error(
    test_settings: Settings,
) -> None:
    respx.get("https://canvas.test/api/v1/courses", params=COURSES_PARAMS).mock(
        return_value=httpx.Response(200, json=SAMPLE_COURSES)
    )
    respx.get("https://canvas.test/api/v1/planner/items").mock(
        return_value=httpx.Response(200, json=[])
    )
    respx.get("https://canvas.test/api/v1/users/self/missing_submissions").mock(
        return_value=httpx.Response(200, json=[])
    )
    respx.get("https://canvas.test/api/v1/announcements").mock(
        return_value=httpx.Response(500, text="Internal Server Error")
    )

    async with CanvasClient(test_settings) as client:
        ctx = _make_ctx(AppContext(client=client, resolver=CourseResolver(client)))
        with pytest.raises(ToolError) as exc_info:
            await get_study_briefing(ctx, days=7)  # type: ignore[arg-type]

    assert "500" in str(exc_info.value)
