# canvas-student-mcp

A lean, strictly **read-only** Model Context Protocol (MCP) server for students using Canvas LMS (e.g., UofT Quercus).

General-purpose Canvas MCP servers expose 100+ thin REST wrappers that crowd the model's context window and degrade tool selection. `canvas-student-mcp` exposes **10 workflow-shaped student tools**, **1 MCP resource**, and **2 study prompts**, following a **Summary + Detail** pattern: compact overviews for scanning, and full uncapped Markdown or locally cached files on demand.

## Architecture

```text
MCP Host (Antigravity / Claude Desktop / Course Learning Harness)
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

## Read-Only & Privacy Guarantees

- **GET-only HTTP client:** Canvas Personal Access Tokens do not have a server-side read-only scope, so `CanvasClient` only implements HTTP `GET` and exposes zero write methods.
- **Read-only MCP contract:** Every tool declares `ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True)`, enforced by automated tests.
- **Local `stdio` transport:** Runs locally on your machine; your token and grades never pass through a hosted third-party server.
- **Field allowlisting:** Tools drop noisy admin fields and strip author names/emails from announcements.

## Setup

Requires Python 3.12+ and [`uv`](https://docs.astral.sh/uv/).

```bash
uv sync
cp .env.example .env
```

Edit `.env` with your Canvas URL (e.g. `https://q.utoronto.ca`) and a Personal Access Token (**Account → Settings → Approved Integrations → + New Access Token**).

## Testing

All tests run 100% offline using `pytest` and `respx` HTTP mocks:

```bash
uv run pytest -v
```

### Interactive Testing with MCP Inspector

```bash
npx @modelcontextprotocol/inspector uv run --directory /path/to/canvas-student-mcp canvas-student-mcp
```

## Connecting to an MCP Host

Add to your MCP client configuration:

```json
{
  "mcpServers": {
    "canvas-student": {
      "command": "uv",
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
