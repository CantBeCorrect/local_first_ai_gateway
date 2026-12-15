"""Bounded public search against the Brave Search API."""

import json
from html import unescape
import re
from urllib.parse import urlsplit

import aiohttp

BRAVE_SEARCH_URL = "https://api.search.brave.com/res/v1/web/search"
RESULT_LIMIT = 6
MAX_RESPONSE_BYTES = 512 * 1024
HTTP_TIMEOUT = aiohttp.ClientTimeout(total=8)


def _plain_text(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    without_tags = re.sub(r"<[^<>]*>", " ", value)
    return " ".join(unescape(without_tags).split())[:limit]


def _source_link(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 1024 or any(c.isspace() for c in value):
        return ""
    try:
        url = urlsplit(value)
        if url.scheme in {"https", "http"} and url.hostname and url.username is None and url.password is None:
            return value
    except ValueError:
        pass
    return ""


async def async_search_web(session: aiohttp.ClientSession, raw_query: object, key: str) -> dict:
    query = " ".join(raw_query.split()) if isinstance(raw_query, str) else ""
    if not query or len(query) > 300:
        return {"ok": False, "error": "Use a public search query between 1 and 300 characters."}

    try:
        async with session.get(
            BRAVE_SEARCH_URL,
            params={"q": query, "count": RESULT_LIMIT, "text_decorations": "false", "result_filter": "web"},
            headers={"Accept": "application/json", "X-Subscription-Token": key},
            timeout=HTTP_TIMEOUT,
            allow_redirects=False,
        ) as response:
            if response.status in {401, 403}:
                return {"ok": False, "error": "Brave Search rejected the request. Check the API key and plan."}
            if response.status == 429:
                return {"ok": False, "error": "Brave Search rate limit reached. Try again later."}
            if response.status != 200:
                return {"ok": False, "error": "Brave Search is unavailable. Try again later."}
            body = bytearray()
            async for chunk in response.content.iter_chunked(16 * 1024):
                body.extend(chunk)
                if len(body) > MAX_RESPONSE_BYTES:
                    raise ValueError("response too large")
        payload = json.loads(body)
        if not isinstance(payload, dict):
            raise ValueError("invalid search payload")
        web = payload.get("web")
        if web is None:
            web = {}
        elif not isinstance(web, dict):
            raise ValueError("invalid search payload")
        entries = web.get("results")
        if entries is None:
            entries = []
        elif not isinstance(entries, list):
            raise ValueError("invalid search results")
    except (aiohttp.ClientError, TimeoutError, ValueError, RecursionError):
        return {"ok": False, "error": "Brave Search is unavailable. Try again later."}

    results = []
    seen = set()
    for item in entries:
        if not isinstance(item, dict):
            continue
        title = _plain_text(item.get("title"), 240)
        link = _source_link(item.get("url"))
        if title and link and link not in seen:
            seen.add(link)
            results.append({"title": title, "url": link, "snippet": _plain_text(item.get("description"), 400)})
            if len(results) >= RESULT_LIMIT:
                break
    return {"ok": True, "results": results}
