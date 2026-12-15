"""Read-only Canvas LMS MCP server for students (stdio transport)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations

from canvas_student_mcp.client import CanvasClient
from canvas_student_mcp.config import Settings
from canvas_student_mcp.course_resolver import CourseResolver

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
        "Use these tools to inspect your courses, syllabi, deadlines, and announcements."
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
    courses = await app.resolver.list_courses(force_refresh=refresh)
    return {
        "count": len(courses),
        "courses": [asdict(course) for course in courses],
    }


def main() -> None:
    """Run the MCP server over stdio."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
