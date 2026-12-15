# canvas-student-mcp

A lean, strictly **read-only** Model Context Protocol (MCP) server for students using Canvas LMS.

General-purpose Canvas MCP servers expose 100+ thin REST wrappers that crowd the model's context window and degrade tool selection. `canvas-student-mcp` exposes **10 workflow-shaped student tools**, **1 MCP resource**, and **2 study prompts**, following a **Summary + Detail** pattern: compact overviews for scanning, and full uncapped Markdown or locally cached files on demand.

## Architecture

```text
MCP Host (Claude Desktop / Antigravity / Cursor / Custom Agent)
        │  stdio (JSON-RPC)
        ▼
  server.py        Thin MCP adapter (10 Tools + 1 Resource + 2 Prompts)
        │
        ▼
  service.py       CanvasService (student workflows, MCP-agnostic)
        │
  ┌─────┴──────────────────┐
  ▼                        ▼
course_resolver.py     formatting.py
(lazy in-memory cache  (BeautifulSoup + markdownify
 + dept/number match)   HTML -> clean Markdown)
        │
        ▼
   client.py       GET-only httpx.AsyncClient
                   (Bearer auth, canvas-string-ids,
                    Semaphore(2) + 429 backoff, Link pagination)
        │
        ▼
 Canvas LMS REST API (/api/v1)
```

## Design Decisions

- **10 workflow tools instead of 100+ REST wrappers:** Reduces tool-schema context overhead and improves LLM tool-selection accuracy for student workflows.
- **Summary + Detail progressive disclosure:** `get_study_briefing` returns compact upcoming items and title-only announcements with IDs; detail tools (`get_assignment_details`, `get_course_announcements`, `fetch_canvas_file`) load full uncapped Markdown or cached PDFs only when needed.
- **Defense-in-depth read-only enforcement:** Because Canvas Personal Access Tokens do not offer a server-side read-only scope, `CanvasClient` only implements HTTP `GET`, exposes zero write methods, and automated contract tests fail CI if any tool omits `ToolAnnotations(readOnlyHint=True, destructiveHint=False)`.
- **Safe file downloads & privacy:** `fetch_canvas_file` strips the `Authorization: Bearer` header when following signed CDN/S3 download URLs, enforces a configurable size cap (default 25 MB), returns `local_path` + `sha256` for downstream indexing, and tools strip author PII from announcements.
- **University-agnostic course resolution:** `CourseResolver` lazily caches active courses in memory, parses leading department + course number while ignoring campus/term suffixes, and raises explicit ambiguity errors instead of silently guessing.

## Tools, Resources & Prompts

| Primitive | Name | Purpose |
| :--- | :--- | :--- |
| Tool | `list_my_courses` | Active courses with IDs, codes, names, and term labels |
| Tool | `get_course_syllabus` | Clean Markdown syllabus (+ up to 25 course files if inline syllabus is short/empty) |
| Tool | `get_study_briefing` | Upcoming planner items, missing submissions, and recent announcement titles (`1–30` days) |
| Tool | `get_course_modules` | Ordered course modules and items (lectures, files, pages, assignments) |
| Tool | `get_assignment_details` | Full uncapped Markdown instructions, rubric, and your submission status |
| Tool | `get_course_announcements` | Full uncapped Markdown announcements for one course |
| Tool | `get_my_grades_summary` | Overall scores across active courses, or per-assignment breakdown for one course |
| Tool | `list_course_files` | Course files with IDs, sizes, and `updated_at` timestamps |
| Tool | `get_course_page` | Course Homepage (Front Page) or linked Wiki Pages as Markdown (preserves tables & file links) |
| Tool | `fetch_canvas_file` | Downloads a file by ID (even if Files tab is 403) to local cache and returns `local_path` + `sha256` |
| Resource | `canvas://courses/{course}/syllabus` | Read-only Markdown syllabus document |
| Prompt | `study_plan` | Prioritized day-by-day plan from upcoming deadlines & announcements |
| Prompt | `exam_countdown` | Topic checklist weighted by syllabus, modules, and past grades |

## Setup

Requires Python 3.12+ and [`uv`](https://docs.astral.sh/uv/).

```bash
uv sync
cp .env.example .env
```

Edit `.env` with your Canvas base URL (e.g. `https://your-school.instructure.com`) and a Personal Access Token (**Account → Settings → Approved Integrations → + New Access Token**).

### Configuration

| Variable | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `CANVAS_BASE_URL` | Yes | — | Institution Canvas URL (`https://...`) |
| `CANVAS_API_TOKEN` | Yes | — | Canvas Personal Access Token (`SecretStr`) |
| `CANVAS_TIMEOUT_SECONDS` | No | `15.0` | HTTP request timeout in seconds |
| `CANVAS_MAX_CONCURRENT` | No | `2` | Max concurrent Canvas requests (avoids leaky-bucket penalties) |
| `CANVAS_MAX_ATTEMPTS` | No | `3` | Retry attempts on `429` rate limits |
| `CANVAS_CACHE_DIR` | No | `~/.cache/canvas-student-mcp` | Local cache directory for `fetch_canvas_file` |
| `CANVAS_MAX_FILE_BYTES` | No | `26214400` (25 MB) | Max downloadable file size |

## Testing

All 36 unit and contract tests run 100% offline using `pytest` and `respx` HTTP mocks:

```bash
uv run pytest -v
```

### Interactive Testing with MCP Inspector

```bash
npx @modelcontextprotocol/inspector uv run --directory /path/to/canvas-student-mcp canvas-student-mcp
```

## Connecting to an MCP Host

Add to your MCP client configuration (use the full path to `uv`, e.g. `~/.local/bin/uv`, if your GUI client does not inherit your shell `PATH`):

```json
{
  "mcpServers": {
    "canvas-student": {
      "command": "/path/to/uv",
      "args": [
        "run",
        "--directory",
        "/path/to/canvas-student-mcp",
        "canvas-student-mcp"
      ]
    }
  }
}
```

## License

MIT — see [LICENSE](LICENSE).
