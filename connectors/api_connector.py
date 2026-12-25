"""
REST API connector — httpx with Bearer / API key / Basic auth support.
Handles paginated responses automatically using a configurable pagination key.
"""

from __future__ import annotations

import asyncio
import json
from functools import partial
from typing import Any
from urllib.parse import urlparse

import httpx
import pandas as pd

from agents.errors import IngestionError
from connectors import base
from connectors.base import (FETCH_DEADLINE_S, BodyTooLarge, DataConnector, JsonTooLarge,
                             bounded_json, capped_body, cursor_problem, public_client,
                             truncation_note)
from connectors.csv_connector import read_untrusted

MAX_PAGES = 20          # safety cap to prevent infinite pagination loops
PAGE_SIZE = 1000
MAX_RECORDS = 100_000   # hard ceiling across all pages to prevent OOM
MAX_LOAD_BYTES = 50 * 2**20   # every page's body together, as the upload cap


def _http_url(url: str) -> None:
    """An http(s) URL with a host; which hosts may be fetched is the guarded client's rule
    (`public_client`, checked at each connection: 5.8b moved it there, the check here was
    followed by a second lookup)."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Only http(s) URLs are allowed (got scheme '{parsed.scheme}').")
    if not parsed.hostname:
        raise ValueError("URL is missing a hostname.")


def _status(response: httpx.Response) -> None:
    """Any answer but a success as a message without the URL (httpx's own quotes it, and a URL
    can carry a key). A redirect isn't followed (5.8b audit: it read as 'reachable', then its
    empty body as JSON)."""
    if response.is_redirect:
        raise ValueError(f"The API redirected (HTTP {response.status_code}): use the URL it "
                         "redirects to.")
    if not response.is_success:
        raise ValueError(f"The API answered HTTP {response.status_code} "
                         f"({response.reason_phrase}).")


async def _body(client: httpx.AsyncClient, url: str, headers: dict, budget: int) -> bytes:
    """One page's body, read up to what the load has left of MAX_LOAD_BYTES as it arrives (5.8b
    audit: the whole answer was read before any cap; then each page had its own, 20 of them a
    gigabyte). Parsed only in the reader's child (1b-3d-3)."""
    async with client.stream("GET", url, headers=headers) as response:
        _status(response)
        try:
            return await capped_body(response, budget)
        except BodyTooLarge:
            raise ValueError("The API's answers are larger than "
                             f"{MAX_LOAD_BYTES // 2**20} MB in all.") from None


# ── In the reader's child (1b-3d-3): an untrusted server's JSON parsed under its limits ───────
# In process, 45 MB of `[{},…]` was +957 MB in the worker (U22), and the separator count that
# bounded it refused ordinary text full of `:` (R13). Each page's child sends back only its record
# count and next link; one last child parses every page and builds the frame once (per-page frames
# concatenated change dtypes: None then ints is object, True then 1 is int64).

_ADVICE = ("Ask the API for fewer records per page, or point the source at a narrower query or "
           "endpoint.")


def _decode(body: bytes, decode) -> Any:
    """One page's JSON, in JSON's own encodings (UTF-8, -16, -32, as json.loads detects them);
    its refusal in the API's words. Only the decode is caught: anything else stays our bug."""
    try:
        return decode(body.decode(json.detect_encoding(body), "surrogatepass"))
    except JsonTooLarge as exc:
        raise IngestionError("api", f"The API's answers hold more than {exc.limit:,} values in "
                             "all, past what can be read.") from None
    except (ValueError, RecursionError):   # not JSON (a UnicodeDecodeError is one), or nested
        raise IngestionError("api", "The API's answer isn't JSON.") from None   # past the depth


def _page_target(body: bytes, _suffix: str, *, key: str | None, followed: frozenset,
                 limit: int) -> tuple[pd.DataFrame, dict]:
    """A page, parsed in the child: its records counted, its next link judged by the one cursor
    rule (P58-75: no next is the end; one that isn't text is no link; one back at a page read is a
    loop). Only (count, next, problem) leave the child, never the page."""
    data = _decode(body, bounded_json(limit, count_separators=False))
    if not isinstance(data, dict):   # a bare list (or a scalar) has no next page
        nxt = None
    elif key:
        nxt = data.get(key)
    else:
        links = data.get("links")   # only an object's `next` is a link (a list: the API's shape)
        nxt = data.get("next") or data.get("next_url") or (
            links.get("next") if isinstance(links, dict) else None)
    # (an empty or absent next is the REST end of data, by convention; Stripe and Shopify say
    # "more" apart from the cursor, so there a missing one is refused)
    problem = cursor_problem(set(followed), nxt) if nxt else None
    return pd.DataFrame(), {"records": len(_records(data) or []),
                            "next": nxt if nxt and problem is None else None, "problem": problem}


