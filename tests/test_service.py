"""Offline unit tests for CanvasService (no MCP Context mocking needed)."""

import hashlib
from pathlib import Path

import httpx
import pytest
import respx

from canvas_student_mcp.client import CanvasAPIError, CanvasClient
from canvas_student_mcp.config import Settings
from canvas_student_mcp.course_resolver import CourseResolutionError, CourseResolver
from canvas_student_mcp.service import CanvasService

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


@pytest.fixture
def test_settings() -> Settings:
    return Settings(
        canvas_base_url="https://canvas.test",
        canvas_api_token="test-secret-token",
    )


@pytest.mark.asyncio
@respx.mock
async def test_list_my_courses_returns_structured_list(test_settings: Settings) -> None:
    respx.get("https://canvas.test/api/v1/courses", params=COURSES_PARAMS).mock(
        return_value=httpx.Response(200, json=SAMPLE_COURSES)
    )

    async with CanvasClient(test_settings) as client:
        service = CanvasService(client, CourseResolver(client))
        result = await service.list_my_courses()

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
        service = CanvasService(client, CourseResolver(client))
        result = await service.get_course_syllabus("mat237")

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
        service = CanvasService(client, CourseResolver(client))
        result = await service.get_course_syllabus("237")
        markdown = await service.format_syllabus_resource("237")

    assert len(result["candidate_course_files"]) == 1
    assert result["candidate_course_files"][0]["display_name"] == "MAT237_Course_Outline_2026.pdf"
    assert "# MAT237Y1 Y" in markdown
    assert "MAT237_Course_Outline_2026.pdf" in markdown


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
        service = CanvasService(client, CourseResolver(client))
        result = await service.get_course_syllabus("mat237")

    assert result["has_syllabus"] is False
    assert result["candidate_course_files"] == []


@pytest.mark.asyncio
@respx.mock
async def test_get_course_syllabus_ambiguous_raises_resolution_error(
    test_settings: Settings,
) -> None:
    respx.get("https://canvas.test/api/v1/courses", params=COURSES_PARAMS).mock(
        return_value=httpx.Response(200, json=SAMPLE_COURSES)
    )

    async with CanvasClient(test_settings) as client:
        service = CanvasService(client, CourseResolver(client))
        with pytest.raises(CourseResolutionError) as exc_info:
            await service.get_course_syllabus("CSC")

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
        service = CanvasService(client, CourseResolver(client))
        result = await service.get_study_briefing(days=7)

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
        service = CanvasService(client, CourseResolver(client))
        with pytest.raises(CanvasAPIError) as exc_info:
            await service.get_study_briefing(days=7)

    assert exc_info.value.status_code == 500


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
        service = CanvasService(client, CourseResolver(client))
        result = await service.get_course_modules("237")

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
        service = CanvasService(client, CourseResolver(client))
        result = await service.get_assignment_details("mat237", "777")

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
        service = CanvasService(client, CourseResolver(client))
        result = await service.get_course_announcements("237", limit=5)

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
        service = CanvasService(client, CourseResolver(client))
        all_grades = await service.get_my_grades_summary()
        course_grades = await service.get_my_grades_summary(course="237")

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
        service = CanvasService(client, CourseResolver(client))
        found = await service.list_course_files("237", search="taylor")
        with pytest.raises(CanvasAPIError) as exc_info:
            await service.list_course_files("207")

    assert found["count"] == 1
    assert found["files"][0]["updated_at"] == "2026-12-07T09:00:00Z"
    assert "get_course_modules" in str(exc_info.value)


@pytest.mark.asyncio
@respx.mock
async def test_get_course_page_front_page_named_page_and_404_hint(
    test_settings: Settings,
) -> None:
    respx.get("https://canvas.test/api/v1/courses", params=COURSES_PARAMS).mock(
        return_value=httpx.Response(200, json=SAMPLE_COURSES)
    )
    respx.get("https://canvas.test/api/v1/courses/103/front_page").mock(
        return_value=httpx.Response(
            200,
            json={
                "url": "home",
                "title": "CSC236 Home",
                "updated_at": "2026-12-09T12:00:00Z",
                "body": '<table><tr><td><a href="/courses/103/files/9001">Chapter 8 (full)</a></td></tr></table>',
            },
        )
    )
    respx.get("https://canvas.test/api/v1/courses/103/pages/exam-info").mock(
        return_value=httpx.Response(
            200,
            json={
                "url": "exam-info",
                "title": "Exam Info",
                "updated_at": "2026-12-10T12:00:00Z",
                "body": "<p>No aids permitted.</p>",
            },
        )
    )
    respx.get("https://canvas.test/api/v1/courses/101/front_page").mock(
        return_value=httpx.Response(404, text="Not Found")
    )

    async with CanvasClient(test_settings) as client:
        service = CanvasService(client, CourseResolver(client))
        home = await service.get_course_page("236")
        subpage = await service.get_course_page("236", page_url="exam-info")
        with pytest.raises(CanvasAPIError) as exc_info:
            await service.get_course_page("237")

    assert "[Chapter 8 (full)](/courses/103/files/9001)" in home["body_markdown"]
    assert "No aids permitted." in subpage["body_markdown"]
    assert "get_course_modules" in str(exc_info.value)


@pytest.mark.asyncio
@respx.mock
async def test_fetch_canvas_file_downloads_to_cache_with_sha256(
    test_settings: Settings, tmp_path: Path
) -> None:
    pdf_bytes = b"%PDF-1.4 fake textbook bytes"
    download_url = "https://files-cdn.test/download/9001?verifier=abc"

    respx.get("https://canvas.test/api/v1/files/9001").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "9001",
                "display_name": "Chapter 8 (full).pdf",
                "content-type": "application/pdf",
                "size": len(pdf_bytes),
                "updated_at": "2026-12-09T10:00:00Z",
                "url": download_url,
            },
        )
    )
    dl_route = respx.get(download_url).mock(
        return_value=httpx.Response(200, content=pdf_bytes)
    )

    async with CanvasClient(test_settings) as client:
        service = CanvasService(client, CourseResolver(client), cache_dir=tmp_path)
        result = await service.fetch_canvas_file("9001")

    saved = Path(result["local_path"])
    assert saved.exists()
    assert saved.read_bytes() == pdf_bytes
    assert result["sha256"] == hashlib.sha256(pdf_bytes).hexdigest()
    # Security check: Bearer token must NOT be sent to third-party CDN download URL
    assert "Authorization" not in dl_route.calls.last.request.headers


@pytest.mark.asyncio
@respx.mock
async def test_fetch_canvas_file_rejects_oversized_file(
    test_settings: Settings, tmp_path: Path
) -> None:
    respx.get("https://canvas.test/api/v1/files/9999").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "9999",
                "display_name": "Lecture_Video.mp4",
                "size": 50_000_000,
                "url": "https://files-cdn.test/download/9999",
            },
        )
    )

    async with CanvasClient(test_settings) as client:
        service = CanvasService(
            client, CourseResolver(client), cache_dir=tmp_path, max_file_bytes=1024
        )
        with pytest.raises(ValueError) as exc_info:
            await service.fetch_canvas_file("9999")

    assert "exceeds limit" in str(exc_info.value)
