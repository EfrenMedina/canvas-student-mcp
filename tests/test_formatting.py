"""Unit tests for Canvas HTML-to-Markdown formatting."""

from canvas_student_mcp.formatting import html_to_markdown


def test_none_and_empty_return_empty_string() -> None:
    assert html_to_markdown(None) == ""
    assert html_to_markdown("") == ""
    assert html_to_markdown("   \n\t  ") == ""


def test_strips_script_and_style_tags() -> None:
    html = """
    <style>.red { color: red; }</style>
    <script>alert("xss")</script>
    <h2>Grading</h2>
    <p>Midterm is worth 30%.</p>
    """
    result = html_to_markdown(html)
    assert "color: red" not in result
    assert "alert" not in result
    assert "## Grading" in result
    assert "Midterm is worth 30%." in result


def test_preserves_headings_lists_and_links() -> None:
    html = """
    <div style="font-family: Arial">
      <h1>MAT237 Syllabus</h1>
      <ul>
        <li>Read <a href="https://q.utoronto.ca/ch1">Chapter 1</a></li>
        <li>Submit PS1 on Friday</li>
      </ul>
    </div>
    """
    result = html_to_markdown(html)
    assert "# MAT237 Syllabus" in result
    assert "- Read [Chapter 1](https://q.utoronto.ca/ch1)" in result
    assert "- Submit PS1 on Friday" in result
    assert "font-family" not in result


def test_collapses_excessive_blank_lines() -> None:
    html = "<p>Line 1</p><br><br><br><br><p>Line 2</p>"
    result = html_to_markdown(html)
    assert "\n\n\n" not in result
    assert "Line 1" in result and "Line 2" in result


def test_truncates_long_output_within_max_chars() -> None:
    html = "<p>" + ("word " * 100) + "</p>"
    result = html_to_markdown(html, max_chars=80)
    assert len(result) <= 80
    assert result.endswith("... [truncated]")
