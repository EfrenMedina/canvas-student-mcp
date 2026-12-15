"""Offline unit tests for CanvasClient using pytest and respx."""

import asyncio

import httpx
import pytest
import respx

from canvas_student_mcp.client import CanvasAPIError, CanvasClient
from canvas_student_mcp.config import Settings


@pytest.fixture
def test_settings() -> Settings:
    """Return a Settings instance pointing to a dummy Canvas URL and token."""
    return Settings(
        canvas_base_url="https://canvas.test",
        canvas_api_token="test-secret-token",
    )


@pytest.mark.asyncio
@respx.mock
async def test_get_sends_auth_and_string_id_headers(test_settings: Settings) -> None:
    """Verify GET sends Authorization Bearer and canvas-string-ids Accept headers."""
    route = respx.get("https://canvas.test/api/v1/users/self/profile").mock(
        return_value=httpx.Response(200, json={"id": "42", "name": "Efren"})
    )

    async with CanvasClient(test_settings) as client:
        data = await client.get("/users/self/profile")

    assert data == {"id": "42", "name": "Efren"}
    assert route.called
    sent_headers = route.calls.last.request.headers
    assert sent_headers["Authorization"] == "Bearer test-secret-token"
    assert sent_headers["Accept"] == "application/json+canvas-string-ids"


@pytest.mark.asyncio
@respx.mock
async def test_get_paginated_follows_next_links(test_settings: Settings) -> None:
    """Verify get_paginated follows Link rel='next' headers and combines all pages."""
    page_2_url = "https://canvas.test/api/v1/courses?page=2&per_page=100"

    respx.get(
        "https://canvas.test/api/v1/courses",
        params={"enrollment_state": "active", "per_page": "100"},
    ).mock(
        return_value=httpx.Response(
            200,
            json=[{"id": "1", "course_code": "MAT237"}],
            headers={"Link": f'<{page_2_url}>; rel="next"'},
        )
    )
    respx.get(page_2_url).mock(
        return_value=httpx.Response(
            200,
            json=[{"id": "2", "course_code": "CSC236"}],
        )
    )

    async with CanvasClient(test_settings) as client:
        courses = await client.get_paginated(
            "/courses", params={"enrollment_state": "active"}
        )

    assert courses == [
        {"id": "1", "course_code": "MAT237"},
        {"id": "2", "course_code": "CSC236"},
    ]


@pytest.mark.asyncio
@respx.mock
async def test_401_raises_canvas_api_error(test_settings: Settings) -> None:
    """Verify a 401 response raises CanvasAPIError with status_code == 401."""
    respx.get("https://canvas.test/api/v1/courses").mock(
        return_value=httpx.Response(401, text="Unauthorized")
    )

    async with CanvasClient(test_settings) as client:
        with pytest.raises(CanvasAPIError) as exc_info:
            await client.get("/courses")

    assert exc_info.value.status_code == 401


@pytest.mark.asyncio
@respx.mock
async def test_404_raises_canvas_api_error(test_settings: Settings) -> None:
    """Verify a 404 response raises CanvasAPIError with status_code == 404."""
    respx.get("https://canvas.test/api/v1/courses/999").mock(
        return_value=httpx.Response(404, text="Not Found")
    )

    async with CanvasClient(test_settings) as client:
        with pytest.raises(CanvasAPIError) as exc_info:
            await client.get("/courses/999")

    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
@respx.mock
async def test_429_retries_then_succeeds(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify a 429 response retries and succeeds on the next attempt (without real sleeping)."""
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    route = respx.get("https://canvas.test/api/v1/courses").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "1.5"}),
            httpx.Response(200, json=[{"id": "1"}]),
        ]
    )

    async with CanvasClient(test_settings) as client:
        data = await client.get("/courses")

    assert data == [{"id": "1"}]
    assert route.call_count == 2
    assert slept == [1.5]


@pytest.mark.asyncio
@respx.mock
async def test_429_exhausted_raises_canvas_api_error(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify repeated 429 responses raise CanvasAPIError(429) after 3 attempts."""
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    route = respx.get("https://canvas.test/api/v1/courses").mock(
        return_value=httpx.Response(429)
    )

    async with CanvasClient(test_settings) as client:
        with pytest.raises(CanvasAPIError) as exc_info:
            await client.get("/courses")

    assert exc_info.value.status_code == 429
    assert route.call_count == 3
    assert slept == [1.0, 2.0]
