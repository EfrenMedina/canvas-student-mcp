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
    course_syllabus_resource,
    exam_countdown,
    get_assignment_details,
    get_course_announcements,
    get_course_modules,
    get_course_syllabus,
    get_my_grades_summary,
    get_study_briefing,
    list_course_files,
    list_my_courses,
    mcp,
    study_plan,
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
    assert len(tools) == 8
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
async def test_get_study_briefing_returns_title_only_announcements(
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
    assert result["upcoming"][0]["item_id"] == "777"
    assert result["missing_count"] == 1
    assert result["announcements_count"] == 1
    announcement = result["recent_announcements"][0]
    assert announcement["announcement_id"] == "888"
    assert announcement["title"] == "Final Exam Rooms"
    assert "preview_markdown" not in announcement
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


@pytest.mark.asyncio
@respx.mock
async def test_get_course_modules_returns_nested_items(test_settings: Settings) -> None:
    respx.get("https://canvas.test/api/v1/courses", params=COURSES_PARAMS).mock(
        return_value=httpx.Response(200, json=SAMPLE_COURSES)
    )
    respx.get(
        "https://canvas.test/api/v1/courses/101/modules",
        params={"include[]": "items", "per_page": "100"},
    ).mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "id": "200",
                    "name": "Week 1: Topology",
                    "position": 1,
                    "unlock_at": None,
                    "items": [
                        {
                            "id": "201",
                            "title": "Lecture 1 Notes.pdf",
                            "type": "File",
                            "content_id": "9001",
                            "html_url": "https://canvas.test/courses/101/modules/items/201",
                        }
                    ],
                }
            ],
        )
    )

    async with CanvasClient(test_settings) as client:
        ctx = _make_ctx(AppContext(client=client, resolver=CourseResolver(client)))
        result = await get_course_modules(ctx, course="237")  # type: ignore[arg-type]

    assert result["module_count"] == 1
    assert result["modules"][0]["items"][0]["content_id"] == "9001"


@pytest.mark.asyncio
@respx.mock
async def test_get_assignment_details_returns_full_markdown_rubric_and_submission(
    test_settings: Settings,
) -> None:
    respx.get("https://canvas.test/api/v1/courses", params=COURSES_PARAMS).mock(
        return_value=httpx.Response(200, json=SAMPLE_COURSES)
    )
    respx.get(
        "https://canvas.test/api/v1/courses/101/assignments/777",
        params={"include[]": "submission"},
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "777",
                "name": "Problem Set 8",
                "due_at": "2026-12-18T23:59:00Z",
                "updated_at": "2026-12-10T10:00:00Z",
                "points_possible": 20,
                "submission_types": ["online_upload"],
                "description": "<h3>Instructions</h3><p>Prove Theorem 6.3.</p>",
                "rubric": [
                    {
                        "description": "Proof rigor",
                        "points": 10,
                        "long_description": "<p>All hypotheses checked.</p>",
                    }
                ],
                "submission": {
                    "workflow_state": "graded",
                    "submitted_at": "2026-12-17T18:00:00Z",
                    "score": 19.0,
                    "grade": "19",
                    "late": False,
                    "missing": False,
                },
            },
        )
    )

    async with CanvasClient(test_settings) as client:
        ctx = _make_ctx(AppContext(client=client, resolver=CourseResolver(client)))
        result = await get_assignment_details(
            ctx, course="mat237", assignment_id="777"  # type: ignore[arg-type]
        )

    assert "### Instructions" in result["description_markdown"]
    assert result["rubric"][0]["points"] == 10
    assert result["my_submission"]["score"] == 19.0


@pytest.mark.asyncio
@respx.mock
async def test_get_course_announcements_returns_full_uncapped_markdown(
    test_settings: Settings,
) -> None:
    respx.get("https://canvas.test/api/v1/courses", params=COURSES_PARAMS).mock(
        return_value=httpx.Response(200, json=SAMPLE_COURSES)
    )
    long_body = "<p>" + ("Important exam detail. " * 40) + "</p>"
    respx.get("https://canvas.test/api/v1/announcements").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "id": "888",
                    "title": "Final Exam Details",
                    "posted_at": "2026-12-13T15:00:00Z",
                    "author": {"display_name": "Prof Secret"},
                    "message": long_body,
                }
            ],
        )
    )

    async with CanvasClient(test_settings) as client:
        ctx = _make_ctx(AppContext(client=client, resolver=CourseResolver(client)))
        result = await get_course_announcements(
            ctx, course="237", limit=5  # type: ignore[arg-type]
        )

    assert result["count"] == 1
    assert len(result["announcements"][0]["message_markdown"]) > 500
    assert "Prof Secret" not in str(result)


