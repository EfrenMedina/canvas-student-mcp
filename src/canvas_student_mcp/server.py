"""Read-only Canvas LMS MCP server for students (stdio transport)."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from canvas_student_mcp.client import CanvasAPIError, CanvasClient
from canvas_student_mcp.config import Settings
from canvas_student_mcp.course_resolver import CourseResolutionError, CourseResolver
from canvas_student_mcp.formatting import html_to_markdown

READ_ONLY_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
)


@dataclass
class AppContext:
    """Shared per-server resources created once at startup and closed on shutdown."""

    client: CanvasClient
    resolver: CourseResolver


@asynccontextmanager
async def app_lifespan(_server: MCPServer) -> AsyncIterator[AppContext]:
    """Initialize CanvasClient and CourseResolver for the server's lifetime."""
    settings = Settings()
    async with CanvasClient(settings) as client:
        yield AppContext(client=client, resolver=CourseResolver(client))


mcp = MCPServer(
    name="canvas-student-mcp",
    instructions=(
        "Read-only student interface to Canvas LMS. "
        "Use summary tools for overviews and detail tools with item IDs for full content."
    ),
    lifespan=app_lifespan,
)


def _get_app(ctx: Context) -> AppContext:
    return ctx.request_context.lifespan_context


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def list_my_courses(
    ctx: Context,
    refresh: bool = False,
) -> dict[str, Any]:
    """List your active Canvas courses with IDs, course codes, names, and term labels.

    Set refresh=True only if you recently added/dropped a course during this session.
    """
    app = _get_app(ctx)
    try:
        courses = await app.resolver.list_courses(force_refresh=refresh)
    except CanvasAPIError as exc:
        raise ToolError(str(exc)) from exc

    return {
        "count": len(courses),
        "courses": [asdict(course) for course in courses],
    }


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def get_course_syllabus(
    ctx: Context,
    course: str,
) -> dict[str, Any]:
    """Fetch a course's Canvas syllabus converted to clean Markdown.

    If the inline syllabus page is empty or very short (e.g. "See attached PDF"),
    also returns up to 25 course files so you can identify attached outlines,
    info sheets, or syllabus PDFs regardless of filename.

    `course` accepts a Canvas ID, full course code, short code (e.g. "MAT237"),
    course number (e.g. "237"), or course name.
    """
    app = _get_app(ctx)
    try:
        resolved = await app.resolver.resolve(course)
        raw = await app.client.get(
            f"/courses/{resolved.id}",
            params={"include[]": "syllabus_body"},
        )
    except (CourseResolutionError, CanvasAPIError) as exc:
        raise ToolError(str(exc)) from exc

    syllabus_md = html_to_markdown(raw.get("syllabus_body"))
    candidate_files: list[dict[str, Any]] = []

    # Many courses leave syllabus_body blank or write "See attached PDF" under names like
    # "Course_Outline.pdf" or "Info_Sheet.pdf". Return filenames and let the caller pick.
    if len(syllabus_md) < 300:
        try:
            raw_files = await app.client.get(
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
            # Professors frequently disable the Files tab (403); degrade cleanly here.
            if exc.status_code != 403:
                raise ToolError(str(exc)) from exc

    return {
        "course": asdict(resolved),
        "has_syllabus": bool(syllabus_md),
        "syllabus_markdown": syllabus_md or "No inline syllabus posted on Canvas for this course.",
        "candidate_course_files": candidate_files,
    }


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def get_study_briefing(
    ctx: Context,
    days: int = 7,
) -> dict[str, Any]:
    """Summarize upcoming work, missing submissions, and recent announcement titles.

    Combines Canvas planner items (next `days` days), missing submissions,
    and announcements posted in the past `days` days into one compact briefing.
    Use `get_assignment_details` or `get_course_announcements` when you need full text.
    """
    if not 1 <= days <= 30:
        raise ToolError("`days` must be between 1 and 30.")

    app = _get_app(ctx)
    now = datetime.now(timezone.utc)
    upcoming_end = now + timedelta(days=days)
    announcements_start = now - timedelta(days=days)

    try:
        courses = await app.resolver.list_courses()
        course_code_by_id = {c.id: c.course_code for c in courses}
        context_codes = [f"course_{c.id}" for c in courses]

        async def _fetch_announcements() -> list[Any]:
            if not context_codes:
                return []
            return await app.client.get_paginated(
                "/announcements",
                params={
                    "context_codes[]": context_codes,
                    "start_date": announcements_start.isoformat(),
                    "end_date": now.isoformat(),
                },
            )

        raw_planner, raw_missing, raw_announcements = await asyncio.gather(
            app.client.get_paginated(
                "/planner/items",
                params={
                    "start_date": now.isoformat(),
                    "end_date": upcoming_end.isoformat(),
                    "filter": "incomplete_items",
                },
            ),
            app.client.get_paginated("/users/self/missing_submissions"),
            _fetch_announcements(),
        )
    except CanvasAPIError as exc:
        raise ToolError(str(exc)) from exc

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


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def get_course_modules(
    ctx: Context,
    course: str,
) -> dict[str, Any]:
    """List a course's modules and their items (lectures, files, pages, assignments, quizzes)."""
    app = _get_app(ctx)
    try:
        resolved = await app.resolver.resolve(course)
        raw_modules = await app.client.get_paginated(
            f"/courses/{resolved.id}/modules",
            params={"include[]": "items"},
        )
    except (CourseResolutionError, CanvasAPIError) as exc:
        raise ToolError(str(exc)) from exc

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
                        str(item["content_id"]) if item.get("content_id") is not None else None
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


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def get_assignment_details(
    ctx: Context,
    course: str,
    assignment_id: str,
) -> dict[str, Any]:
    """Fetch full uncapped Markdown instructions, rubric, and your submission status for one assignment."""
    app = _get_app(ctx)
    try:
        resolved = await app.resolver.resolve(course)
        raw = await app.client.get(
            f"/courses/{resolved.id}/assignments/{assignment_id}",
            params={"include[]": "submission"},
        )
    except (CourseResolutionError, CanvasAPIError) as exc:
        raise ToolError(str(exc)) from exc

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


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def get_course_announcements(
    ctx: Context,
    course: str,
    limit: int = 10,
) -> dict[str, Any]:
    """Fetch full uncapped Markdown announcements for a single course (author PII stripped)."""
    if not 1 <= limit <= 50:
        raise ToolError("`limit` must be between 1 and 50.")

    app = _get_app(ctx)
    try:
        resolved = await app.resolver.resolve(course)
        raw_announcements = await app.client.get(
            "/announcements",
            params={
                "context_codes[]": [f"course_{resolved.id}"],
                "per_page": limit,
            },
        )
    except (CourseResolutionError, CanvasAPIError) as exc:
        raise ToolError(str(exc)) from exc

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


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def get_my_grades_summary(
    ctx: Context,
    course: str | None = None,
) -> dict[str, Any]:
    """Fetch your current grades.

    - If `course` is omitted: returns overall current/final scores across all active courses.
    - If `course` is provided: returns per-assignment scores and submission status for that course.
    """
    app = _get_app(ctx)
    try:
        if course is None:
            raw_courses = await app.client.get_paginated(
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

        resolved = await app.resolver.resolve(course)
        raw_assignments = await app.client.get_paginated(
            f"/courses/{resolved.id}/assignments",
            params={"include[]": "submission"},
        )
    except (CourseResolutionError, CanvasAPIError) as exc:
        raise ToolError(str(exc)) from exc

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


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
async def list_course_files(
    ctx: Context,
    course: str,
    search: str | None = None,
) -> dict[str, Any]:
    """List downloadable files in a course with IDs, sizes, and updated_at timestamps.

    Optional `search` filters filenames via Canvas's search_term parameter.
    """
    app = _get_app(ctx)
    try:
        resolved = await app.resolver.resolve(course)
        params: dict[str, Any] = {}
        if search and search.strip():
            params["search_term"] = search.strip()
        raw_files = await app.client.get_paginated(
            f"/courses/{resolved.id}/files",
            params=params,
        )
    except CourseResolutionError as exc:
        raise ToolError(str(exc)) from exc
    except CanvasAPIError as exc:
        if exc.status_code == 403:
            raise ToolError(
                f"Files tab is disabled for {resolved.course_code} on Canvas; "
                "try get_course_modules instead."
            ) from exc
        raise ToolError(str(exc)) from exc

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


@mcp.resource("canvas://courses/{course}/syllabus", mime_type="text/markdown")
async def course_syllabus_resource(course: str, ctx: Context) -> str:
    """Attach a course's Canvas syllabus as a read-only Markdown resource."""
    result = await get_course_syllabus(ctx, course=course)
    header = f"# {result['course']['course_code']} — {result['course']['name']}\n\n"
    body = result["syllabus_markdown"]
    candidates = result["candidate_course_files"]
    if candidates:
        file_lines = "\n".join(
            f"- {f['display_name']} (id={f['id']})" for f in candidates
        )
        body += f"\n\n## Candidate Course Files\n{file_lines}"
    return header + body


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
