"""Small HTTP helpers with retries and clear error messages."""
import asyncio

import aiohttp


class HttpError(Exception):
    pass


async def _request(session, method, url, params=None, json_body=None, retries=2, timeout=10, as_text=False):
    last = None
    for attempt in range(retries + 1):
        try:
            async with session.request(
                method, url, params=params, json=json_body,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as r:
                if r.status == 451:
                    raise HttpError(f"HTTP 451 (blocked in this region): {url}")
                if r.status >= 400:
                    raise HttpError(f"HTTP {r.status}: {url}")
                if as_text:
                    return await r.text()
                return await r.json(content_type=None)
        except HttpError as e:
            last = e
            if "451" in str(e):
                break  # retrying will not help
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            last = HttpError(f"{type(e).__name__} for {url}")
        await asyncio.sleep(0.5 * (attempt + 1))
    raise last


async def get_json(session, url, params=None, **kw):
    return await _request(session, "GET", url, params=params, **kw)


async def get_text(session, url, params=None, **kw):
    return await _request(session, "GET", url, params=params, as_text=True, **kw)


async def post_json(session, url, body, **kw):
    return await _request(session, "POST", url, json_body=body, **kw)
