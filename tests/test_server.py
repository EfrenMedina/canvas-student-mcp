"""Contract tests for the MCP adapter layer (annotations, registration, error translation)."""

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from canvas_student_mcp.client import CanvasAPIError
from canvas_student_mcp.course_resolver import CourseResolutionError
from canvas_student_mcp.server import _run, exam_countdown, mcp, study_plan


@pytest.mark.asyncio
async def test_all_registered_tools_are_strictly_read_only() -> None:
    """Every MCP tool must declare readOnlyHint=True and destructiveHint=False."""
    tools = await mcp.list_tools()
    assert len(tools) == 10
    for tool in tools:
        assert tool.annotations is not None, f"Tool {tool.name} missing ToolAnnotations"
        assert tool.annotations.read_only_hint is True, f"Tool {tool.name} must be read-only"
        assert tool.annotations.destructive_hint is False, f"Tool {tool.name} must be non-destructive"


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
@pytest.mark.parametrize(
    "exc",
    [
        CourseResolutionError("Ambiguous course 'CSC'"),
        CanvasAPIError(403, "Files tab is disabled"),
        ValueError("`days` must be between 1 and 30."),
    ],
)
async def test_run_translates_domain_errors_to_tool_error(exc: Exception) -> None:
    async def failing() -> None:
        raise exc

    with pytest.raises(ToolError) as exc_info:
        await _run(failing())

    assert str(exc) in str(exc_info.value)