@pytest.mark.asyncio
@respx.mock
async def test_get_my_grades_summary_all_and_single_course(
    test_settings: Settings,
) -> None:
    respx.get("https://canvas.test/api/v1/courses").mock(
        side_effect=[
            httpx.Response(
                200,
                json=[
                    {
                        "id": "101",
                        "course_code": "MAT237Y1 Y",
                        "name": "Multivariable Calculus with Proofs",
                        "term": {"name": "2026-2027 Fall-Winter"},
                        "enrollments": [
                            {
                                "type": "student",
                                "computed_current_score": 88.5,
                                "computed_current_grade": "A",
                                "computed_final_score": 70.0,
                                "computed_final_grade": "B-",
                            }
                        ],
                    }
                ],
            ),
            httpx.Response(200, json=SAMPLE_COURSES),
        ]
    )
    respx.get(
        "https://canvas.test/api/v1/courses/101/assignments",
        params={"include[]": "submission", "per_page": "100"},
    ).mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "id": "777",
                    "name": "Midterm 1",
                    "due_at": "2026-10-31T00:00:00Z",
                    "points_possible": 100,
                    "submission": {
                        "score": 89.0,
                        "grade": "89%",
                        "workflow_state": "graded",
                        "missing": False,
                        "late": False,
                    },
                }
            ],
        )
    )

    async with CanvasClient(test_settings) as client:
        ctx = _make_ctx(AppContext(client=client, resolver=CourseResolver(client)))
        all_grades = await get_my_grades_summary(ctx)  # type: ignore[arg-type]
        course_grades = await get_my_grades_summary(ctx, course="237")  # type: ignore[arg-type]

    assert all_grades["scope"] == "all_active_courses"
    assert all_grades["courses"][0]["current_score"] == 88.5
    assert course_grades["scope"] == "course_assignments"
    assert course_grades["assignments"][0]["score"] == 89.0


@pytest.mark.asyncio
@respx.mock
async def test_list_course_files_returns_metadata_and_handles_403(
    test_settings: Settings,
) -> None:
    respx.get("https://canvas.test/api/v1/courses", params=COURSES_PARAMS).mock(
        return_value=httpx.Response(200, json=SAMPLE_COURSES)
    )
    respx.get(
        "https://canvas.test/api/v1/courses/101/files",
        params={"search_term": "taylor", "per_page": "100"},
    ).mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "id": "9002",
                    "display_name": "Ch6_Taylor.pdf",
                    "filename": "Ch6_Taylor.pdf",
                    "content-type": "application/pdf",
                    "size": 102400,
                    "updated_at": "2026-12-07T09:00:00Z",
                    "url": "https://canvas.test/files/9002/download",
                }
            ],
        )
    )
    respx.get(
        "https://canvas.test/api/v1/courses/102/files",
        params={"per_page": "100"},
    ).mock(return_value=httpx.Response(403, text="Forbidden"))

    async with CanvasClient(test_settings) as client:
        ctx = _make_ctx(AppContext(client=client, resolver=CourseResolver(client)))
        found = await list_course_files(ctx, course="237", search="taylor")  # type: ignore[arg-type]
        with pytest.raises(ToolError) as exc_info:
            await list_course_files(ctx, course="207")  # type: ignore[arg-type]

    assert found["count"] == 1
    assert found["files"][0]["updated_at"] == "2026-12-07T09:00:00Z"
    assert "get_course_modules" in str(exc_info.value)


@pytest.mark.asyncio
async def test_resource_template_and_prompts_are_registered() -> None:
    templates = await mcp.list_resource_templates()
    prompts = await mcp.list_prompts()

    assert any(
        str(t.uri_template) == "canvas://courses/{course}/syllabus" for t in templates
    )
    prompt_names = {p.name for p in prompts}
    assert {"study_plan", "exam_countdown"}.issubset(prompt_names)
    assert "get_study_briefing(days=14)" in study_plan(days=14)
    assert "MAT237" in exam_countdown(course="MAT237")


@pytest.mark.asyncio
@respx.mock
async def test_course_syllabus_resource_formats_markdown(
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
            200, json={"id": "101", "syllabus_body": "<p>Short note.</p>"}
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
                    "display_name": "Course_Outline.pdf",
                    "content-type": "application/pdf",
                    "size": 1000,
                    "updated_at": "2026-09-01T00:00:00Z",
                    "url": "https://canvas.test/files/9001",
                }
            ],
        )
    )

    async with CanvasClient(test_settings) as client:
        ctx = _make_ctx(AppContext(client=client, resolver=CourseResolver(client)))
        markdown = await course_syllabus_resource("237", ctx)  # type: ignore[arg-type]

    assert "# MAT237Y1 Y" in markdown
    assert "Course_Outline.pdf" in markdown
