"""GET-only async HTTP client for the Canvas LMS REST API."""

import asyncio
from typing import Any

import httpx

from canvas_student_mcp.config import Settings


class CanvasAPIError(Exception):
    """Raised when the Canvas API returns an error response."""

    def __init__(self, status_code: int, message: str) -> None:
        """Store the HTTP status code and human-readable error message.

        Also call super().__init__ with a clear formatted message.
        """
        self.status_code = status_code
        self.message = message

        super().__init__(f"Canvas API error ({status_code}): {message}")


class CanvasClient:
    """Read-only (GET-only) async client for Canvas LMS.

    Handles Bearer auth, string-ID headers, concurrency throttling,
    429 rate-limit retries, and Link-header pagination.
    """
    
    # Maybe should move max_concurrent to a CONFIG var
    def __init__(self, settings: Settings) -> None:
        """Initialize the concurrency semaphore and underlying httpx.AsyncClient.

        Configure AsyncClient with:
        - base_url: settings.api_base_url
        - headers: Authorization Bearer token + Accept application/json+canvas-string-ids
        - timeout: 15.0 seconds
        """
        
        self._semaphore: asyncio.Semaphore = asyncio.Semaphore(settings.canvas_max_concurrent)
        self._max_attempts: int = settings.canvas_max_attempts
        self._timeout: float = settings.canvas_timeout_seconds
        self._client: httpx.AsyncClient = httpx.AsyncClient(base_url = settings.api_base_url,
                                            headers = {"Authorization": f"Bearer {settings.canvas_api_token.get_secret_value()}",
                                                        "Accept": "application/json+canvas-string-ids"},
                                            timeout = settings.canvas_timeout_seconds)

    async def __aenter__(self) -> "CanvasClient":
        """Enter the async context manager and return self."""
        return self

    async def __aexit__(self, *args: object) -> None:
        """Close the underlying httpx.AsyncClient cleanly on exit."""
        await self._client.aclose()

    async def _request_get(
        self,
        path_or_url: str,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        """Send a single GET request with semaphore throttling and 429 retry.

        Behavior:
        - Up to 3 attempts total.
        - Acquire self._semaphore before calling self._client.get(...).
        - On 429: honor Retry-After if present, else sleep 2**attempt seconds and retry.
        - On 401: raise CanvasAPIError(401, "Invalid or expired Canvas API token").
        - On 404: raise CanvasAPIError(404, f"Resource not found: {path_or_url}").
        - On any other status >= 400: raise CanvasAPIError with status and truncated body.
        - Otherwise return the httpx.Response.
        """
        for attempt in range(self._max_attempts):
            async with self._semaphore:
                response = await self._client.get(path_or_url, params=params)

                if response.status_code == 429:
                    if attempt < self._max_attempts - 1:
                        retry_after = response.headers.get("Retry-After")
                        delay = (
                            float(retry_after)
                            if retry_after and retry_after.replace(".", "", 1).isdigit()
                            else float(2**attempt)
                        )
                        await asyncio.sleep(delay)
                        continue
                    raise CanvasAPIError(429, "Rate limited by Canvas API after retries")

            if response.status_code == 401:
                raise CanvasAPIError(401, "Invalid or expired Canvas API token")

            if response.status_code == 404:
                raise CanvasAPIError(404, f"Resource not found: {path_or_url}")

            if response.status_code >= 400:
                raise CanvasAPIError(response.status_code, response.text[:200])

            return response

        raise CanvasAPIError(429, "Rate limited by Canvas API after retries")

    async def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        """Fetch a single JSON resource via GET and return the parsed payload."""
        response = await self._request_get(path, params=params)
        return response.json()

    async def get_paginated(
        self,
        path: str,
        params: dict[str, Any] | None = None,
    ) -> list[Any]:
        """Fetch all pages of a list endpoint by following Link rel='next' headers.

        Behavior:
        - Copy params and default per_page=100.
        - Loop while there is a next URL, extending a combined list with response.json().
        - Clear params to None after page 1 (next URLs already contain query params).
        - Read the next URL from response.links.get("next").
        """
        query: dict[str, Any] | None = dict(params or {})
        query.setdefault("per_page", 100)

        url: str | None = path
        items: list[Any] = []

        while url is not None:
            response = await self._request_get(url, params=query)
            page_data = response.json()
            if not isinstance(page_data, list):
                raise CanvasAPIError(
                    response.status_code,
                    f"Expected list payload for paginated endpoint {path}",
                )
            items.extend(page_data)
            query = None
            next_link = response.links.get("next")
            url = next_link["url"] if next_link else None

        return items

    async def download_bytes(self, url: str, max_bytes: int) -> bytes:
        """Download a Canvas signed file URL via GET without leaking Bearer auth to S3/CDN."""
        async with self._semaphore:
            async with httpx.AsyncClient(
                timeout=max(self._timeout, 30.0),
                follow_redirects=True,
            ) as download_client:
                async with download_client.stream("GET", url) as response:
                    if response.status_code >= 400:
                        raise CanvasAPIError(
                            response.status_code,
                            f"Failed to download file from {url}",
                        )
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > max_bytes:
                            raise CanvasAPIError(
                                413,
                                f"File exceeds maximum allowed size ({max_bytes} bytes).",
                            )
                        chunks.append(chunk)
                    return b"".join(chunks)
