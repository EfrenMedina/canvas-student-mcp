"""Thin MCP adapter exposing CanvasService over stdio."""

from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from typing import Any, TypeVar

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from canvas_student_mcp.client import CanvasAPIError, CanvasClient
from canvas_student_mcp.config import Settings
from canvas_student_mcp.course_resolver import CourseResolutionError, CourseResolver
from canvas_student_mcp.service import CanvasService

T = TypeVar("T")

READ_ONLY_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
)


@asynccontextmanager
async def app_lifespan(_server: MCPServer) -> AsyncIterator[CanvasService]:
    """Create one CanvasClient + CourseResolver + CanvasService for the server's lifetime."""
    settings = Settings()
    async with CanvasClient(settings) as client:
        yield CanvasService(
            client=client,
            resolver=CourseResolver(client),
            cache_dir=settings.canvas_cache_dir,
            max_file_bytes=settings.canvas_max_file_bytes,
        )


mcp = MCPServer(
    name="canvas-student-mcp",
    instructions=(
        "Read-only student interface to Canvas LMS. "
        "Use summary tools for overviews and detail tools with item IDs for full content."
    ),
    lifespan=app_lifespan,
)


def _service(ctx: Context) -> CanvasService:
    return ctx.request_context.lifespan_context


async def _run(coro: Awaitable[T]) -> T:
    """Translate domain and API errors into actionable MCP ToolErrors."""
    try:
        return await coro
    except (CourseResolutionError, CanvasAPIError, ValueError) as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def list_my_courses(ctx: Context, refresh: bool = False) -> dict[str, Any]:
    """List your active Canvas courses with IDs, course codes, names, and term labels.

    Set refresh=True only if you recently added/dropped a course during this session.
    """
    return await _run(_service(ctx).list_my_courses(refresh=refresh))


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def get_course_syllabus(ctx: Context, course: str) -> dict[str, Any]:
    """Fetch a course's Canvas syllabus converted to clean Markdown.

    If the inline syllabus page is empty or very short (e.g. "See attached PDF"),
    also returns up to 25 course files so you can identify attached outlines or syllabi.
    """
    return await _run(_service(ctx).get_course_syllabus(course=course))


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def get_study_briefing(ctx: Context, days: int = 7) -> dict[str, Any]:
    """Summarize upcoming work, missing submissions, and recent announcement titles.

    Combines planner items (next `days` days), missing submissions, and announcements
    posted in the past `days` days. Use detail tools with item IDs for full text.
    """
    return await _run(_service(ctx).get_study_briefing(days=days))


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def get_course_modules(ctx: Context, course: str) -> dict[str, Any]:
    """List a course's modules and their items (lectures, files, pages, assignments, quizzes)."""
    return await _run(_service(ctx).get_course_modules(course=course))


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def get_assignment_details(
    ctx: Context,
    course: str,
    assignment_id: str,
) -> dict[str, Any]:
    """Fetch full uncapped Markdown instructions, rubric, and your submission status for one assignment."""
    return await _run(
        _service(ctx).get_assignment_details(course=course, assignment_id=assignment_id)
    )


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def get_course_announcements(
    ctx: Context,
    course: str,
    limit: int = 10,
) -> dict[str, Any]:
    """Fetch full uncapped Markdown announcements for a single course (author PII stripped)."""
    return await _run(_service(ctx).get_course_announcements(course=course, limit=limit))


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def get_my_grades_summary(
    ctx: Context,
    course: str | None = None,
) -> dict[str, Any]:
    """Fetch your current grades across all active courses, or per-assignment for one course."""
    return await _run(_service(ctx).get_my_grades_summary(course=course))


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def list_course_files(
    ctx: Context,
    course: str,
    search: str | None = None,
) -> dict[str, Any]:
    """List downloadable files in a course with IDs, sizes, and updated_at timestamps."""
    return await _run(_service(ctx).list_course_files(course=course, search=search))


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def get_course_page(
    ctx: Context,
    course: str,
    page_url: str | None = None,
) -> dict[str, Any]:
    """Fetch a course's Homepage (Front Page) or a specific linked Wiki Page as Markdown.

    Omit `page_url` to read the course homepage (useful when syllabi, textbooks, or
    past exams are linked in tables on the front page). Pass a Canvas page slug to
    follow a linked wiki page.
    """
    return await _run(_service(ctx).get_course_page(course=course, page_url=page_url))


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def fetch_canvas_file(
    ctx: Context,
    file_id: str,
) -> dict[str, Any]:
    """Download a Canvas file by ID to the local cache and return its local_path and sha256.

    Works even when a course disables the Files tab (403), as long as the file ID
    was linked from a course homepage, syllabus, or module.
    """
    return await _run(_service(ctx).fetch_canvas_file(file_id=file_id))


@mcp.resource("canvas://courses/{course}/syllabus", mime_type="text/markdown")
async def course_syllabus_resource(course: str, ctx: Context) -> str:
    """Attach a course's Canvas syllabus as a read-only Markdown resource."""
    return await _run(_service(ctx).format_syllabus_resource(course=course))


@mcp.prompt()
def study_plan(days: int = 7) -> str:
    """Build a prioritized study plan from your upcoming Canvas deadlines and missing work."""
    return (
        f"Call `get_study_briefing(days={days})` to inspect my upcoming Canvas work, "
        "missing submissions, and recent announcement titles. "
        "For any high-weight or urgent assignment, call `get_assignment_details` to read the "
        "full instructions and rubric, and call `get_course_announcements` for any announcement "
        "title that mentions exams, deadlines, or policy changes. "
        "Then create a realistic day-by-day study plan prioritized by urgency and weight. "
        "Help me plan and understand concepts, but never write or solve graded work for me."
    )


@mcp.prompt()
def exam_countdown(course: str) -> str:
    """Build an exam review plan for a specific course using syllabus, modules, and grades."""
    return (
        f"Prepare an exam review roadmap for `{course}`:\n"
        f"1. Call `get_course_syllabus(course=\"{course}\")` to check exam weights, coverage, and course AI policy.\n"
        f"2. Call `get_course_modules(course=\"{course}\")` to list all covered topics and readings.\n"
        f"3. Call `get_my_grades_summary(course=\"{course}\")` to spot lower-scoring assignments/topics to prioritize.\n"
        "Output a structured topic checklist ordered from weakest/highest-weight to strongest, "
        "plus suggested active-recall practice steps."
    )


def main() -> None:
    """Run the MCP server over stdio."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
