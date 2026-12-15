"""Utilities for converting Canvas HTML payloads into clean, token-efficient Markdown."""

import re

from bs4 import BeautifulSoup
from markdownify import markdownify as to_markdown

_STRIP_TAGS = ("script", "style", "noscript")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
_TRAILING_SPACE_RE = re.compile(r"[ \t]+\n")


def html_to_markdown(html: str | None, max_chars: int | None = None) -> str:
    """Convert raw Canvas HTML into clean Markdown.

    - Returns "" for None or whitespace-only input.
    - Strips <script>, <style>, and <noscript> subtrees before conversion.
    - Preserves headings (ATX # style), bullet lists, and links.
    - Collapses runs of 3+ blank lines into a single blank line.
    - Optionally truncates long output to max_chars with a truncation marker.
    """
    if not html or not html.strip():
        return ""

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all(_STRIP_TAGS):
        tag.decompose()

    markdown = to_markdown(str(soup), heading_style="ATX", bullets="-")
    markdown = _TRAILING_SPACE_RE.sub("\n", markdown)
    markdown = _MULTI_NEWLINE_RE.sub("\n\n", markdown).strip()

    if max_chars is not None and len(markdown) > max_chars:
        marker = "\n\n... [truncated]"
        cutoff = max(0, max_chars - len(marker))
        return markdown[:cutoff].rstrip() + marker

    return markdown
