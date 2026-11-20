#!/usr/bin/env python3
"""
CiNii Research and CiNii Books client (National Institute of Informatics, NII).

Python 3 standard library only. Works as a library and as a small command line tool.
Run the examples from the repository root:

    python3 cinii-research/scripts/cinii_research.py search 儒学
    python3 cinii-research/scripts/cinii_research.py search --type articles --title 経済倫理と儒学
    python3 cinii-research/scripts/cinii_research.py search --type researchers 儒学
    python3 cinii-research/scripts/cinii_research.py record 1520572357593323264 --title 経済倫理と儒学
    python3 cinii-research/scripts/cinii_research.py books 日本儒學年表
    python3 cinii-research/scripts/cinii_research.py book BN03966690
    python3 cinii-research/scripts/cinii_research.py holders BN03966690
    python3 cinii-research/scripts/cinii_research.py library FA001007

Add --json for machine output, --raw to include the original response text.

Application ID (appid): NII's rules say API users must register for a free appid
(https://support.nii.ac.jp/en/cinii/api/developer). Put yours in the environment
variable CINII_APPID. If it is not set, the client prints one note and sends the
request without it. The appid is never printed; it is shown as appid=***.
"""

from __future__ import annotations

import argparse
import email.utils
import functools
import http.client
import json
import math
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional
from urllib.error import HTTPError, URLError

VERSION = "1.0.0"
DEFAULT_USER_AGENT = f"humanities-skills/cinii-research/{VERSION} (+https://github.com/kltng/humanities-skills)"
RESEARCH_BASE = "https://cir.nii.ac.jp"
BOOKS_BASE = "https://ci.nii.ac.jp"
APPID_ENV = "CINII_APPID"
REGISTER_URL = "https://support.nii.ac.jp/en/cinii/api/developer"
APPID_NOTE = (f"NII asks API users to register a free application ID (appid): {REGISTER_URL}. "
              f"Set {APPID_ENV} to use yours.")

V1_TYPES = ("all", "articles", "books", "dissertations", "data", "projects")
V2_ONLY_TYPES = ("researchers", "projectsAndProducts")
ALL_TYPES = V1_TYPES + V2_ONLY_TYPES

RETRY_WAITS = (5.0, 15.0, 45.0)   # used when the server gives no valid Retry-After
MAX_RETRIES = 3                   # retries after the first request (429 and 503 only)
WAIT_BUDGET = 90.0                # total seconds (retry waits + spacing waits) in one call
MAX_RETRY_DIGITS = 12             # longer Retry-After numbers cannot be a real date: "too long to wait"

EMPTY_MSG = "empty response, cause unknown"

# Process-wide state: one lock so that only one request runs at a time (in every
# client of this process), the time of the last request, and the one-time appid note.
_LOCK = threading.RLock()
_SHARED = {"last": None, "clock": None}
_APPID_NOTE_SHOWN = False


class _ShapeError(Exception):
    """The answer was JSON, but not the shape this endpoint should return."""


# ── small helpers ───────────────────────────────────────────────

def parse_retry_after(value: Optional[str], now: Optional[datetime] = None) -> Optional[float]:
    """Seconds to wait from a Retry-After header (ASCII decimal seconds or HTTP date).

    None if absent or invalid (then the normal backoff is used); math.inf if the
    number is too long to be any representable date.
    """
    if value is None:
        return None
    v = str(value).strip()
    if not v:
        return None
    if re.fullmatch(r"[0-9]+", v):
        digits = v.lstrip("0") or "0"
        if len(digits) > MAX_RETRY_DIGITS:     # compare by length: never convert huge strings
            return math.inf
        return float(int(digits))
    if not v.isascii():
        return None
    try:
        when = email.utils.parsedate_to_datetime(v)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    return max(0.0, (when - now).total_seconds())


def _retry_at(wait: Optional[float]) -> str:
    """ISO time when a retry is allowed, or 'unknown' if it cannot be represented."""
    if wait is None or not math.isfinite(wait):
        return "unknown"
    try:
        return (datetime.now(timezone.utc) + timedelta(seconds=wait)).isoformat(timespec="seconds")
    except (OverflowError, ValueError):
        return "unknown"


def _mask_text(text: str, appid: str) -> str:
    """Hide an appid in text: its value (plain or URL-encoded) and any appid=... parameter."""
    if appid:
        text = text.replace(appid, "***")
        text = text.replace(urllib.parse.quote(appid, safe=""), "***")
    return re.sub(r"(?i)(appid=)[^&\s\"'<>]+", r"\1***", text)


def _strip_appid(url: Optional[str]) -> Optional[str]:
    """Remove any appid parameter from a URL meant for people (permalinks etc.)."""
    if not url or "appid" not in url.lower():
        return url
    parts = urllib.parse.urlsplit(url)
    query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
             if k.lower() != "appid"]
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))


def _as_list(value: Any) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _text(value: Any, prefer: tuple = ("ja", None, "en")) -> Optional[str]:
    """A plain string from a JSON-LD value: str, {"@value"}, or a list of those."""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        v = value.get("@value", value.get("@id"))
        return None if v is None else str(v)
    if isinstance(value, list):
        vals = [v for v in value if v is not None]
        for lang in prefer:
            for v in vals:
                if isinstance(v, str) and lang is None:
                    return v
                if isinstance(v, dict) and v.get("@language") == lang and v.get("@value") is not None:
                    return str(v["@value"])
        for v in vals:
            t = _text(v)
            if t:
                return t
    return None


def _first_value(*values: Any) -> Optional[str]:
    """First non-empty plain value from several fields (each may be a list)."""
    for value in values:
        for v in _as_list(value):
            t = _text(v)
            if t not in (None, "", "None"):
                return t
    return None


def _id_of(value: Any) -> Optional[str]:
    if isinstance(value, dict):
        return value.get("@id")
    if isinstance(value, str):
        return value
    return None


