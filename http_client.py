"""Production: Async HTTP Client with Retry"""
import asyncio
from typing import Any

import aiohttp


class AsyncHTTPClient:
    def __init__(self, base_url: str = "", timeout: int = 30, retries: int = 3):
        """Create an async HTTP client with a base URL, a total request timeout (default 30s), and a retry count (default 3)."""
        self.base_url = base_url
        self.timeout = aiohttp.ClientTimeout(total=timeout)
        self.retries = retries
        self._session: aiohttp.ClientSession | None = None
    
    async def _get_session(self) -> aiohttp.ClientSession:
        """Return the shared aiohttp session, creating it with the configured timeout if none exists or it was closed."""
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=self.timeout)
        return self._session
    
    async def _request_with_retry(self, method: str, url: str, **kwargs) -> dict[Any, Any]:
        """Perform an async HTTP request with retries: return the parsed JSON body, retry with exponential backoff on failure, and re-raise after the final attempt."""
        for attempt in range(self.retries):
            try:
                async with await self._get_session() as session, session.request(method, url, **kwargs) as resp:
                        resp.raise_for_status()
                        return await resp.json()
            except Exception:
                if attempt == self.retries - 1:
                    raise
                await asyncio.sleep(2 ** attempt)
        return {}
    
    async def get(self, path: str, **kwargs) -> dict[Any, Any]:
        """GET the given path (joined to the base URL unless already absolute) and return the parsed JSON response."""
        url = f"{self.base_url}{path}" if not path.startswith("http") else path
        return await self._request_with_retry("GET", url, **kwargs)
    
    async def post(self, path: str, **kwargs) -> dict[Any, Any]:
        """POST to the given path (joined to the base URL unless already absolute) and return the parsed JSON response."""
        url = f"{self.base_url}{path}" if not path.startswith("http") else path
        return await self._request_with_retry("POST", url, **kwargs)
    
    async def close(self):
        """Close the shared aiohttp session if it is open."""
        if self._session and not self._session.closed:
            await self._session.close()

# Usage: client = AsyncHTTPClient("https://api.example.com")