def _load_target(kept: bytes, _suffix: str, *, limit: int, cap: int) -> tuple[pd.DataFrame, dict]:
    """Every kept page, parsed in the child with one budget of values across them (as the load
    always counted), its records cut at `cap` and normalized once: today's frame by construction."""
    decode = bounded_json(limit, count_separators=False)
    records: list = []
    for body in _unframed(kept):
        records.extend(_records(_decode(body, decode)) or [])
    records = records[:cap]
    # a list of numbers or lists is the API's shape, never our bug (json_normalize's TypeError,
    # said as "the data-loading step stopped unexpectedly" before 1b-3d-3)
    if (odd := next((r for r in records if not isinstance(r, dict | None)), None)) is not None:
        raise IngestionError("api shape", "The API's answer lists "
                             f"{type(odd).__name__} values, not records (JSON objects).")
    return (pd.json_normalize(records) if records else pd.DataFrame()), {}


def _framed(body: bytes) -> bytes:
    return len(body).to_bytes(8, "big") + body


def _unframed(kept: bytes):
    at = 0
    while at < len(kept):
        n = int.from_bytes(kept[at:at + 8], "big")
        yield kept[at + 8:at + 8 + n]
        at += 8 + n


async def _off_the_clock(deadline: asyncio.Timeout, read):
    """A child read with `deadline` (FETCH_DEADLINE_S, the network's) stopped meanwhile: its wait
    in the reader's queue behind an upload is never "the API didn't finish"."""
    loop = asyncio.get_running_loop()
    left = deadline.when() - loop.time()
    if left <= 0:   # spent before the read began (no await saw it): the API's, said now, never
        raise TimeoutError   # lost in a reschedule into the past as the block exits
    deadline.reschedule(None)
    try:
        return await _ours(read)
    finally:
        deadline.reschedule(loop.time() + left)


async def _ours(read):
    """A child read of the API's bytes: a TimeoutError from it (an ETIMEDOUT OSError is one) is
    our bug, never "the API didn't finish": no deadline of the network's runs while it reads."""
    try:
        return await read
    except TimeoutError as exc:
        raise RuntimeError(f"the reader timed out reading the API's answer: {exc!r}") from exc


_RECORD_KEYS = ("data", "results", "items", "records")


def _records(data: Any, nested: bool = True) -> list | None:
    """The records in one response: a list; the list under a usual key ({"data": [...]}); the one
    list of objects under any key ({"orders": [...]}); or any of those one level down
    ({"data": {"items": [...]}})."""
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        return None
    for key in _RECORD_KEYS:
        if isinstance(data.get(key), list):
            return data[key]
    lists = [v for v in data.values()
             if isinstance(v, list) and v and all(isinstance(r, dict) for r in v)]
    if len(lists) == 1:
        return lists[0]
    if nested:
        for v in data.values():
            if (found := _records(v, nested=False)) is not None:
                return found
    return None