def _last_segment(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    path = urllib.parse.urlparse(url).path.rstrip("/")
    seg = path.rsplit("/", 1)[-1]
    if seg.endswith(".json"):
        seg = seg[:-5]
    return seg or None


def _to_int(value: Any) -> Optional[int]:
    """Whole number from an int or a string of ASCII digits ("1_0", "²", "-1" → None)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value.strip()):
        return int(value.strip())
    return None


def _user_int(value: Any) -> Optional[int]:
    """Whole number typed by a user: an int, or decimal digits in any script ("２" → 2).

    Rejects "1_0", "²", "-1", "" and anything longer than 7 digits (far above every limit).
    The caller sends the result as a plain ASCII number.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        s = value.strip()
        if s.isdecimal() and len(s) <= 7:
            return int(s)
    return None


def _add_link(links: list, role: str, url: Optional[str]) -> None:
    url = _strip_appid(url)
    if url and not any(l["url"] == url and l["role"] == role for l in links):
        links.append({"role": role, "url": url})


def _add_id(ids: list, typ: str, value: Any) -> None:
    if value is None or value == "":
        return
    entry = {"type": typ, "value": str(value)}
    if entry not in ids:
        ids.append(entry)


def crid_of(value: str) -> str:
    """'https://cir.nii.ac.jp/crid/123.json' or '123' → '123'."""
    value = (value or "").strip()
    seg = _last_segment(value) if "/" in value else value
    if not seg or not seg.isdigit():
        raise ValueError(f"Not a CiNii Research ID (CRID): {value!r}")
    return seg


def identifier(item: dict, typ: str) -> Optional[str]:
    """First identifier of a type ('NCID', 'DOI', 'NAID', 'ISSN', ...) in a normalised item."""
    for i in item.get("identifiers", []):
        if i["type"].upper() == typ.upper():
            return i["value"]
    return None


def follow_links(item: dict) -> list:
    """Where a researcher can go next from a normalised item (no network calls, no appid)."""
    out = []
    doi, naid, ncid = identifier(item, "DOI"), identifier(item, "NAID"), identifier(item, "NCID")
    issn = identifier(item, "ISSN") or identifier(item, "PISSN")
    if doi:
        out.append({"via": "DOI", "value": doi, "url": f"https://doi.org/{doi}"})
    if naid:
        out.append({"via": "NAID", "value": naid, "url": f"https://ci.nii.ac.jp/naid/{naid}",
                    "note": "old CiNii Articles ID; redirects to the CiNii Research page"})
    if ncid:
        out.append({"via": "NCID", "value": ncid, "url": f"{BOOKS_BASE}/ncid/{ncid}",
                    "next": f"holders {ncid}  (which libraries hold it)"})
    if issn and not ncid:
        out.append({"via": "ISSN", "value": issn, "next": f"books --issn {issn.replace('-', '')}  (journal NCID)"})
    return out


def _library_item(url: Optional[str], name: Optional[str], links: list, provider: str) -> dict:
    """A library row with the common item fields plus library_id and name."""
    fa = _last_segment(url)
    return {"source_id": fa, "library_id": fa, "title": name, "name": name, "creators": [],
            "date": None, "identifiers": [{"type": "FANO", "value": fa}] if fa else [],
            "links": links, "provider": provider, "status": "ok"}


def _public(fn: Callable) -> Callable:
    """Output boundary of every public call: mask the appid in results and in ValueError text."""
    @functools.wraps(fn)
    def wrapper(self: "CiNiiClient", *args: Any, **kwargs: Any) -> Any:
        try:
            result = fn(self, *args, **kwargs)
        except ValueError as e:
            raise ValueError(self.mask(str(e))) from None
        return self.sanitize(result)
    return wrapper


# ── the client ──────────────────────────────────────────────────

class CiNiiClient:
    """Client for CiNii Research (cir.nii.ac.jp) and CiNii Books (ci.nii.ac.jp).

    Every public method returns plain dicts. Search-like calls return an envelope:
    {status, total, start, count, items, error?, raw?, request_url, source}
    with status one of ok / zero / unavailable / rate_limited / error.
    """

    def __init__(self, appid: Optional[str] = None, user_agent: str = DEFAULT_USER_AGENT,
                 min_interval: float = 1.0, timeout: float = 30.0,
                 max_retries: int = MAX_RETRIES, wait_budget: float = WAIT_BUDGET,
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic,
                 stderr: Any = None):
        self._appid = appid if appid is not None else os.environ.get(APPID_ENV, "")
        self._appid = (self._appid or "").strip()
        self._ua = user_agent
        self._min_interval = min_interval
        self._timeout = timeout
        self._max_retries = max_retries
        self._wait_budget = wait_budget
        self._sleep = sleep
        self._clock = clock
        self._stderr = stderr

    # ── appid policy (owner decision C1: use if set, else warn once and go on) ──

    def _appid_params(self) -> dict:
        """The ONE place where the appid policy lives. Change it here only."""
        global _APPID_NOTE_SHOWN
        if self._appid:
            return {"appid": self._appid}
        with _LOCK:
            if not _APPID_NOTE_SHOWN:
                print(APPID_NOTE, file=self._stderr or sys.stderr)
                _APPID_NOTE_SHOWN = True
        return {}

    def mask(self, text: Any) -> Any:
        """Hide the appid in one piece of text (URLs, errors, raw bodies)."""
        return _mask_text(text, self._appid) if isinstance(text, str) else text

    # Values our own code sets from a fixed list; never redacted (an appid that happens to
    # equal "error" or "status" must not corrupt the result schema).
    _FIXED_VALUE_KEYS = ("status", "source", "role")

    def sanitize_foreign(self, obj: Any) -> Any:
        """Mask the appid in data that came from the caller (every string, any key)."""
        if isinstance(obj, str):
            return self.mask(obj)
        if isinstance(obj, dict):
            out = {k: self.sanitize_foreign(v) for k, v in obj.items()}
            if "role" in out and isinstance(obj.get("url"), str):
                out["url"] = self.mask(_strip_appid(obj["url"]))
            return out
        if isinstance(obj, (list, tuple)):
            return [self.sanitize_foreign(v) for v in obj]
        return obj

    def sanitize(self, obj: Any, _key: Optional[str] = None) -> Any:
        """Mask the appid in every data value of a result (dicts, lists, nested).

        Dict keys and the fixed values of status/source/role are left alone. Links
        ({role, url}) also lose any appid parameter, including links a caller passed in.
        """
        if isinstance(obj, str):
            return obj if _key in self._FIXED_VALUE_KEYS else self.mask(obj)
        if isinstance(obj, dict):
            out = {k: self.sanitize(v, k if isinstance(k, str) else None) for k, v in obj.items()}
            if "role" in out and isinstance(out.get("url"), str):
                out["url"] = self.mask(_strip_appid(obj["url"]))
            return out
        if isinstance(obj, (list, tuple)):
            return [self.sanitize(v) for v in obj]
        return obj

    # ── transport ──

    def _spacing_needed(self) -> float:
        """Seconds to wait so that requests of all clients in this process stay min_interval apart.

        Spacing is shared only by clients given the same clock object (the default
        time.monotonic is shared by all default clients).
        """
        if _SHARED["clock"] is self._clock and _SHARED["last"] is not None:
            gap = self._clock() - _SHARED["last"]
            if 0 <= gap < self._min_interval:
                return self._min_interval - gap
        return 0.0

    def _mark_request(self) -> None:
        _SHARED["last"] = self._clock()
        _SHARED["clock"] = self._clock

    def _http_get(self, url: str, accept: str) -> tuple:
        req = urllib.request.Request(url, headers={"User-Agent": self._ua, "Accept": accept})
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                status = getattr(resp, "status", None) or resp.getcode()
                headers = {k.lower(): v for k, v in (resp.headers or {}).items()}
                return status, headers, resp.read()
        except HTTPError as e:
            headers = {k.lower(): v for k, v in (e.headers or {}).items()}
            try:
                body = e.read() or b""
            except http.client.IncompleteRead as cut:
                # The error body was cut off: keep the status, headers and what arrived.
                body = cut.partial or b""
                headers["x-client-body-truncated"] = "1"
            except Exception:
                body = b""
                headers["x-client-body-truncated"] = "1"
            finally:
                e.close()
            return e.code, headers, body

    def _terminal(self, status: int, headers: dict, body: bytes, wait: float, shown: str) -> dict:
        """Result for a 429/503 we will not retry (any more)."""
        retry_at = _retry_at(wait)
        retry_after = wait if (math.isfinite(wait) and retry_at != "unknown") else None
        when = f"about {int(wait)} s (until {retry_at})" if retry_after is not None \
            else "an unknown, very long time"
        cut = " The response body was cut off." if headers.get("x-client-body-truncated") else ""
        text = body.decode("utf-8", errors="replace") if body else ""
        if status == 429:
            return {"status": "rate_limited", "http_status": 429, "request_url": shown,
                    "retry_after": retry_after, "retry_at": retry_at, "_text": text,
                    "error": f"CiNii answered 429 (too many requests). Wait {when} and try again.{cut}"}
        return {"status": "unavailable", "http_status": 503, "request_url": shown,
                "retry_after": retry_after, "retry_at": retry_at, "_text": text,
                "error": f"CiNii answered 503 (service unavailable). Wait {when} and try again.{cut}"}

    def _request(self, url: str, params: Optional[dict] = None, api: bool = True,
                 accept: str = "application/json") -> dict:
        """GET with the process lock, spacing, appid policy and the 429/503 retry policy.

        Returns {http_status, headers, body, request_url (masked)} or, on failure,
        {status, error, request_url, retry_after?, retry_at?, _text?}.
        The 90 s budget covers retry waits and spacing waits. Before each retry the
        remaining budget is checked under the shared lock, so another client's request
        cannot push this call past its budget.
        """
        clean = {k: v for k, v in (params or {}).items()
                 if v is not None and v != "" and k.lower() != "appid"}
        if api:
            clean.update(self._appid_params())
        full = url + ("?" + urllib.parse.urlencode(clean) if clean else "")
        shown = self.mask(full)
        waited, retries = 0.0, 0
        pending = None     # the last 429/503 answer, if we are retrying
        while True:
            with _LOCK:
                need = self._spacing_needed()
                if pending is not None and waited + need > self._wait_budget:
                    st, hd, bd, _ = pending
                    return self._terminal(st, hd, bd, need, shown)
                if need:
                    self._sleep(need)
                    waited += need
                self._mark_request()
                try:
                    status, headers, body = self._http_get(full, accept)
                except (URLError, TimeoutError, OSError, http.client.HTTPException) as e:
                    return {"status": "error", "request_url": shown,
                            "error": f"network error: {type(e).__name__}: {e}"}
            if status in (429, 503):
                ra = parse_retry_after(headers.get("retry-after"))
                wait = ra if ra is not None else RETRY_WAITS[min(retries, len(RETRY_WAITS) - 1)]
                step = max(wait, self._min_interval)   # spacing is part of the wait, not on top of it
                if retries >= self._max_retries or not math.isfinite(step) or waited + step > self._wait_budget:
                    return self._terminal(status, headers, body, wait, shown)
                pending = (status, headers, body, wait)
                self._sleep(step)
                waited += step
                retries += 1
                continue
            return {"http_status": status, "headers": headers, "body": body, "request_url": shown}

    def _get_json(self, url: str, params: Optional[dict] = None, api: bool = True,
                  validate: Optional[Callable[[Any], Any]] = None) -> tuple:
        """(validated result or None, info). info has status/error when there is no usable answer.

        `validate(data)` returns what the caller needs, or raises _ShapeError.
        """
        r = self._request(url, params, api=api)
        info = {"request_url": r["request_url"]}
        if "status" in r:                      # transport-level failure
            info.update({k: v for k, v in r.items() if k != "request_url"})
            return None, info
        st, hd, body = r["http_status"], r["headers"], r["body"]
        info["http_status"] = st
        text = body.decode("utf-8", errors="replace") if body else ""
        info["_text"] = text
        if st == 202 and (hd.get("x-amzn-waf-action") or "").lower() == "challenge":
            size = "empty body" if not body else f"body of {len(body)} bytes"
            info.update(status="unavailable", reason="challenge",
                        error="full record unavailable (CiNii's web firewall asked for a browser "
                              f"challenge: HTTP 202, {size}, x-amzn-waf-action: challenge)")
            return None, info
        if 200 <= st < 300 and not text.strip():
            info.update(status="unavailable", error=EMPTY_MSG + f" (HTTP {st})")
            return None, info
        if st == 403:
            hint = (" Check that CINII_APPID holds a valid registered appid." if self._appid
                    else " NII may be blocking this address or request.")
            info.update(status="error", error="CiNii refused the request (HTTP 403)." + hint)
        elif st == 404:
            info.update(status="error", error="not found (HTTP 404). Check the ID or the search type "
                                              "(researchers needs /opensearch/v2/).")
        elif not 200 <= st < 300:
            info.update(status="error", error=f"HTTP {st}")
        if "status" in info:
            if hd.get("x-client-body-truncated"):
                info["error"] += " The response body was cut off."
            return None, info
        if hd.get("x-client-body-truncated"):
            info.update(status="error", error=f"response body cut off (HTTP {st})")
            return None, info
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            info.update(status="error", error=f"response is not JSON (HTTP {st}): {text[:150]!r}")
            return None, info
        try:
            return (validate(data) if validate else data), info
        except _ShapeError as e:
            info.update(status="error", error=f"unexpected response shape: {e}")
            return None, info

    @staticmethod
    def _channel(host: str, path: str, row: str) -> Callable[[Any], tuple]:
        """Validator for one OpenSearch endpoint → (channel, items, total).

        host/path: where the channel's own @id must point (the endpoint that answered).
        row: what every item @id must be — 'crid', 'ncid' or 'library'.
        Research search answers have the channel at the top level; Books search,
        holder and library answers have it in @graph[0].
        """
        row_patterns = {"crid": r"https://cir\.nii\.ac\.jp/crid/[0-9]+",
                        "ncid": r"https://ci\.nii\.ac\.jp/ncid/[A-Z]{2}[0-9]{7}[0-9X]",
                        "library": r"https://ci\.nii\.ac\.jp/library/FA[0-9]{5}[0-9X]"}  # check character 0-9 or X
        graph = not (host == "cir.nii.ac.jp" and row == "crid")

        def check(data: Any) -> tuple:
            if not isinstance(data, dict):
                raise _ShapeError(f"expected a JSON object, got {type(data).__name__}")
            if graph:
                g = data.get("@graph")
                if not isinstance(g, list) or not g or not isinstance(g[0], dict):
                    raise _ShapeError("no @graph[0] channel")
                ch = g[0]
            else:
                if "@graph" in data:
                    raise _ShapeError("found @graph; this is not a CiNii Research search answer")
                ch = data
            cid = ch.get("@id") or _id_of(ch.get("link"))
            if not isinstance(cid, str):
                raise _ShapeError("the channel has no @id")
            parts = urllib.parse.urlsplit(cid)
            if parts.netloc != host or parts.path != path:
                raise _ShapeError(f"answer is from {parts.netloc}{parts.path}, expected {host}{path}")
            total = _to_int(ch.get("opensearch:totalResults"))
            if total is None:
                raise _ShapeError("no valid opensearch:totalResults")
            if "items" in ch:
                items = ch["items"]
            elif total == 0 or _to_int(ch.get("opensearch:itemsPerPage")) == 0:
                items = []      # CiNii Books: zero-hit and past-the-end pages have no items key
            else:
                raise _ShapeError(f"total is {total} but there is no items list")
            if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
                raise _ShapeError("items is not a list of records")
            if len(items) > total:
                raise _ShapeError(f"{len(items)} rows but total is {total}")
            for i in items:
                rid = i.get("@id")
                if not isinstance(rid, str) or not re.fullmatch(row_patterns[row], rid):
                    raise _ShapeError(f"row {rid!r} is not a {row.upper()} record")
            return ch, items, total
        return check

    def _envelope(self, info: dict, source: str, raw: bool, items: Optional[list] = None,
                  total: Optional[int] = None, start: Optional[int] = None, **extra: Any) -> dict:
        items = items or []
        status = info.get("status")
        if status is None:
            status = "zero" if total == 0 else "ok"
        env = {"status": status, "total": total, "start": start, "count": len(items),
               "items": items, "request_url": info.get("request_url"), "source": source}
        for k in ("error", "retry_after", "retry_at", "http_status"):
            if k in info and (k != "http_status" or status not in ("ok", "zero")):
                env[k] = info[k]
        env.update(extra)
        if raw:
            env["raw"] = self.mask(info.get("_text", ""))
        return env

    def _invalid(self, source: str, message: str, raw: bool) -> dict:
        """Search envelope for a local validation error (no request is sent)."""
        return self._envelope({"status": "error", "error": message, "request_url": None}, source, raw)

    # ── CiNii Research: search ──

    @_public
    def search(self, q: Optional[str] = None, type: str = "all", *, v2: bool = False,
               title: Optional[str] = None, creator: Optional[str] = None, name: Optional[str] = None,
               year_from: Optional[str] = None, year_until: Optional[str] = None,
               language_type: Optional[str] = None, lang: Optional[str] = None,
               full_title: bool = False, has_fulltext: bool = False,
               data_source: Optional[str] = None, doi: Optional[str] = None,
               ncid: Optional[str] = None, fano: Optional[str] = None,
               project_id: Optional[str] = None, issn: Optional[str] = None,
               isbn: Optional[str] = None, sortorder: Optional[int] = None,
               start: int = 1, count: int = 20, extra: Optional[dict] = None,
               raw: bool = False) -> dict:
        """Search CiNii Research by type.

        type: all (v1 = research products and projects, incl. research data), articles, books,
        dissertations, data, projects, researchers (always v2), projectsAndProducts (v2).
        v2=True uses /opensearch/v2/ (v2 'all' also includes researchers).
        start is 1-based (max 10000); count 1-200. `extra` adds other documented
        parameters; it may not set appid (format may only be json). Books-only fields
        (isFullTitle, ncid, fano, category) are refused for other types. Invalid arguments give
        status 'error' and send nothing.
        """
        src = "cinii_research_opensearch"
        if type not in ALL_TYPES:
            return self._invalid(src, f"Unknown type {type!r}. Use one of: {', '.join(ALL_TYPES)}", raw)
        path = f"v2/{type}" if (v2 or type in V2_ONLY_TYPES) else type
        params = {"q": q, "title": title, "creator": creator, "name": name,
                  "from": year_from, "until": year_until, "languageType": language_type,
                  "lang": lang, "isFullTitle": "true" if full_title else None,
                  # Only 'true' filters; 'false' returns everything (checked 2026-11-20), so never send it.
                  "hasLinkToFullText": "true" if has_fulltext else None,
                  "dataSourceType": data_source, "doi": doi, "ncid": ncid, "fano": fano,
                  "projectId": project_id, "issn": issn, "isbn": isbn,
                  "sortorder": sortorder, "start": start, "count": count}
        extra = dict(extra or {})
        # Reserved names are refused or checked whatever their value, even a blank one.
        for k, v in extra.items():
            if str(k).lower() == "appid":
                return self._invalid(src, f"extra may not set appid (use {APPID_ENV})", raw)
            if str(k).lower() == "format" and str(v or "").strip().lower() != "json":
                return self._invalid(src, "format must be json (the client parses JSON only)", raw)
        params.update(extra)
        lower = {str(k).lower(): k for k in params}
        if len(lower) != len(params):
            return self._invalid(src, "the same parameter is given twice (different letter case)", raw)
        params.pop(lower.get("format", "format"), None)
        # Paging: a parameter that is present must be a valid number; a blank one is an error.
        # (count=20 and start=1 are only defaults for callers who leave them out.)
        c = _user_int(params.pop(lower["count"])) if "count" in lower else 20
        s = _user_int(params.pop(lower["start"])) if "start" in lower else 1
        if c is None or not 1 <= c <= 200:
            return self._invalid(src, "count must be a whole number 1-200 (CiNii Research limit)", raw)
        if s is None or not 1 <= s <= 10000:
            return self._invalid(src, "start must be a whole number 1-10000 (CiNii Research limit)", raw)
        # Now drop empty optional filters, then check the type rules.
        params = {k: v for k, v in params.items() if v is not None and v != ""}
        lower = {str(k).lower(): k for k in params}
        books_only = [lower[k] for k in ("isfulltitle", "ncid", "fano", "category") if k in lower]
        if books_only and type != "books":
            return self._invalid(src, f"{', '.join(books_only)} work only with type='books' "
                                      "(NII documentation)", raw)
        if "isbn" in lower and type not in ("books", "researchers"):
            return self._invalid(src, "isbn works only with type='books' (or v2 researchers)", raw)
        params["start"], params["count"] = s, c   # sent as plain ASCII numbers
        params["format"] = "json"
        got, info = self._get_json(f"{RESEARCH_BASE}/opensearch/{path}", params,
                                   validate=self._channel("cir.nii.ac.jp", f"/opensearch/{path}", "crid"))
        if got is None:
            return self._envelope(info, src, raw)
        ch, items, total = got
        st = _to_int(ch.get("opensearch:startIndex")) or s
        return self._envelope(info, src, raw, [self.normalise_research_hit(i) for i in items], total, st)

    @staticmethod
    def normalise_research_hit(it: dict) -> dict:
        """One CiNii Research OpenSearch JSON item → normalised dict."""
        url = it.get("@id") or _id_of(it.get("link"))
        ids: list = []
        links: list = []
        crid = _last_segment(url)
        _add_id(ids, "CRID", crid)
        for d in _as_list(it.get("dc:identifier")):
            if isinstance(d, dict):
                typ = str(d.get("@type", "")).split(":")[-1] or "ID"
                if typ != "URI":
                    _add_id(ids, typ, d.get("@value"))
        _add_id(ids, "ISSN", it.get("prism:issn"))
        _add_link(links, "permalink", _id_of(it.get("link")) or url)
        _add_link(links, "record_json", _id_of(it.get("rdfs:seeAlso")))
        for s in _as_list(it.get("dc:source")):
            _add_link(links, "source_record", _id_of(s))
        pub = {k: it.get(f"prism:{k}") for k in ("publicationName", "volume", "number",
                                                  "startingPage", "endingPage")}
        pub = {k: str(v) for k, v in pub.items() if v not in (None, "")}
        item = {"source_id": crid, "title": _text(it.get("title")),
                "creators": [str(c) for c in _as_list(it.get("dc:creator")) if c],
                "date": _first_value(it.get("prism:publicationDate"), it.get("dc:date")),
                "type": it.get("dc:type"), "identifiers": ids, "links": links,
                "provider": "CiNii Research (NII)", "status": "ok"}
        if it.get("dc:publisher"):
            item["publisher"] = _text(it.get("dc:publisher"))
        if pub:
            item["publication"] = pub
        if it.get("description"):
            item["description"] = _text(it.get("description"))
        subjects = [t for t in (_text(x) for x in _as_list(it.get("dc:subject"))) if t]
        if subjects:
            item["subjects"] = subjects
        for k in ("ndl:degreeName", "ndl:dissertationNumber"):
            if it.get(k):
                item[k.split(":")[1]] = it[k]
        return item

    # ── CiNii Research: one full record ──

    @_public
    def record(self, crid: str, summary: Optional[dict] = None, title: Optional[str] = None,
               doi: Optional[str] = None, fallback: bool = True, raw: bool = False) -> dict:
        """Full record /crid/<CRID>.json.

        In Nov 2026 this route answered HTTP 202 with an empty body and an AWS WAF
        challenge header for scripts. Then the result has status 'unavailable', keeps
        the CRID permalink, and keeps a summary only if its CRID is the same CRID.
        Only for that firewall challenge does the client fetch more (fallback=True):
        a doi=/title= search hit with the same CRID, and the CiNii Books record of a
        known NCID, labelled with its own source. For 429/503/403 and other errors it
        returns at once (a matching `summary` you pass in is still kept).
        """
        crid = crid_of(crid)
        permalink = f"{RESEARCH_BASE}/crid/{crid}"

        def check(d: Any) -> Any:
            if not isinstance(d, dict) or not isinstance(d.get("@id"), str):
                raise _ShapeError("expected a JSON-LD record with a text @id")
            parts = urllib.parse.urlsplit(d["@id"])
            # NII's documented example uses test.cir.nii.ac.jp; the service uses cir.nii.ac.jp.
            if parts.netloc not in ("cir.nii.ac.jp", "test.cir.nii.ac.jp") or \
                    not re.fullmatch(r"/crid/[0-9]+(\.json)?", parts.path):
                raise _ShapeError(f"record @id {d['@id']!r} is not a CiNii Research CRID")
            seg = _last_segment(d["@id"])
            if seg != crid:
                raise _ShapeError(f"record @id is {seg!r}, not CRID {crid}")
            return d

        data, info = self._get_json(f"{RESEARCH_BASE}/crid/{crid}.json", validate=check)
        if data is not None:
            out = {"status": "ok", "item": self.parse_detail(data), "source": "cinii_research_detail",
                   "request_url": info["request_url"]}
            if raw:
                out["raw"] = self.mask(info.get("_text", ""))
            return out
        out = {"status": info.get("status", "error"), "error": info.get("error"),
               "request_url": info["request_url"], "source": "cinii_research_detail"}
        for k in ("retry_after", "retry_at", "http_status"):
            if k in info:
                out[k] = info[k]
        if raw:
            out["raw"] = self.mask(info.get("_text", ""))
        challenged = info.get("reason") == "challenge"
        item = None
        if summary and summary.get("source_id") == crid:
            # Caller data: sanitize every value (also 'source', 'status', ...) before copying it.
            item = dict(self.sanitize_foreign(summary), summary_source="caller's search hit")
        elif summary:
            out["note"] = "the summary passed in has a different CRID; not used"
        if item is None and challenged and fallback and (doi or title):
            kind = "articles" if doi else "all"
            how = "doi" if doi else "title"
            hit = self.search(type=kind, doi=doi, title=None if doi else title, count=20)
            match = [i for i in hit.get("items", []) if i.get("source_id") == crid]
            # The detail status stays as it is; the search keeps its own status and deadline.
            out["fallback_search"] = {k: hit[k] for k in ("status", "source", "error", "retry_after",
                                                           "retry_at", "request_url") if k in hit}
            out["fallback_search"]["by"] = how
            out["fallback_search"]["matched"] = bool(match)
            if match:
                item = dict(match[0], summary_source=f"cinii_research_opensearch ({how} search)")
            elif hit["status"] in ("ok", "zero"):
                out["note"] = f"{how} search found no hit with CRID {crid}; nothing reused"
            else:
                out["note"] = (f"{how} search failed ({hit['status']}), so we could not check for a "
                               f"hit with CRID {crid}; nothing reused")
        if item is None:
            item = {"source_id": crid, "title": None, "creators": [], "date": None,
                    "identifiers": [{"type": "CRID", "value": crid}],
                    "links": [{"role": "permalink", "url": permalink}],
                    "provider": "CiNii Research (NII)"}
        item["status"] = out["status"]
        _add_link(item.setdefault("links", []), "permalink", permalink)
        out["item"] = item
        ncid = identifier(item, "NCID")
        if challenged and fallback and ncid:
            fb = self.book(ncid)
            out["fallback"] = {"source": "cinii_books_ncid", "status": fb["status"], "item": fb.get("item")}
            for k in ("error", "retry_after", "retry_at", "http_status"):
                if k in fb:
                    out["fallback"][k] = fb[k]
        return out

    @staticmethod
    def parse_detail(d: dict) -> dict:
        """CiNii Research JSON-LD detail (schema: support.nii.ac.jp/en/cir/r_json) → normalised dict."""
        url = d.get("@id", "") or ""
        crid = _last_segment(url)
        ids: list = [{"type": "CRID", "value": crid}] if crid else []
        for p in _as_list(d.get("productIdentifier")):
            node = p.get("identifier", p) if isinstance(p, dict) else {}
            _add_id(ids, str(node.get("@type", "ID")), node.get("@value"))
        creators = []
        for c in _as_list(d.get("creator")):
            n = _text(c.get("foaf:name")) if isinstance(c, dict) else _text(c)
            if n:
                creators.append(n)
        pub = d.get("publication") or {}
        publication = {}
        if pub:
            publication = {"publicationName": _text(pub.get("prism:publicationName")),
                           "publisher": _text(pub.get("dc:publisher")),
                           "volume": pub.get("prism:volume"), "number": pub.get("prism:number"),
                           "startingPage": pub.get("prism:startingPage"),
                           "endingPage": pub.get("prism:endingPage")}
            publication = {k: str(v) for k, v in publication.items() if v not in (None, "")}
            for pi in _as_list(pub.get("publicationIdentifier")):
                if isinstance(pi, dict):
                    _add_id(ids, str(pi.get("@type", "ID")), pi.get("@value"))
        links: list = []
        permalink = url[:-5] if url.endswith(".json") else url
        _add_link(links, "permalink", permalink)
        for u in _as_list(d.get("url")):
            _add_link(links, "source_record", _id_of(u))
        related = []
        for r in _as_list(d.get("relatedProduct")):
            if not isinstance(r, dict):
                continue
            rids: list = []
            for p in _as_list(r.get("productIdentifier")):
                node = p.get("identifier", p) if isinstance(p, dict) else {}
                _add_id(rids, str(node.get("@type", "ID")), node.get("@value"))
            related.append({"source_id": _last_segment(r.get("@id")), "type": r.get("@type"),
                            "title": _text(r.get("jpcoar:relatedTitle")) or _text(r.get("dc:title")),
                            "relation": [str(x) for x in _as_list(r.get("relationType"))],
                            "identifiers": rids})
        item = {"source_id": crid, "title": _text(d.get("dc:title")), "creators": creators,
                "date": _first_value(pub.get("prism:publicationDate"), d.get("dc:date")),
                "type": d.get("@type"), "identifiers": ids, "links": links,
                "provider": "CiNii Research (NII)", "status": "ok"}
        if d.get("resourceType"):
            item["resource_type"] = d["resourceType"]
        if d.get("dc:language"):
            item["language"] = d["dc:language"]
        if publication:
            item["publication"] = publication
        if related or d.get("relatedProductListTruncated"):
            item["related"] = related
            item["related_truncated"] = bool(d.get("relatedProductListTruncated"))
        return item

    # ── CiNii Books ──

    @_public
    def books_search(self, q: Optional[str] = None, *, title: Optional[str] = None,
                     author: Optional[str] = None, publisher: Optional[str] = None,
                     isbn: Optional[str] = None, issn: Optional[str] = None,
                     ncid: Optional[str] = None, year_from: Optional[str] = None,
                     year_to: Optional[str] = None, title_exact: bool = False,
                     material: Optional[int] = None, p: int = 1, count: int = 20,
                     raw: bool = False) -> dict:
        """CiNii Books OpenSearch. `p` is the 1-based page; the reply's startIndex is 0-based."""
        src = "cinii_books_opensearch"
        p, count = _user_int(p), _user_int(count)
        if p is None or count is None or p < 1 or count < 1:
            return self._invalid(src, "p and count must be whole numbers, 1 or more", raw)
        params = {"q": q, "title": title, "author": author, "publisher": publisher,
                  "isbn": isbn, "issn": issn, "ncid": ncid, "year_from": year_from,
                  "year_to": year_to, "title_exact": "true" if title_exact else None,
                  "type": material, "p": p, "count": count, "format": "json"}
        got, info = self._get_json(f"{BOOKS_BASE}/books/opensearch/search", params,
                                   validate=self._channel("ci.nii.ac.jp", "/books/opensearch/search", "ncid"))
        if got is None:
            return self._envelope(info, src, raw)
        ch, items, total = got
        si = _to_int(ch.get("opensearch:startIndex"))
        st = si + 1 if si is not None else (int(p) - 1) * int(count) + 1
        return self._envelope(info, src, raw, [self.normalise_books_hit(i) for i in items], total, st)

    @staticmethod
    def normalise_books_hit(it: dict) -> dict:
        url = it.get("@id") or _id_of(it.get("link"))
        ncid = _last_segment(url)
        ids: list = []
        _add_id(ids, "NCID", ncid)
        for part in _as_list(it.get("dcterms:hasPart")):
            pid = _id_of(part) or ""
            if pid.startswith("urn:issn:"):
                _add_id(ids, "ISSN", pid.split(":")[-1])
            elif pid.startswith("urn:isbn:"):
                _add_id(ids, "ISBN", pid.split(":")[-1])
        links: list = []
        _add_link(links, "permalink", _id_of(it.get("link")) or url)
        _add_link(links, "record_json", _id_of(it.get("rdfs:seeAlso")))
        return {"source_id": ncid, "title": _text(it.get("title")),
                "creators": [str(c) for c in _as_list(it.get("dc:creator")) if c],
                "publisher": ", ".join(str(_text(x)) for x in _as_list(it.get("dc:publisher"))) or None,
                "date": _first_value(it.get("prism:publicationDate"), it.get("dc:date")),
                "owner_count": _to_int(it.get("cinii:ownerCount")),
                "identifiers": ids, "links": links, "provider": "CiNii Books (NII)", "status": "ok"}

    @_public
    def book(self, ncid: str, raw: bool = False) -> dict:
        """CiNii Books record /ncid/<NCID>.json with the holding libraries (bibo:owner).

        One call; the owner list is not paged. Returns {status, item, holdings_summary, ...}.
        """
        ncid = (ncid or "").strip()
        if not re.fullmatch(r"[A-Z]{2}\d{7}[\dX]", ncid):
            raise ValueError(f"Not an NCID: {ncid!r} (looks like BN03966690)")

        def check(d: Any) -> dict:
            if not isinstance(d, dict):
                raise _ShapeError(f"expected a JSON object, got {type(d).__name__}")
            g = d.get("@graph")
            if not isinstance(g, list) or not g or not isinstance(g[0], dict):
                raise _ShapeError("no @graph[0] record")
            node = g[0]
            nid = node.get("@id")
            if not isinstance(nid, str):
                raise _ShapeError("the record has no text @id")
            parts = urllib.parse.urlsplit(nid)
            if parts.netloc != "ci.nii.ac.jp" or parts.path != f"/ncid/{ncid}":
                raise _ShapeError(f"record @id {nid!r} is not NCID {ncid}")
            if node.get("cinii:ncid") not in (None, ncid):
                raise _ShapeError(f"cinii:ncid is {node.get('cinii:ncid')!r}, not {ncid}")
            return node

        node, info = self._get_json(f"{BOOKS_BASE}/ncid/{ncid}.json", validate=check)
        out = {"status": info.get("status", "ok"), "request_url": info["request_url"],
               "source": "cinii_books_ncid"}
        for k in ("error", "retry_after", "retry_at", "http_status"):
            if k in info and node is None:
                out[k] = info[k]
        if raw:
            out["raw"] = self.mask(info.get("_text", ""))
        if node is None:
            out["item"] = None
            return out
        out["item"] = self.parse_books_record(node)
        out["holdings_summary"] = out["item"].pop("holdings_summary")
        return out

    @staticmethod
    def parse_books_record(b: dict) -> dict:
        titles = _as_list(b.get("dc:title"))
        title = next((_text(t) for t in titles if not (isinstance(t, dict) and t.get("@language"))), None)
        reading = next((t for t in titles if isinstance(t, dict) and t.get("@language")
                        and t.get("@value")), None)
        ncid = b.get("cinii:ncid") or _last_segment((b.get("@id") or "").split("#")[0])
        ids: list = []
        _add_id(ids, "NCID", ncid)
        _add_id(ids, "ISSN", b.get("prism:issn"))
        for x in _as_list(b.get("dcterms:hasPart")):
            pid = _id_of(x) or ""
            if pid.startswith("urn:isbn:"):
                _add_id(ids, "ISBN", pid.split(":")[-1])
            elif pid.startswith("urn:issn:"):
                _add_id(ids, "ISSN", pid.split(":")[-1])
        holdings = [CiNiiClient._owner(o) for o in _as_list(b.get("bibo:owner")) if isinstance(o, dict)]
        makers = []
        for m in _as_list(b.get("foaf:maker")):
            names = _as_list(m.get("foaf:name")) if isinstance(m, dict) else []
            n = next((_text(x) for x in names if not (isinstance(x, dict) and x.get("@language"))), None)
            if n:
                makers.append(n)
        links: list = []
        _add_link(links, "permalink", f"{BOOKS_BASE}/ncid/{ncid}")
        _add_link(links, "record_json", _id_of(b.get("foaf:isPrimaryTopicOf")))
        item = {"source_id": ncid, "title": title,
                # transcription of the title: ja-hrkt (kana) for Japanese, ko (hangul) for Korean, ...
                "title_reading": str(reading["@value"]) if reading else None,
                "title_reading_language": reading["@language"] if reading else None,
                "alternative_titles": [str(_text(a)) for a in _as_list(b.get("dcterms:alternative"))],
                "creators": [str(_text(c)) for c in _as_list(b.get("dc:creator"))],
                "authors": makers,
                "publisher": ", ".join(str(_text(p)) for p in _as_list(b.get("dc:publisher"))) or None,
                "date": _first_value(b.get("prism:publicationDate"), b.get("dc:date")),
                "type": b.get("@type"),
                "language": b.get("dc:language"), "extent": b.get("dcterms:extent"),
                "identifiers": ids, "links": links, "provider": "CiNii Books (NII)",
                "holdings": holdings, "status": "ok"}
        for k in ("cinii:volumeYear", "cinii:note", "dc:subject"):
            if b.get(k):
                item[k.split(":")[1]] = b[k]
        item["holdings_summary"] = CiNiiClient._holdings_summary(
            _to_int(b.get("cinii:ownerCount")), holdings)
        return item

    @staticmethod
    def _owner(o: dict) -> dict:
        url = o.get("@id")
        links: list = []
        _add_link(links, "permalink", url)
        _add_link(links, "opac", _id_of(o.get("rdfs:seeAlso")))   # NCID record: seeAlso = the library's OPAC
        return _library_item(url, _text(o.get("foaf:name")), links, "CiNii Books (NII)")

    @staticmethod
    def _holdings_summary(provider_count: Optional[int], holdings: list) -> dict:
        ids = {h.get("library_id") for h in holdings if h.get("library_id")}
        return {"provider_count": provider_count, "entries": len(holdings),
                "unique_libraries": len(ids),
                "without_opac_link": sum(1 for h in holdings
                                         if not any(l["role"] == "opac" for l in h["links"]))}

    # ── CiNii Research: holdings and libraries ──

    @_public
    def holders(self, ncid: str, *, year: Optional[str] = None, vol: Optional[str] = None,
                issue: Optional[str] = None, fano: Optional[str] = None, raw: bool = False) -> dict:
        """Libraries that hold an NCID: /opensearch/holder (one call, never paged).

        year/vol/issue apply to journals only. In our test (2026-11-20) `year` changed the
        answer but `issue` did not, so treat an issue filter as unproven.
        """
        src = "cinii_research_holder"
        ncid = (ncid or "").strip()
        params = {"ncid": ncid, "year": year, "vol": vol, "issue": issue, "fano": fano, "format": "json"}
        got, info = self._get_json(f"{RESEARCH_BASE}/opensearch/holder", params,
                                   validate=self._channel("cir.nii.ac.jp", "/opensearch/holder", "library"))
        if got is None:
            return self._envelope(info, src, raw, ncid=ncid)
        ch, rows, total = got
        items = []
        for it in rows:
            url = it.get("@id") or _id_of(it.get("link"))
            links: list = []
            _add_link(links, "permalink", _id_of(it.get("link")) or url)
            _add_link(links, "library_json", _id_of(it.get("rdfs:seeAlso")))  # holder search: seeAlso = library JSON
            _add_link(links, "opac", _id_of(it.get("cir:catalogUrl")))
            items.append(_library_item(url, _text(it.get("title")), links, "CiNii Research (NII)"))
        filters = {k: v for k, v in (("year", year), ("vol", vol), ("issue", issue), ("fano", fano)) if v}
        # Not paged: a valid answer always starts at position 1.
        return self._envelope(info, src, raw, items, total, 1, ncid=ncid, filters=filters,
                              holdings_summary=self._holdings_summary(total, items))

    @_public
    def library(self, name: str, p: int = 1, count: int = 20, raw: bool = False) -> dict:
        """Find a library by FA-ID (exact) or by name (partial): /opensearch/library (paged by p)."""
        src = "cinii_research_library"
        p, count = _user_int(p), _user_int(count)
        if p is None or count is None or p < 1 or count < 1:
            return self._invalid(src, "p and count must be whole numbers, 1 or more", raw)
        params = {"name": name, "p": p, "count": count, "format": "json"}
        got, info = self._get_json(f"{RESEARCH_BASE}/opensearch/library", params,
                                   validate=self._channel("cir.nii.ac.jp", "/opensearch/library", "library"))
        if got is None:
            return self._envelope(info, src, raw)
        ch, rows, total = got
        items = []
        for it in rows:
            url = it.get("@id")
            links: list = []
            _add_link(links, "permalink", _id_of(it.get("link")) or url)
            _add_link(links, "library_json", _id_of(it.get("rdfs:seeAlso")))
            items.append(_library_item(url, _text(it.get("title")), links, "CiNii Research (NII)"))
        si = _to_int(ch.get("opensearch:startIndex"))
        st = si + 1 if si is not None else (int(p) - 1) * int(count) + 1
        return self._envelope(info, src, raw, items, total, st)


# ── command line ────────────────────────────────────────────────

class _Parser(argparse.ArgumentParser):
    """argparse with the appid masked in its error messages (they can echo arguments)."""

    def error(self, message: str) -> None:  # type: ignore[override]
        self.print_usage(sys.stderr)
        appid = (os.environ.get(APPID_ENV) or "").strip()
        self.exit(2, _mask_text(f"{self.prog}: error: {message}\n", appid))


def _fmt_item(i: dict, n: Optional[int] = None) -> str:
    head = f"{n}. " if n is not None else ""
    ids = ", ".join(f"{x['type']} {x['value']}" for x in i.get("identifiers", []))
    lines = [f"{head}{i.get('title') or '(no title)'}"]
    meta = [x for x in (i.get("type"), "; ".join(i.get("creators") or []), i.get("publisher"),
                        i.get("date")) if x]
    if meta:
        lines.append("   " + " | ".join(str(m) for m in meta))
    pub = i.get("publication")
    if pub:
        lines.append("   in: " + ", ".join(f"{k} {v}" for k, v in pub.items()))
    if i.get("owner_count") is not None:
        # CiNii's own number of holding entries; not a count of distinct libraries.
        lines.append(f"   CiNii owner count: {i['owner_count']}")
    if ids:
        lines.append(f"   ids: {ids}")
    for l in i.get("links", []):
        if l["role"] in ("permalink", "opac"):
            lines.append(f"   {l['role']}: {l['url']}")
    return "\n".join(lines)


def _fmt_holdings(h: list, summary: Optional[dict]) -> str:
    out = []
    if summary:
        out.append(f"CiNii's count: {summary.get('provider_count')} | entries: {summary.get('entries')} | "
                   f"unique libraries: {summary.get('unique_libraries')}")
    for n, x in enumerate(h, 1):
        opac = next((l["url"] for l in x["links"] if l["role"] == "opac"), None)
        out.append(f"{n}. {x.get('name')} ({x.get('library_id')})" + (f"\n   opac: {opac}" if opac else ""))
    return "\n".join(out)


def _print_text(cmd: str, res: dict) -> None:
    status = res.get("status")
    if res.get("error"):
        print(f"[{status}] {res['error']}")
    if cmd in ("search", "books", "library", "holders"):
        if status in ("ok", "zero"):
            if cmd == "holders":   # not paged: no position to show
                print(f"[{status}] total {res.get('total')} | showing {res.get('count')}")
            else:
                print(f"[{status}] total {res.get('total')} | showing {res.get('count')} "
                      f"from position {res.get('start')}")
        if cmd == "holders" and status in ("ok", "zero"):
            print(_fmt_holdings(res["items"], res.get("holdings_summary")))
            if res.get("filters", {}).get("issue") or res.get("filters", {}).get("vol"):
                print("Note: in our test (2026-11-20) the issue filter did not change the answer. "
                      "Read this as a title- or year-level holding, not proof of one issue.")
        elif cmd == "library":
            for n, x in enumerate(res.get("items", []), res.get("start") or 1):
                print(f"{n}. {x['name']} ({x['library_id']})")
        else:
            for n, it in enumerate(res.get("items", []), res.get("start") or 1):
                print(_fmt_item(it, n))
    elif cmd == "record":
        if not res.get("error"):
            print(f"[{status}] full record from {res.get('source')}")
        if res.get("note"):
            print("note: " + res["note"])
        item = res.get("item") or {}
        if item.get("summary_source"):
            print(f"summary kept from: {item['summary_source']}")
        if item:
            print(_fmt_item(item))
        for f in follow_links(item):
            print(f"   next via {f['via']}: " + (f.get("next") or f.get("url")))
        fb = res.get("fallback")
        if fb:
            print(f"fallback ({fb['source']}): [{fb['status']}]")
            if fb.get("item"):
                print(_fmt_item(fb["item"]))
    elif cmd == "book":
        item = res.get("item")
        if item:
            print(f"[{status}]")
            print(_fmt_item(item))
            if item.get("title_reading"):
                print(f"   reading ({item.get('title_reading_language')}): {item['title_reading']}")
            print(_fmt_holdings(item.get("holdings", []), res.get("holdings_summary")))


def _main(argv: Optional[list] = None) -> int:
    common = _Parser(add_help=False)
    common.add_argument("--json", action="store_true", help="print the normalised result as JSON")
    common.add_argument("--raw", action="store_true", help="include the original response text (appid masked)")
    ap = _Parser(prog="cinii_research.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("search", parents=[common], help="search CiNii Research")
    s.add_argument("words", nargs="*", help="free words (q)")
    s.add_argument("--type", default="all", choices=ALL_TYPES)
    s.add_argument("--v2", action="store_true", help="use /opensearch/v2/ (v2 'all' adds researchers)")
    s.add_argument("--title"); s.add_argument("--creator"); s.add_argument("--name")
    s.add_argument("--from", dest="year_from", help="YYYY or YYYYMM")
    s.add_argument("--until", dest="year_until", help="YYYY or YYYYMM")
    s.add_argument("--language-type", help="language of the material, ISO 639-1, e.g. ja or ja,zh")
    s.add_argument("--lang", choices=["ja", "en"], help="language of the answer labels")
    s.add_argument("--full-title", action="store_true", help="exact title match (books only)")
    s.add_argument("--has-fulltext", action="store_true", help="only records with a full-text link")
    s.add_argument("--data-source", help="e.g. IRDB, JALC, NDL_SEARCH, CIB, KAKEN")
    s.add_argument("--doi"); s.add_argument("--ncid"); s.add_argument("--fano")
    s.add_argument("--project-id"); s.add_argument("--issn"); s.add_argument("--isbn")
    s.add_argument("--sort", type=int, help="0 newest, 1 oldest, 4 relevance, 10 most cited (articles)")
    s.add_argument("--start", type=int, default=1); s.add_argument("--count", type=int, default=20)

    r = sub.add_parser("record", parents=[common], help="full record of a CRID (often blocked; see docs)")
    r.add_argument("crid"); r.add_argument("--doi"); r.add_argument("--title")

    b = sub.add_parser("books", parents=[common], help="search CiNii Books")
    b.add_argument("words", nargs="*")
    b.add_argument("--title"); b.add_argument("--author"); b.add_argument("--publisher")
    b.add_argument("--isbn"); b.add_argument("--issn"); b.add_argument("--ncid")
    b.add_argument("--year-from"); b.add_argument("--year-to")
    b.add_argument("--p", type=int, default=1, help="page number, 1-based")
    b.add_argument("--count", type=int, default=20)

    k = sub.add_parser("book", parents=[common], help="CiNii Books record of an NCID, with holding libraries")
    k.add_argument("ncid")

    h = sub.add_parser("holders", parents=[common], help="libraries that hold an NCID (CiNii Research)")
    h.add_argument("ncid"); h.add_argument("--year"); h.add_argument("--vol"); h.add_argument("--issue")
    h.add_argument("--fano")

    lb = sub.add_parser("library", parents=[common], help="find a library by FA-ID or name")
    lb.add_argument("name", nargs="+"); lb.add_argument("--p", type=int, default=1)
    lb.add_argument("--count", type=int, default=20)

    a = ap.parse_args(argv)
    api = CiNiiClient()
    try:
        if a.cmd == "search":
            res = api.search(" ".join(a.words) or None, a.type, v2=a.v2, title=a.title, creator=a.creator,
                             name=a.name, year_from=a.year_from, year_until=a.year_until,
                             language_type=a.language_type, lang=a.lang, full_title=a.full_title,
                             has_fulltext=a.has_fulltext, data_source=a.data_source, doi=a.doi,
                             ncid=a.ncid, fano=a.fano, project_id=a.project_id, issn=a.issn,
                             isbn=a.isbn, sortorder=a.sort, start=a.start, count=a.count, raw=a.raw)
        elif a.cmd == "record":
            res = api.record(a.crid, doi=a.doi, title=a.title, raw=a.raw)
        elif a.cmd == "books":
            res = api.books_search(" ".join(a.words) or None, title=a.title, author=a.author,
                                   publisher=a.publisher, isbn=a.isbn, issn=a.issn, ncid=a.ncid,
                                   year_from=a.year_from, year_to=a.year_to, p=a.p, count=a.count, raw=a.raw)
        elif a.cmd == "book":
            res = api.book(a.ncid, raw=a.raw)
        elif a.cmd == "holders":
            res = api.holders(a.ncid, year=a.year, vol=a.vol, issue=a.issue, fano=a.fano, raw=a.raw)
        else:
            res = api.library(" ".join(a.name), p=a.p, count=a.count, raw=a.raw)
    except ValueError as e:   # record/book: bad CRID or NCID (no request sent)
        res = {"status": "error", "error": str(e), "item": None}
    res = api.sanitize(res)   # the output boundary: nothing below prints an unmasked string
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        _print_text(a.cmd, res)
        if a.raw and res.get("raw") is not None:
            print("--- raw ---")
            print(res["raw"])
    return {"ok": 0, "zero": 0}.get(res.get("status"), 1)


if __name__ == "__main__":
    sys.exit(_main())