class APIConnector(DataConnector):
    def _build_headers(self) -> dict[str, str]:
        auth_type = (self.config.auth_type or "").lower()
        auth_value = self.config.auth_value or ""
        headers: dict[str, str] = {"Accept": "application/json"}

        if auth_type == "bearer":
            headers["Authorization"] = f"Bearer {auth_value}"
        elif auth_type == "api_key":
            headers[self.config.api_key_header or "X-API-Key"] = auth_value
        elif auth_type == "basic":
            import base64
            encoded = base64.b64encode(auth_value.encode()).decode()
            headers["Authorization"] = f"Basic {encoded}"

        return headers

    def _note(self, text: str) -> None:
        """A note on how this load read the source, beside the others (never over one)."""
        self.read_info.setdefault("notes", []).append(text)

    async def _read(self) -> pd.DataFrame:
        self.read_info = {}   # this load's notes only, first: a refused URL keeps none (round 3)
        url = self.config.url
        if not url:
            raise ValueError("url is required for API connector")
        _http_url(url)

        headers = self._build_headers()

        # Redirects aren't followed; a next-page URL from the body is a new connection, checked
        # by the client like the first. One deadline for every page (5.8b review: the timeout is
        # per read, so a trickling server held a worker without end)
        # the run's errors are typed here, at the source's one boundary, so the user reads them
        # (5.8b audit pass 2: an untyped one became "the data-loading step stopped unexpectedly")
        limit = base._MAX_JSON_VALUES   # read here: a forkserver child never sees a change of it
        try:
            kept, total, next_url = await self._pages(url, headers, limit)
        except TimeoutError:
            raise IngestionError("api slow", f"The API didn't finish within {FETCH_DEADLINE_S} s."
                                 ) from None
        except ValueError as exc:   # ours: a status, a refused host, a cap, a next that's no link
            raise IngestionError("api", str(exc)) from None
        except (httpx.HTTPError, httpx.InvalidURL) as exc:   # the class, never the URL
            raise IngestionError("api unreachable", "The API couldn't be reached "
                                 f"({type(exc).__name__}).") from None

        if not total:
            return pd.DataFrame()
        # the frame built once, in the child, past any deadline of the network's
        frame, _ = await _ours(read_untrusted(bytes(kept), ".json", advice=_ADVICE,
                                              _target=partial(_load_target, limit=limit,
                                                              cap=MAX_RECORDS)))
        if next_url or total > MAX_RECORDS:   # stopped at a cap, not at the last page
            self._note(truncation_note(   # beside any note the paging left (a loop, a host)
                min(total, MAX_RECORDS), None,
                f"an API load stops at {MAX_PAGES} pages or {MAX_RECORDS:,} records"))
        return frame

    async def _pages(self, url: str, headers: dict,
                     limit: int) -> tuple[bytearray, int, str | None]:
        """Every page's body up to the caps (each framed, for the frame's one read), their records
        counted, and the next page's URL if a cap stopped it. Each page is parsed in the reader's
        child, off the network's deadline (`_off_the_clock`)."""
        kept, total = bytearray(), 0
        origin = urlparse(url)[:2]   # scheme and host: the credential goes nowhere else
        budget = MAX_LOAD_BYTES
        async with asyncio.timeout(FETCH_DEADLINE_S) as deadline, \
                public_client(timeout=30) as client:
            page = 1
            next_url: str | None = url
            followed = {url}

            while next_url and page <= MAX_PAGES and total < MAX_RECORDS:
                _http_url(next_url)
                if urlparse(next_url)[:2] != origin:
                    # a next page elsewhere, or on plain http, would be sent the API's key (5.8b
                    # audit pass 2): not followed, and said
                    self._note("A next page on another host (or not https) wasn't followed: the "
                               "API's key is only sent to the address you gave.")
                    return kept, total, None
                body = await _body(client, next_url, headers, budget)
                budget -= len(body)
                _, got = await _off_the_clock(deadline, read_untrusted(
                    body, ".json", advice=_ADVICE, _target=partial(
                        _page_target, key=self.config.pagination_key,
                        followed=frozenset(followed), limit=limit)))
                kept += _framed(body)
                total += got["records"]
                next_url = got["next"]
                # the one cursor rule, judged in the child: a next that isn't text is no link (a
                # page number, a link object); one back to a page already read stops there, every
                # page read once kept and said (refusing the load lost them all)
                if got["problem"] == "missing":
                    raise ValueError("The API's next page isn't a link (it's a number or an object).")
                if got["problem"] == "repeated":
                    self._note("The API's next link pointed back at a page already read; "
                               "loading stopped there.")
                    return kept, total, None
                if next_url:
                    followed.add(next_url)
                page += 1
        return kept, total, next_url

    async def test_connection(self) -> tuple[bool, str]:
        url = self.config.url
        if not url:
            return False, "url not provided"
        try:
            _http_url(url)
            async with asyncio.timeout(FETCH_DEADLINE_S), public_client(timeout=10) as client, \
                    client.stream("GET", url, headers=self._build_headers()) as response:
                _status(response)   # the status is the answer: no body is read
            return True, f"API reachable (HTTP {response.status_code})"
        except TimeoutError:
            return False, f"The API didn't answer within {FETCH_DEADLINE_S} s."
        except ValueError as e:   # ours: the URL, the host refused, an error status
            return False, str(e)
        except (httpx.HTTPError, httpx.InvalidURL) as e:   # its class names it, never the URL
            return False, f"The API couldn't be reached ({type(e).__name__})."
