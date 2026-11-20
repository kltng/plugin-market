#!/usr/bin/env python3
"""
NDL Search (国立国会図書館サーチ) client: OpenSearch, SRU and NDL Digital
Collections IIIF manifests.

Python 3 standard library only. Library and command line.

Run from the repository root:

    python3 ndl-search/scripts/ndl_search.py search 日本儒學年表
    python3 ndl-search/scripts/ndl_search.py search --title 儒学年表 --publisher 斯文会 --from 1922 --until 1922
    python3 ndl-search/scripts/ndl_search.py sru 'title="儒学年表" AND from="1900" AND until="1950"' --max 2 --only-bib
    python3 ndl-search/scripts/ndl_search.py record R100000002-I000000583552
    python3 ndl-search/scripts/ndl_search.py record --jpno 43036177
    python3 ndl-search/scripts/ndl_search.py manifest 969133
    python3 ndl-search/scripts/ndl_search.py provider R100000136

Add --json for machine output (the same structure as the library returns),
--raw to include the original response text.
"""

from __future__ import annotations

import argparse
import email.utils
import http.client
import json
import math
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.error import HTTPError, URLError

VERSION = "1.0.0"

NS = {
    "srw": "http://www.loc.gov/zing/srw/",
    "diag": "http://www.loc.gov/zing/srw/diagnostic/",
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "rdfs": "http://www.w3.org/2000/01/rdf-schema#",
    "dc": "http://purl.org/dc/elements/1.1/",
    "dcterms": "http://purl.org/dc/terms/",
    "dcndl": "http://ndl.go.jp/dcndl/terms/",
    "foaf": "http://xmlns.com/foaf/0.1/",
    "openSearch": "http://a9.com/-/spec/opensearchrss/1.0/",
    "xsi": "http://www.w3.org/2001/XMLSchema-instance",
    "xml": "http://www.w3.org/XML/1998/namespace",
}
RDF_ABOUT = "{%s}about" % NS["rdf"]
RDF_RESOURCE = "{%s}resource" % NS["rdf"]
RDF_DATATYPE = "{%s}datatype" % NS["rdf"]
RDFS_LABEL = "{%s}label" % NS["rdfs"]
XSI_TYPE = "{%s}type" % NS["xsi"]
XML_LANG = "{%s}lang" % NS["xml"]

PROVIDER_TABLE_URL = "https://ndlsearch.ndl.go.jp/help/api/provider"

# An NDL Search item number: repository number + "-I" + an opaque item ID that can
# contain "_" (R100000092-I2324_418254, R100000146-I106433_BB00083761).
TOKEN_FULL = re.compile(r"R\d{9}-I[0-9A-Za-z][0-9A-Za-z_.\-]*")
PERMALINK_HOST = "ndlsearch.ndl.go.jp"
DL_HOSTS = ("dl.ndl.go.jp", "www.dl.ndl.go.jp")

# CQL indexes documented in the NDL interface specification (table 3-2).
CQL_INDEXES = ("anywhere", "title", "creator", "publisher", "digitized_publisher", "ndc", "ndlc",
               "description", "subject", "isbn", "issn", "jpno", "from", "until", "itemno",
               "dpid", "mediatype")
SCHEMAS = ("dcndl_v3", "dcndl")
NO_RECORD = "Record does not exist"

RETRY_WAITS = (5.0, 15.0, 45.0)   # when the server gives no valid Retry-After
MAX_RETRIES = 3                   # retries after the first request (429 / 503 only)
WAIT_BUDGET = 90.0                # total seconds (retry waits + spacing waits) in one call
MAX_RETRY_AFTER = 10 ** 9         # larger Retry-After values: "too long to wait", time unknown
NO_HEADER_COOLDOWN = 60.0         # OUR choice (not NDL's): pause after giving up when NDL sent no Retry-After

# Process-wide state: one lock so that only one request runs at a time in this
# process (all clients), the time of the last request, and per-host holds (when a host may
# be asked again: a server Retry-After, our back-off, or our cooldown after giving up).
_LOCK = threading.RLock()
_SHARED: dict = {"last": None, "clock": None, "hold": {}}


def _reset_shared() -> None:
    """Forget spacing and cooldowns (for tests)."""
    with _LOCK:
        _SHARED.update(last=None, clock=None, hold={})


class _Failure(Exception):
    """A request that did not give a usable answer. `status` is an envelope status."""

    def __init__(self, status: str, message: str, http_status: Optional[int] = None,
                 retry_after: Optional[float] = None, retry_at: Optional[str] = None,
                 body: Optional[str] = None, limited_by: Optional[str] = None):
        super().__init__(message)
        self.limited_by = limited_by
        self.status = status
        self.message = message
        self.http_status = http_status
        self.retry_after = retry_after
        self.retry_at = retry_at
        self.body = body


class _Shape(ValueError):
    """The answer was readable but not the shape NDL should send."""


# ── small helpers ───────────────────────────────────────────────

def parse_retry_after(value: Optional[str], now: Optional[datetime] = None) -> Optional[float]:
    """Seconds from a Retry-After header: ASCII integer seconds or an HTTP date.

    None if absent or invalid (e.g. '1.5', 'soon'); math.inf if too large to use."""
    if value is None:
        return None
    v = str(value).strip()
    if not v:
        return None
    if v.isascii() and v.isdigit():
        if len(v) > 12:                     # also avoids Python's int-conversion limit
            return math.inf
        n = int(v)
        return math.inf if n > MAX_RETRY_AFTER else float(n)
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
    """ISO time (UTC) when a retry is allowed, or 'unknown' if it cannot be represented."""
    if wait is None or not math.isfinite(wait):
        return "unknown"
    try:
        return (datetime.now(timezone.utc) + timedelta(seconds=wait)).isoformat(timespec="seconds")
    except (OverflowError, ValueError):
        return "unknown"


def _txt(el: Optional[ET.Element]) -> Optional[str]:
    if el is None or el.text is None:
        return None
    s = el.text.strip()
    return s or None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _dedupe(seq: list) -> list:
    out = []
    for x in seq:
        if x not in out:
            out.append(x)
    return out


def parse_item_number(value: Optional[str]) -> Optional[str]:
    """Strict: a complete item number, or an NDL Search /books/ permalink. Else None."""
    v = (value or "").strip()
    if not v:
        return None
    if TOKEN_FULL.fullmatch(v):
        return v
    try:
        u = urllib.parse.urlsplit(v)
    except ValueError:
        return None
    if u.scheme not in ("http", "https") or u.hostname != PERMALINK_HOST or u.query:
        return None
    m = re.fullmatch(r"/(?:en/)?books/([^/]+)/?", u.path)      # Japanese and English record pages
    if not m or not TOKEN_FULL.fullmatch(m.group(1)):
        return None
    return m.group(1)


def _token_in_about(url: Optional[str]) -> Optional[str]:
    """Item number from an rdf:about / guid inside an NDL answer (keeps the full ID)."""
    if not url:
        return None
    try:
        u = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    if u.hostname != PERMALINK_HOST:
        return None
    m = re.fullmatch(r"/(?:en/)?books/([^/]+)/?", u.path)
    return m.group(1) if m and TOKEN_FULL.fullmatch(m.group(1)) else None


def parse_pid(value: Optional[str]) -> Optional[str]:
    """Strict: digits, 'info:ndljp/pid/<digits>', or https://dl.ndl.go.jp/pid/<digits>. Else None."""
    v = (value or "").strip()
    m = re.fullmatch(r"(?:info:ndljp/pid/)?(\d{4,10})", v)
    if m:
        return m.group(1)
    try:
        u = urllib.parse.urlsplit(v)
    except ValueError:
        return None
    if u.scheme not in ("http", "https") or u.hostname not in DL_HOSTS:
        return None
    # viewer pages: /pid/<PID>, optionally followed by numeric bundle and content positions
    m = re.fullmatch(r"/(?:[a-z]{2}/)?(?:pid|info:ndljp/pid)/(\d{4,10})(?:/\d{1,6}){0,2}/?", u.path)
    return m.group(1) if m else None


def load_providers() -> dict:
    """The NDL API provider table snapshot shipped with this skill (ndl_providers.json)."""
    path = Path(__file__).with_name("ndl_providers.json")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


class NDLSearch:
    """Client for NDL Search OpenSearch / SRU and NDL Digital Collections manifests."""

    OPENSEARCH_URL = "https://ndlsearch.ndl.go.jp/api/opensearch"
    SRU_URL = "https://ndlsearch.ndl.go.jp/api/sru"
    PERMALINK = "https://ndlsearch.ndl.go.jp/books/{token}"
    VIEWER = "https://dl.ndl.go.jp/pid/{pid}"
    MANIFEST = "https://dl.ndl.go.jp/api/iiif/{pid}/manifest.json"
    USER_AGENT = f"humanities-skills/ndl-search/{VERSION} (+https://github.com/kltng/humanities-skills)"

    MAX_POSITION = 500       # NDL: positions after 500 cannot be fetched (OpenSearch and SRU)
    MAX_PER_CALL = 500       # NDL: cnt / maximumRecords at most 500

    def __init__(self, min_interval: float = 2.0, timeout: float = 30.0,
                 user_agent: str = USER_AGENT,
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic,
                 max_retries: int = MAX_RETRIES, wait_budget: float = WAIT_BUDGET):
        # 2 s between requests is OUR choice; NDL publishes no number (help §17-4).
        self.min_interval = min_interval
        self.timeout = timeout
        self.user_agent = user_agent
        self.max_retries = max_retries
        self.wait_budget = wait_budget
        self._sleep = sleep
        self._clock = clock
        self._providers: Optional[dict] = None

    # ── HTTP ────────────────────────────────────────────────────

    def _spacing_needed(self) -> float:
        """Seconds still needed before the next request (min_interval since the last one, any client)."""
        if _SHARED["clock"] == self._clock and _SHARED["last"] is not None:
            gap = self._clock() - _SHARED["last"]
            if 0 <= gap < self.min_interval:
                return self.min_interval - gap
        return 0.0

    def _mark_request(self) -> None:
        _SHARED["last"] = self._clock()
        _SHARED["clock"] = self._clock

    def _http_get(self, url: str) -> tuple:
        """One GET, whole body read. (status, headers, body bytes, truncated?). Never raises HTTPError."""
        req = urllib.request.Request(url, headers={"User-Agent": self.user_agent,
                                                   "Accept": "application/xml, application/json;q=0.9, */*;q=0.5"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                status = getattr(resp, "status", None) or resp.getcode() or 200
                headers = {k.lower(): v for k, v in (resp.headers.items() if resp.headers else [])}
                try:
                    return status, headers, resp.read(), False
                except http.client.IncompleteRead as e:
                    return status, headers, e.partial or b"", True
        except HTTPError as e:
            headers = {k.lower(): v for k, v in (e.headers.items() if e.headers else [])}
            truncated = False
            try:
                body = e.read() or b""
            except http.client.IncompleteRead as ie:
                body, truncated = ie.partial or b"", True
            except Exception:  # noqa: BLE001 - some HTTPError objects have no body
                body = b""
            finally:
                e.close()
            return e.code, headers, body, truncated

    def _hold_left(self, host: str, me: object) -> Optional[tuple]:
        """(seconds left, hold) if another call published a wait for this host; else None."""
        h = _SHARED["hold"].get(host)
        if not h or h["clock"] != self._clock or h["owner"] is me:
            return None
        left = h["until"] - self._clock()
        if left <= 0:
            _SHARED["hold"].pop(host, None)
            return None
        return left, h

    def _publish_hold(self, host: str, seconds: float, status: str, terminal: bool, owner: object,
                      why: str) -> None:
        """Record (under _LOCK) when this host may be asked again. Other callers respect it."""
        _SHARED["hold"][host] = {"until": self._clock() + seconds, "status": status, "terminal": terminal,
                                 "owner": owner, "why": why, "clock": self._clock}

    def _fetch(self, url: str) -> str:
        """GET with the process lock, spacing, host holds and the 429/503 retry policy.

        Everything that decides when the host may be asked again (spacing, the server's
        Retry-After, our own back-off and cooldown) is checked and published while holding
        _LOCK, so no other caller in this process can slip a request in between. The 90 s
        budget covers every wait of this call, and is checked before each wait.
        Returns the body text, or raises _Failure."""
        host = urllib.parse.urlsplit(url).hostname or ""
        me = object()
        waited, retries = 0.0, 0
        pending: Optional[tuple] = None          # last 429/503 (status, body) when we are retrying
        while True:
            step = 0.0
            with _LOCK:
                held = self._hold_left(host, me)
                if held and held[1]["terminal"]:
                    left, h = held
                    raise _Failure(h["status"], f"{host} is on hold: {h['why']}; about {int(left) + 1} s left. "
                                   "No request was sent.", retry_after=left, retry_at=_retry_at(left))
                need = max(self._spacing_needed(), held[0] if held else 0.0)
                if waited + need > self.wait_budget:
                    if pending:
                        st = "rate_limited" if pending[0] == 429 else "unavailable"
                        raise _Failure(st, f"HTTP {pending[0]} and the 90 s wait budget is used up; gave up after "
                                       f"{retries} request(s). Wait and try again in a few minutes.",
                                       http_status=pending[0], retry_after=need, retry_at=_retry_at(need),
                                       body=pending[1])
                    if not held:
                        # Our own spacing (min_interval) is longer than this call's wait budget.
                        raise _Failure("rate_limited", f"this client's own spacing needs about {int(math.ceil(need))} s "
                                       f"before the next request to {host}, more than its wait budget of "
                                       f"{self.wait_budget:g} s. No request was sent. Wait, or raise wait_budget / "
                                       "lower min_interval.", retry_after=need, retry_at=_retry_at(need),
                                       limited_by="client")
                    left, h = held
                    raise _Failure(h["status"], f"another request to {host} is waiting ({h['why']}) for about "
                                   f"{int(left) + 1} s, longer than this call may wait. No request was sent.",
                                   retry_after=left, retry_at=_retry_at(left))
                if need:
                    self._sleep(need)
                    waited += need
                self._mark_request()
                try:
                    status, headers, raw, truncated = self._http_get(url)
                except (URLError, TimeoutError, OSError, http.client.HTTPException) as e:
                    reason = getattr(e, "reason", e)
                    raise _Failure("error", f"network error: {type(e).__name__}: {reason}") from e
                body = raw.decode("utf-8", errors="replace")
                if truncated:
                    raise _Failure("error", f"truncated response (HTTP {status}): the connection closed after "
                                   f"{len(raw)} bytes", http_status=status, body=body)
                if status in (429, 503):
                    st = "rate_limited" if status == 429 else "unavailable"
                    ra = parse_retry_after(headers.get("retry-after"))
                    wait = ra if ra is not None else RETRY_WAITS[min(retries, len(RETRY_WAITS) - 1)]
                    step = max(wait, self.min_interval)   # spacing is part of the wait, not on top of it
                    if retries >= self.max_retries or not math.isfinite(step) or waited + step > self.wait_budget:
                        retry_after = wait if (ra is not None and math.isfinite(wait)) else None
                        retry_at = _retry_at(retry_after) if retry_after is not None else "unknown"
                        if retry_after is not None:
                            why = f"the server asked for {int(math.ceil(retry_after))} s (Retry-After)"
                            cool = retry_after
                        elif ra is not None:
                            why = "the server asked for a very long wait (Retry-After too large to use)"
                            cool = NO_HEADER_COOLDOWN
                        else:
                            why = (f"our client pauses {int(NO_HEADER_COOLDOWN)} s after a final HTTP {status} "
                                   "(our choice; NDL gave no Retry-After)")
                            cool = NO_HEADER_COOLDOWN
                        if cool > 0:
                            self._publish_hold(host, cool, st, True, me, why)   # before the lock is released
                        what = "NDL's concurrent-access limit (HTTP 429)" if status == 429 \
                            else "service unavailable (HTTP 503)"
                        if retry_after is not None:
                            when = f"after about {int(math.ceil(retry_after))} s (at {retry_at})"
                        elif ra is not None:
                            when = "after a very long time the server asked for (time unknown)"
                        else:
                            when = "in a few minutes (the server gave no Retry-After)"
                        raise _Failure(st, f"{what}; gave up after {retries + 1} request(s). Wait and try again "
                                       f"{when}.", http_status=status, retry_after=retry_after,
                                       retry_at=retry_at, body=body)
                    why = (f"the server asked for {int(math.ceil(wait))} s (Retry-After)" if ra is not None
                           else f"our client backs off {int(wait)} s after HTTP {status} (our choice)")
                    self._publish_hold(host, step, st, False, me, why)      # before the lock is released
                    pending = (status, body)
            if step:
                self._sleep(step)                 # outside the lock; others see the published hold
                waited += step
                retries += 1
                continue
            break

        if headers.get("x-amzn-waf-action"):
            raise _Failure("unavailable", "the site's web firewall asked for a browser challenge "
                           f"(HTTP {status}, x-amzn-waf-action: {headers['x-amzn-waf-action']}); "
                           "no data was sent", http_status=status, body=body)
        if status >= 400:
            raise _Failure("error", f"HTTP {status}: {body.strip()[:200]}", http_status=status, body=body)
        if not body.strip():
            raise _Failure("unavailable", f"empty response (HTTP {status}, no body); cause unknown",
                           http_status=status, body=body)
        return body

    @staticmethod
    def _url(base: str, params: dict) -> str:
        clean = {k: v for k, v in params.items() if v is not None and v != ""}
        # urlencode sends Chinese/Japanese text as UTF-8 percent-encoding.
        return base + "?" + urllib.parse.urlencode(clean)

    @staticmethod
    def _envelope(url: str, start: Optional[int] = None) -> dict:
        return {"status": "ok", "total": None, "start": start, "count": 0, "items": [],
                "next_start": None, "request_url": url}

    @staticmethod
    def _fail(env: dict, f: _Failure, raw: bool) -> dict:
        env["status"] = f.status
        env["error"] = f.message
        if f.http_status is not None:
            env["http_status"] = f.http_status
        if f.status in ("rate_limited", "unavailable") and (f.retry_after is not None or f.retry_at):
            env["retry_after"] = f.retry_after
            env["retry_at"] = f.retry_at or "unknown"
        if f.limited_by:
            env["limited_by"] = f.limited_by          # "client": our own spacing, not the server
        if raw and f.body is not None:
            env["raw"] = f.body
        return env

    # ── Providers (offline table) ───────────────────────────────

    def _table(self) -> dict:
        if self._providers is None:
            self._providers = load_providers()
        return self._providers

    def _notes(self, nums: list) -> list:
        fn = self._table().get("footnotes", {})
        return [fn[n] for n in nums if n in fn]

    def terms_text(self, t: dict) -> str:
        legend = self._table().get("legend", {})
        if "license" in t:
            return f"{t['license']} ({t.get('license_url')})" if t.get("license_url") else t["license"]
        nc, c = t.get("noncommercial", "?"), t.get("commercial", "?")
        return f"non-commercial: {nc} {legend.get(nc, '')}; commercial: {c} {legend.get(c, '')}".strip()

    def _row_terms(self, r: dict) -> dict:
        return {"text": self.terms_text(r["metadata_terms"]), "notes": self._notes(r.get("notes", []))}

    def provider(self, code: Optional[str], rights_uri: Optional[str] = None,
                 rights_label: Optional[str] = None, provenance: Optional[str] = None,
                 evidence: Optional[str] = None) -> dict:
        """Who supplied a record, and its metadata terms, from its repository number.

        Effective terms, in this order: the record's own rights URI > the provider-table
        row (with its footnotes) > "candidates differ, see provider table" > unknown.
        Facets and dpid filters never decide the provider of one record."""
        tbl = self._table()
        rows = [r for r in tbl["providers"] if code and r["repository_no"] == code]
        out: dict[str, Any] = {
            "repository_no": code, "evidence": evidence, "provenance_name": provenance,
            "name": None, "institution": None, "ndl_made": None,
            "record_rights": {"uri": rights_uri, "label": rights_label} if rights_uri else None,
            "table_terms": None, "candidates": [], "effective_terms": None,
            "table": PROVIDER_TABLE_URL, "table_checked": tbl.get("checked")}
        out["candidates"] = [{"provider": r["provider"], "institution": r["institution"], "dpid": r["dpid"],
                              **self._row_terms(r)} for r in rows]
        names = _dedupe([r["provider"] for r in rows])
        insts = _dedupe([r["institution"] for r in rows])
        if rows:
            out["name"] = names[0] if len(names) == 1 else None
            out["institution"] = insts[0] if len(insts) == 1 else None
            out["ndl_made"] = insts == ["国立国会図書館"]
        if provenance and not out["name"]:
            out["name"] = provenance
        # One table answer when every row for this number has the same terms and notes.
        distinct = _dedupe([json.dumps(self._row_terms(r), ensure_ascii=False, sort_keys=True) for r in rows])
        if len(distinct) == 1:
            out["table_terms"] = json.loads(distinct[0])
        if rights_uri:
            out["effective_terms"] = {"basis": "record_rights",
                                      "text": f"{rights_label} ({rights_uri})" if rights_label else rights_uri,
                                      "notes": out["table_terms"]["notes"] if out["table_terms"] else []}
        elif out["table_terms"]:
            out["effective_terms"] = {"basis": "provider_table", **out["table_terms"]}
            if out["table_terms"]["notes"]:
                out["effective_terms"]["text"] += " — see the provider-table note(s)"
        elif rows:
            out["effective_terms"] = {"basis": "candidates", "notes": [],
                                      "text": f"depends on the data provider: {len(rows)} providers share this "
                                              "repository number with different terms; see candidates and "
                                              f"the provider table {PROVIDER_TABLE_URL}"}
        else:
            out["effective_terms"] = {"basis": "unknown", "notes": [],
                                      "text": "unknown: this repository number is not in NDL's API provider "
                                              f"table (snapshot {tbl.get('checked')}); see {PROVIDER_TABLE_URL}"}
        return out

    def find_provider(self, key: str) -> list[dict]:
        """Rows of the provider table matching a repository number or a dpid (with notes)."""
        rows = [r for r in self._table()["providers"] if key and key in (r["repository_no"], r["dpid"])]
        return [dict(r, note_texts=self._notes(r.get("notes", []))) for r in rows]

    # ── OpenSearch ──────────────────────────────────────────────

    def search(self, any: Optional[str] = None, title: Optional[str] = None,  # noqa: A002
               creator: Optional[str] = None, publisher: Optional[str] = None,
               isbn: Optional[str] = None, ndc: Optional[str] = None,
               from_: Optional[str] = None, until: Optional[str] = None,
               dpid: Optional[str] = None, mediatype: Optional[str] = None,
               digitized_publisher: Optional[str] = None,
               cnt: int = 20, idx: int = 1, raw: bool = False) -> dict:
        """Search with OpenSearch (RSS). Several words in one field = AND; fields are ANDed.

        `idx` is 1-based. NDL serves positions 1-500 only; `cnt` is at most 500."""
        vals = {"any": any, "title": title, "creator": creator, "publisher": publisher,
                "digitized_publisher": digitized_publisher, "isbn": isbn, "ndc": ndc,
                "from": from_, "until": until, "dpid": dpid, "mediatype": mediatype}
        vals = {k: (str(v).strip() if v is not None else None) for k, v in vals.items()}
        if not [v for k, v in vals.items() if v and k != "dpid"]:
            raise ValueError("Give at least one non-blank search field (any, title, creator, publisher, "
                             "isbn, ndc, ...). NDL does not allow a search by dpid alone.")
        for k in ("from", "until"):
            if vals[k] and not re.fullmatch(r"\d{4}(-\d{2}(-\d{2})?)?", vals[k]):
                raise ValueError(f"{k} must be YYYY, YYYY-MM or YYYY-MM-DD")
        idx, cnt, note = self._window(idx, cnt)
        url = self._url(self.OPENSEARCH_URL, {**vals, "idx": idx, "cnt": cnt})
        env = self._envelope(url, idx)
        if note:
            env["note"] = note
        try:
            body = self._fetch(url)
        except _Failure as f:
            return self._fail(env, f, raw)
        if raw:
            env["raw"] = body
        try:
            self._parse_opensearch(body, env)
        except (ET.ParseError, ValueError) as e:
            env.update(status="error", error=f"unexpected answer from NDL OpenSearch: {e}",
                       total=None, count=0, items=[], next_start=None)
        return env

    def _window(self, start: int, count: int) -> tuple[int, int, Optional[str]]:
        start, count = int(start), int(count)
        if start < 1:
            raise ValueError("start/idx is 1-based: use 1 or more")
        if start > self.MAX_POSITION:
            raise ValueError(f"NDL serves only the first {self.MAX_POSITION} positions of a result. "
                             "Narrow the search (add a title, date range, ndc or dpid).")
        if count < 1:
            raise ValueError("count must be 1 or more")
        note = None
        last = min(start + count - 1, self.MAX_POSITION, start + self.MAX_PER_CALL - 1)
        if last - start + 1 < count:
            note = (f"count reduced to {last - start + 1}: NDL gives at most {self.MAX_PER_CALL} per call "
                    f"and nothing after position {self.MAX_POSITION}")
        return start, last - start + 1, note

    def _parse_opensearch(self, body: str, env: dict) -> None:
        root = ET.fromstring(body)
        if root.tag == "error":
            raise _Shape(f"NDL error {root.findtext('code')}: {root.findtext('message')}")
        if root.tag != "rss":
            raise _Shape(f"expected RSS, got <{_local(root.tag)}>")
        channel = root.find("channel")
        if channel is None:
            raise _Shape("no <channel> in the answer")
        tot = channel.findtext("openSearch:totalResults", namespaces=NS)
        if tot is None or not tot.strip().isdigit():
            raise _Shape("no openSearch:totalResults in the answer")
        total = int(tot.strip())
        st = channel.findtext("openSearch:startIndex", namespaces=NS)
        start = int(st) if st and st.strip().isdigit() else env.get("start") or 1
        items = [self._os_item(it) for it in channel.findall("item")]
        if total > 0 and not items and start <= min(total, self.MAX_POSITION):
            raise _Shape(f"totalResults is {total} but the answer has no items")
        env.update(total=total, start=start, count=len(items), items=items)
        env["status"] = "zero" if total == 0 else "ok"
        env["next_start"] = self._next(start, len(items), total)

    def _next(self, start: int, count: int, total: Optional[int]) -> Optional[int]:
        nxt = start + count
        if count == 0 or total is None or nxt > total or nxt > self.MAX_POSITION:
            return None
        return nxt

    def _os_item(self, it: ET.Element) -> dict:
        link = _txt(it.find("link")) or _txt(it.find("guid"))
        token = _token_in_about(link)
        identifiers = [{"type": "NDLSearchItemNo", "value": token}] if token else []
        for el in it.findall("dc:identifier", NS):
            t = (el.get(XSI_TYPE) or "").split(":")[-1] or "identifier"
            if _txt(el):
                identifiers.append({"type": t, "value": _txt(el)})
        for el in it.findall("dc:subject", NS):
            t = (el.get(XSI_TYPE) or "").split(":")[-1]
            if t.startswith(("NDC", "NDLC")) and _txt(el):
                identifiers.append({"type": t, "value": _txt(el)})
        links = [{"role": "permalink", "url": link}] if link else []
        digital = []
        for el in it.findall("rdfs:seeAlso", NS):
            url = el.get(RDF_RESOURCE)
            if not url or url == link:
                continue
            pid = parse_pid(url)
            if pid:
                links.append({"role": "viewer", "url": url})
                digital.append(self._digital(pid))
            elif _token_in_about(url):
                links.append({"role": "permalink", "url": url})
            else:
                # A record at a partner system or a library catalogue. OpenSearch does
                # not say which library a link belongs to; use `record` for that.
                links.append({"role": "source_record", "url": url})
        dates = [_txt(e) for e in it.findall("dc:date", NS)] + [_txt(e) for e in it.findall("dcterms:issued", NS)]
        dates = [d for d in dates if d]
        code = token.split("-")[0] if token else None
        return {
            "source_id": token,
            "title": _txt(it.find("dc:title", NS)) or _txt(it.find("title")),
            "title_reading": _txt(it.find("dcndl:titleTranscription", NS)),
            "creators": [t for t in (_txt(e) for e in it.findall("dc:creator", NS)) if t],
            "creator_readings": [t for t in (_txt(e) for e in it.findall("dcndl:creatorTranscription", NS)) if t],
            "publishers": [t for t in (_txt(e) for e in it.findall("dc:publisher", NS)) if t],
            "date": dates[0] if dates else None,
            "issued": _txt(it.find("dcterms:issued", NS)),
            "extent": _txt(it.find("dc:extent", NS)),
            "categories": [t for t in (_txt(e) for e in it.findall("category")) if t],
            "identifiers": _dedupe(identifiers),
            "links": _dedupe(links),
            "digital_copies": digital,
            "provider": self.provider(code, evidence="item number in the permalink") if code else None,
            "holdings": None,         # OpenSearch has no holdings; use record() / SRU
            "source_records": None,
            "status": "ok",
        }

    def _digital(self, pid: str, **extra: Any) -> dict:
        d = {"pid": pid, "viewer": self.VIEWER.format(pid=pid),
             "manifest_to_try": self.MANIFEST.format(pid=pid)}
        d.update({k: v for k, v in extra.items() if v is not None})
        return d

    # ── SRU ─────────────────────────────────────────────────────

    @staticmethod
    def cql(**fields: Any) -> str:
        """Build a CQL query: cql(title='儒学年表', from_='1900', until='1950').

        Only NDL's documented indexes are allowed (see CQL_INDEXES). Values are quoted
        and escaped; NDL's own examples put spaces around '='. Fields are joined with AND."""
        parts = []
        for k, v in fields.items():
            if v is None or str(v).strip() == "":
                continue
            k = k.rstrip("_")
            if k not in CQL_INDEXES:
                raise ValueError(f"unknown CQL index {k!r}; use one of: {', '.join(CQL_INDEXES)}")
            v = str(v).strip().replace("\\", "\\\\").replace('"', '\\"')
            parts.append(f'{k} = "{v}"')
        if not parts:
            raise ValueError("Give at least one field")
        return " AND ".join(parts)

    def sru(self, query: str, start: int = 1, maximum: int = 10, schema: str = "dcndl_v3",
            only_bib: bool = False, raw: bool = False) -> dict:
        """SRU searchRetrieve with a CQL query. Full DC-NDL records with holdings and facets.

        schema: 'dcndl_v3' (default; adds the provider name and a rights URI) or 'dcndl'.
        only_bib=True asks NDL to leave out item (holding) data: holdings are then None.
        start is 1-based; positions > 500 cannot be fetched."""
        if schema not in SCHEMAS:
            raise ValueError(f"schema must be one of {', '.join(SCHEMAS)}")
        query = (query or "").strip()
        if not query:
            raise ValueError("Give a CQL query, e.g. title=\"儒学年表\"")
        start, maximum, note = self._window(start, maximum)
        params = {"operation": "searchRetrieve", "version": "1.2", "query": query,
                  "startRecord": start, "maximumRecords": maximum,
                  "recordSchema": schema, "recordPacking": "xml",
                  "onlyBib": "true" if only_bib else None}
        url = self._url(self.SRU_URL, params)
        env = self._envelope(url, start)
        env["query"] = query
        if note:
            env["note"] = note
        try:
            body = self._fetch(url)
        except _Failure as f:
            return self._fail(env, f, raw)
        if raw:
            env["raw"] = body
        try:
            self._parse_sru(body, env, start, only_bib)
        except (ET.ParseError, ValueError) as e:
            env.update(status="error", error=f"unexpected answer from NDL SRU: {e}",
                       total=None, count=0, items=[], next_start=None)
            env.pop("facets", None)
        return env

    @staticmethod
    def _fragment(el: Optional[ET.Element]) -> Optional[ET.Element]:
        """The XML inside an element: a child element (packing=xml) or escaped text (packing=string)."""
        if el is None:
            return None
        kids = list(el)
        if kids:
            return kids[0]
        text = (el.text or "").strip()
        if text.startswith("<"):
            return ET.fromstring(text)
        return None

    def _parse_sru(self, body: str, env: dict, start: int, only_bib: bool = False) -> None:
        root = ET.fromstring(body)
        if root.tag == "error":
            raise _Shape(f"NDL error {root.findtext('code')}: {root.findtext('message')}")
        if root.tag != "{%s}searchRetrieveResponse" % NS["srw"]:
            raise _Shape(f"expected an SRU searchRetrieveResponse, got <{_local(root.tag)}>")
        diags = [(_txt(d.find("diag:message", NS)) or _txt(d.find("diag:details", NS)) or "?")
                 for d in root.iter("{%s}diagnostic" % NS["diag"])]
        records = root.findall("srw:records/srw:record", NS)
        total_txt = root.findtext("srw:numberOfRecords", namespaces=NS)
        total = int(total_txt) if total_txt and total_txt.strip().isdigit() else None
        if diags:
            if all(d == NO_RECORD for d in diags) and not records and total in (None, 0):
                env.update(status="zero", total=0, count=0, items=[], next_start=None, facets={})
                env["facets_note"] = "Facets count the whole result set; they do not say who holds one record."
                return
            env.update(status="error", error="SRU diagnostic: " + "; ".join(diags), total=total)
            return
        if total is None:
            raise _Shape("no numberOfRecords in the answer")
        facets: dict[str, dict] = {}
        frag = self._fragment(root.find("srw:extraResponseData", NS))
        if frag is not None:
            for lst in frag.iter():
                if _local(lst.tag) != "lst":
                    continue
                facets[lst.get("name")] = {i.get("name"): int(i.text) for i in lst
                                           if _local(i.tag) == "int" and i.text and i.text.strip().isdigit()}
        items = []
        for rec in records:
            rdf = self._fragment(rec.find("srw:recordData", NS))
            if rdf is None or rdf.tag != "{%s}RDF" % NS["rdf"] or rdf.find("dcndl:BibResource", NS) is None:
                schema = rec.findtext("srw:recordSchema", namespaces=NS)
                raise _Shape(f"unrecognised record shape (recordSchema {schema}); expected DC-NDL rdf:RDF "
                             "with dcndl:BibResource")
            item = self._dcndl_item(rdf, only_bib)
            pos = rec.findtext("srw:recordPosition", namespaces=NS)
            item["position"] = int(pos) if pos and pos.strip().isdigit() else None
            items.append(item)
        if total > 0 and not items and start <= min(total, self.MAX_POSITION):
            raise _Shape(f"numberOfRecords is {total} but the answer has no records")
        nxt_txt = root.findtext("srw:nextRecordPosition", namespaces=NS)
        nxt = int(nxt_txt) if nxt_txt and nxt_txt.strip().isdigit() else 0
        env.update(total=total, start=start, count=len(items), items=items, facets=facets)
        env["facets_note"] = "Facets count the whole result set; they do not say who holds one record."
        env["status"] = "zero" if total == 0 else "ok"
        env["next_start"] = nxt if start < nxt <= self.MAX_POSITION else None

    def _dcndl_item(self, rdf: ET.Element, only_bib: bool = False) -> dict:
        admin = rdf.find("dcndl:BibAdminResource", NS)
        bibs = rdf.findall("dcndl:BibResource", NS)     # dcndl (v2) splits it in two
        about = admin.get(RDF_ABOUT) if admin is not None else (bibs[0].get(RDF_ABOUT) if bibs else "")
        token = _token_in_about(about)

        def all_(path: str) -> list[ET.Element]:
            out: list[ET.Element] = []
            for b in bibs:
                out.extend(b.findall(path, NS))
            return out

        def texts(path: str) -> list[str]:
            return _dedupe([t for t in (_txt(e) for e in all_(path)) if t])

        title = next(iter(texts("dcterms:title")), None) or next(iter(texts("dc:title/rdf:Description/rdf:value")), None)
        reading = next(iter(texts("dc:title/rdf:Description/dcndl:transcription")), None)
        creators, readings, authority = [], [], []
        for ag in all_("dcterms:creator/foaf:Agent"):
            n = _txt(ag.find("foaf:name", NS))
            if n:
                creators.append(n)
            r = _txt(ag.find("dcndl:transcription", NS))
            if r:
                readings.append(r)
            a = ag.get(RDF_ABOUT) or next((s.get(RDF_RESOURCE) for s in ag.findall("rdfs:seeAlso", NS)), None)
            if a:
                authority.append(a)
        if not creators:
            creators = texts("dc:creator")
        identifiers = [{"type": "NDLSearchItemNo", "value": token}] if token else []
        identifiers += self._typed_ids(all_("dcterms:identifier"))
        for el in all_("dc:subject"):
            t = (el.get(RDF_DATATYPE) or "").rsplit("/", 1)[-1]
            if t.startswith(("NDC", "NDLC")) and _txt(el):
                identifiers.append({"type": t, "value": _txt(el)})
        identifiers = _dedupe(identifiers)
        issued = next(iter(texts("dcterms:issued")), None)
        links = [{"role": "permalink", "url": self.PERMALINK.format(token=token)}] if token else []
        for a in authority:
            links.append({"role": "authority", "url": a})
        for el in all_("dcterms:relation"):
            if el.get(RDF_RESOURCE):
                links.append({"role": "source_record", "url": el.get(RDF_RESOURCE)})
        # provider of THIS record: bibRecordCategory (+ v3 provenance and rights)
        code, evidence, rights_uri, rights_label = None, None, None, None
        prov_name = None
        if admin is not None:
            code = _txt(admin.find("dcndl:bibRecordCategory", NS))
            if code:
                evidence = "dcndl:bibRecordCategory"
            names = []
            for p in admin.findall("dcterms:provenance/rdf:Description", NS):
                for n in p.findall("foaf:name", NS):
                    if _txt(n):
                        names.append((n.get(XML_LANG), _txt(n)))
            prov_name = next((t for lang, t in names if lang in (None, "ja")), None) or \
                next((t for _, t in names), None)
            r = admin.find("dcndl:rights", NS)
            if r is not None and r.get(RDF_RESOURCE):
                rights_uri, rights_label = r.get(RDF_RESOURCE), r.get(RDFS_LABEL)
        if not code and token:
            code, evidence = token.split("-")[0], "item number in the record URI"
        material_access = [{"value": v, "source": "dcndl:BibResource (record level)"}
                           for v in texts("dcterms:accessRights")]
        holdings: Optional[list] = None if only_bib else []
        sources: Optional[list] = None if only_bib else []
        digital: Optional[list] = None if only_bib else []
        if not only_bib:
            for it in rdf.findall("dcndl:Item", NS):
                self._item_entry(it, holdings, sources, digital)
            # Material-level access conditions (on the BibResource) belong to the PID that the
            # same BibResource links; attach them to that copy, keeping their source.
            mat_pids = set(p for p in (parse_pid(e.get(RDF_RESOURCE) or "") for e in all_("rdfs:seeAlso")) if p)
            mat_pids |= set(p for p in (parse_pid(i["value"]) for i in identifiers if i["type"] == "NDLJP") if p)
            for d in digital:
                if d["pid"] in mat_pids and material_access:
                    d["material_access_rights"] = [dict(m) for m in material_access]
                links.append({"role": "viewer", "url": d["viewer"]})
        item = {
            "source_id": token,
            "title": title,
            "title_reading": reading,
            "creators": creators,
            "creator_readings": readings,
            "publishers": _dedupe([t for t in (_txt(e) for e in all_("dcterms:publisher/foaf:Agent/foaf:name")) if t]),
            "date": issued or next(iter(texts("dcterms:date")), None),
            "date_display": next(iter(texts("dcterms:date")), None),
            "issued": issued,
            "extent": next(iter(texts("dcterms:extent")), None),
            "language": texts("dcterms:language"),
            "descriptions": texts("dcterms:description"),
            "material_types": _dedupe([e.get(RDFS_LABEL) for e in all_("dcndl:materialType") if e.get(RDFS_LABEL)]),
            "identifiers": identifiers,
            "links": _dedupe(links),
            "provider": self.provider(code, rights_uri, rights_label, prov_name, evidence),
            "holdings": holdings,
            "holdings_summary": None,
            "source_records": sources,
            "digital_copies": digital,
            "material_access_rights": material_access,
            "status": "ok",
        }
        if holdings is not None:
            libs = _dedupe([h["library_code"] or h["library"] for h in holdings if h["library_code"] or h["library"]])
            item["holdings_summary"] = {"entries": len(holdings), "distinct_libraries": len(libs),
                                        "other_source_records": len(sources)}
        else:
            item["holdings_note"] = "not requested (onlyBib=true): NDL left out item and holding data"
        return item

    @staticmethod
    def _typed_ids(els: list) -> list[dict]:
        out = []
        for el in els:
            t = (el.get(RDF_DATATYPE) or "").rsplit("/", 1)[-1] or "identifier"
            if _txt(el):
                out.append({"type": t, "value": _txt(el)})
        return _dedupe(out)

    def _item_entry(self, it: ET.Element, holdings: list, sources: list, digital: list) -> None:
        """One dcndl:Item → a digital copy and/or a holding, or a partner source record."""
        token = _token_in_about(it.get(RDF_ABOUT) or "")
        repo = token.split("-")[0] if token else None
        see = [s.get(RDF_RESOURCE) for s in it.findall("rdfs:seeAlso", NS) if s.get(RDF_RESOURCE)]
        ids = self._typed_ids(it.findall("dcterms:identifier", NS))
        pids = _dedupe([p for p in (parse_pid(u) for u in see) if p])
        calls = [t for t in (_txt(e) for e in it.findall("dcndl:callNumber", NS)) if t]
        # Per-copy conditions, kept on THIS entry: every accessRights value, and every
        # dcterms:rights statement (text in any language, or a guidance URL).
        access = _dedupe([t for t in (_txt(e) for e in it.findall("dcterms:accessRights", NS)) if t])
        statements = []
        for e in it.findall("dcterms:rights", NS):
            v = _txt(e) or e.get(RDF_RESOURCE)
            if v:
                statements.append({"text": v, "lang": e.get(XML_LANG)} if e.get(XML_LANG) else {"text": v})
        statements = _dedupe(statements)
        if pids:
            doi = next((u.split("doi.org/", 1)[1] for u in see if "doi.org/" in u), None)
            coll = it.find("dcndl:collection/rdf:Description/rdf:value", NS)
            r = it.find("dcndl:rights", NS)
            rights = {"uri": r.get(RDF_RESOURCE), "label": r.get(RDFS_LABEL)} if r is not None else None
            for pid in pids:
                digital.append(self._digital(pid, item_id=token, doi=doi, access_rights=access,
                                             rights=rights, rights_statements=statements,
                                             call_numbers=calls, collection=_txt(coll)))
        agent = it.find("dcndl:holdingAgent/foaf:Agent", NS)
        other = [u for u in see if not (parse_pid(u) or "doi.org/" in u or "id.ndl.go.jp/" in u
                                        or _token_in_about(u))]
        rows = self.find_provider(repo) if repo else []
        names = _dedupe([r["provider"] for r in rows])
        base = {"item_id": token, "repository_no": repo,
                "repository_name": names[0] if len(names) == 1 else None,
                "repository_candidates": len(rows) if len(names) > 1 else None,
                "identifiers": ids}
        if agent is not None:
            lib, code = _txt(agent.find("foaf:name", NS)), None
            for idel in agent.findall("dcterms:identifier", NS):
                if (idel.get(RDF_DATATYPE) or "").endswith("NDLLibCode"):
                    code = _txt(idel)
            holdings.append({
                "library": lib, "library_code": code,
                "call_numbers": calls,
                "local_call_numbers": [t for t in (_txt(e) for e in it.findall("dcndl:localCallNumber", NS)) if t],
                "availability": _txt(it.find("dcndl:availability", NS)),
                "access_rights": access, "rights_statements": statements,
                "notes": [t for t in (_txt(e) for e in it.findall("dcterms:description", NS)) if t],
                "links": [{"role": "opac", "url": u} for u in other],
                **base})
        elif not pids:
            sources.append({"links": [{"role": "source_record", "url": u} for u in other],
                            "call_numbers": calls, "access_rights": access, "rights_statements": statements,
                            **base})

    def sru_all(self, query: str, page_size: int = 100, limit: int = 500, schema: str = "dcndl_v3",
                only_bib: bool = False) -> dict:
        """Follow nextRecordPosition page by page (serially) up to `limit` records (max 500).

        Stops on: no next position, a position that does not move forward, an empty page,
        or a failed page. A failed later page gives `partial: True` with that page's status."""
        limit = min(int(limit), self.MAX_POSITION)
        env = self.sru(query, 1, min(page_size, limit), schema, only_bib)
        env["pages"] = 1
        seen = {1}
        while env["status"] == "ok" and env.get("next_start") and len(env["items"]) < limit:
            nxt = env["next_start"]
            if nxt in seen or nxt <= max(seen):
                env["note"] = f"stopped: NDL gave next position {nxt}, which does not move forward"
                env["next_start"] = None
                break
            seen.add(nxt)
            page = self.sru(query, nxt, min(page_size, limit - len(env["items"])), schema, only_bib)
            env["pages"] += 1
            if page["status"] != "ok" or not page["items"]:
                if page["status"] in ("zero", "ok"):
                    env["note"] = f"stopped: the page starting at {nxt} had no records"
                    env["next_start"] = None
                else:
                    env.update(partial=True, failed_page_start=nxt, page_status=page["status"],
                               error=page.get("error"))
                    for k in ("http_status", "retry_after", "retry_at"):
                        if k in page:
                            env[k] = page[k]
                break
            env["items"].extend(page["items"])
            env["next_start"] = page.get("next_start")
        env["count"] = len(env["items"])
        return env

    # ── Records ─────────────────────────────────────────────────

    def record(self, item: Optional[str] = None, jpno: Optional[str] = None, isbn: Optional[str] = None,
               schema: str = "dcndl_v3", raw: bool = False) -> dict:
        """Full record(s) through SRU: by item number / permalink, by JP number or by ISBN."""
        if item:
            token = parse_item_number(item)
            if not token:
                raise ValueError("Give a complete NDL Search item number like R100000002-I000000572864 "
                                 "or a permalink https://ndlsearch.ndl.go.jp/books/R...-I...")
            query = self.cql(itemno=token)
        elif jpno:
            j = str(jpno).strip()
            if not re.fullmatch(r"[0-9]{8,9}", j):
                raise ValueError("A JP number (全国書誌番号) is 8 or 9 digits, e.g. 43036177")
            query = self.cql(jpno=j)
        elif isbn:
            i = re.sub(r"[\s-]", "", str(isbn)).upper()
            if not re.fullmatch(r"\d{9}[\dX]|\d{13}", i):
                raise ValueError("An ISBN has 10 or 13 characters (digits, last may be X)")
            query = self.cql(isbn=i)
        else:
            raise ValueError("Give item, jpno or isbn")
        return self.sru(query, 1, 10, schema=schema, raw=raw)

    # ── NDL Digital Collections ─────────────────────────────────

    def manifest(self, pid: str, raw: bool = False) -> dict:
        """Fetch and check the IIIF manifest of an NDL Digital Collections PID.

        A PID does not promise a manifest, nor reuse rights for the images."""
        p = parse_pid(str(pid))
        if not p:
            raise ValueError("Give a PID like 969133, info:ndljp/pid/969133 or https://dl.ndl.go.jp/pid/969133")
        url = self.MANIFEST.format(pid=p)
        env = {"status": "ok", "pid": p, "viewer": self.VIEWER.format(pid=p), "request_url": url,
               "links": [{"role": "viewer", "url": self.VIEWER.format(pid=p)}]}
        try:
            body = self._fetch(url)
        except _Failure as f:
            if f.http_status == 404:
                detail = (f.body or "").strip()[:120]
                f = _Failure("unavailable", "no IIIF manifest for this PID (HTTP 404"
                             + (f": {detail}" if detail else "") + "). Keep the viewer link and the PID "
                             "for citation; the 404 does not say why.", http_status=404, body=f.body)
            return self._fail(env, f, raw)
        if raw:
            env["raw"] = body
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            env.update(status="unavailable", error="the answer is not JSON, so not a IIIF manifest")
            return env
        info = self.check_manifest(data)
        if not info:
            env.update(status="unavailable", error="the answer is JSON but not a valid IIIF manifest "
                                                   "(no proper canvases)")
            return env
        env.update(info)
        env["links"].append({"role": "iiif_manifest", "url": url})
        return env

    @staticmethod
    def _label(v: Any, depth: int = 0) -> Optional[str]:
        """A string from a IIIF label/value (string, list, {'@value'}, or v3 language map)."""
        if depth > 4:
            return None
        if isinstance(v, str):
            return v
        if isinstance(v, list):
            for x in v:
                s = NDLSearch._label(x, depth + 1)
                if s:
                    return s
            return None
        if isinstance(v, dict):
            if "@value" in v:
                return NDLSearch._label(v["@value"], depth + 1)
            for k in ("ja", "none", "en"):
                if k in v:
                    return NDLSearch._label(v[k], depth + 1)
            for x in v.values():
                s = NDLSearch._label(x, depth + 1)
                if s:
                    return s
        return None

    @staticmethod
    def check_manifest(data: Any) -> Optional[dict]:
        """Title, canvas count, attribution if `data` is a IIIF Presentation 2 or 3 manifest; else None."""
        if not isinstance(data, dict):
            return None
        kind = data.get("@type") or data.get("type")
        if kind == "sc:Manifest":
            seqs = data.get("sequences")
            if not isinstance(seqs, list) or not seqs or not isinstance(seqs[0], dict):
                return None
            canvases = seqs[0].get("canvases")
            ok = lambda c: isinstance(c, dict) and c.get("@type") == "sc:Canvas"  # noqa: E731
        elif kind == "Manifest":
            canvases = data.get("items")
            ok = lambda c: isinstance(c, dict) and c.get("type") == "Canvas"  # noqa: E731
        else:
            return None
        if not isinstance(canvases, list) or not canvases or not all(ok(c) for c in canvases):
            return None
        lab = NDLSearch._label
        out: dict[str, Any] = {"title": lab(data.get("label")), "canvas_count": len(canvases),
                               "iiif_version": 2 if kind == "sc:Manifest" else 3}
        if data.get("attribution") is not None and lab(data["attribution"]):
            out["attribution"] = lab(data["attribution"])
        rs = data.get("requiredStatement")
        if isinstance(rs, dict) and lab(rs.get("value")):
            out["attribution"] = f"{lab(rs.get('label')) or 'Attribution'}: {lab(rs.get('value'))}"
        for k in ("license", "rights"):
            v = data.get(k)
            if isinstance(v, str) and v:
                out["license"] = v
                break
        meta = data.get("metadata")
        if isinstance(meta, list):
            for m in meta:
                if isinstance(m, dict) and lab(m.get("label")) == "Persistent ID" and lab(m.get("value")):
                    out["persistent_id"] = lab(m.get("value"))
                    break
        return out


# ── Command line ────────────────────────────────────────────────

def _cond_lines(entry: dict, pad: str, access: bool = True) -> list:
    """Per-copy access conditions and rights statements, shown in full."""
    out = []
    if access:
        for a in entry.get("access_rights") or []:
            out.append(f"{pad}access: {a}")
    for r in entry.get("rights_statements") or []:
        out.append(f"{pad}rights statement: {r['text']}" + (f" [{r['lang']}]" if r.get("lang") else ""))
    return out


def _fmt_item(i: int, it: dict, full: bool = False) -> str:
    title = it.get("title") or "(no title)"
    head = f"{i}. {title}" + (f"  [{it['title_reading']}]" if it.get("title_reading") else "")
    lines = [head]
    if it.get("creators"):
        cr = "; ".join(it["creators"])
        if it.get("creator_readings"):
            cr += "  (" + "; ".join(it["creator_readings"]) + ")"
        lines.append(f"   by: {cr}")
    pub = "; ".join(it.get("publishers") or [])
    date = it.get("date") or ""
    if it.get("date_display") and it.get("date_display") != date:
        date += f" ({it['date_display']})"
    if pub or date:
        lines.append(f"   {pub}{', ' if pub and date else ''}{date}")
    lines.append(f"   item number: {it.get('source_id')}")
    ids = [f"{d['type']} {d['value']}" for d in it.get("identifiers", []) if d["type"] != "NDLSearchItemNo"]
    if ids:
        lines.append("   ids: " + " · ".join(ids))
    for l in it.get("links", []):
        if l["role"] in ("permalink", "viewer") or full:
            lines.append(f"   {l['role']}: {l['url']}")
    pv = it.get("provider")
    if pv:
        name = pv.get("name") or ("provider unknown (number not in NDL's provider table)" if not pv.get("candidates")
                                  else f"one of {len(pv['candidates'])} providers with this number")
        lines.append(f"   provider: {pv.get('repository_no')} {name}"
                     + (f" ({pv['institution']})" if pv.get("institution") else "")
                     + (f" [from {pv['evidence']}]" if full and pv.get("evidence") else ""))
        if full:
            et = pv.get("effective_terms") or {}
            lines.append(f"   metadata terms ({et.get('basis')}): {et.get('text')}")
            if pv.get("record_rights"):
                rr = pv["record_rights"]
                lines.append(f"   record rights: {rr.get('label') or ''} {rr.get('uri')}".rstrip())
            if pv.get("table_terms") and et.get("basis") != "provider_table":
                lines.append(f"   provider table says: {pv['table_terms']['text']}")
            for n in et.get("notes") or []:
                lines.append(f"   note ({n['note']}): {n['text']} <{n['url']}>")
    if full:
        for m in it.get("material_access_rights") or []:
            lines.append(f"   access (record level): {m['value']} [from {m['source']}]")
        if it.get("holdings") is None and it.get("holdings_note"):
            lines.append(f"   holdings: {it['holdings_note']}")
        elif it.get("holdings") is not None:
            s = it.get("holdings_summary") or {}
            lines.append(f"   holdings: {s.get('entries')} entries, {s.get('distinct_libraries')} distinct libraries")
            for h in it["holdings"]:
                bits = [h.get("library") or "(no name)"]
                if h.get("library_code"):
                    bits.append(f"code {h['library_code']}")
                for c in h.get("call_numbers") or []:
                    bits.append(f"call no. {c}")
                for c in h.get("local_call_numbers") or []:
                    bits.append(f"local call no. {c}")
                if h.get("availability"):
                    bits.append(h["availability"])
                lines.append("    - " + " | ".join(bits))
                lines.extend(_cond_lines(h, "      "))
                for l in h.get("links", []):
                    lines.append(f"      {l['role']}: {l['url']}")
            if it.get("source_records"):
                lines.append(f"   other source records (not named holdings): {len(it['source_records'])}")
                for s in it["source_records"]:
                    nm = s.get("repository_name") or s.get("repository_no")
                    extra = " · ".join(f"{d['type']} {d['value']}" for d in s.get("identifiers", []))
                    lines.append(f"    - {nm}: {s.get('item_id')}" + (f" ({extra})" if extra else ""))
                    for c in s.get("call_numbers") or []:
                        lines.append(f"      call no. {c}")
                    lines.extend(_cond_lines(s, "      "))
                    for l in s.get("links", []):
                        lines.append(f"      {l['role']}: {l['url']}")
    for d in it.get("digital_copies") or []:
        extra = f" ({'; '.join(d['access_rights'])})" if d.get("access_rights") else ""
        if d.get("rights"):
            extra += f" [item rights: {d['rights'].get('label') or d['rights'].get('uri')}]"
        lines.append(f"   digital copy: PID {d['pid']}{extra} -> manifest {d['pid']} to check IIIF")
        if full:
            for m in d.get("material_access_rights") or []:
                lines.append(f"      access (record level): {m['value']} [from {m['source']}]")
            for c in d.get("call_numbers") or []:
                lines.append(f"      call no. {c}")
            lines.extend(_cond_lines(d, "      ", access=False))
    return "\n".join(lines)


def _print_env(env: dict, full: bool) -> None:
    st = env.get("status")
    if st not in ("ok", "zero"):
        print(f"[{st}] {env.get('error', '')}")
        if env.get("retry_at"):
            print(f"retry at: {env['retry_at']}")
        return
    if env.get("total") is not None:
        end = (env.get("start") or 1) + env.get("count", 0) - 1
        msg = f"{env['total']} found; showing {env.get('start')}-{end}" if env["count"] else f"{env['total']} found"
        if env.get("next_start"):
            msg += f"; next page starts at {env['next_start']}"
        print(msg)
    if env.get("note"):
        print("note: " + env["note"])
    for n, it in enumerate(env.get("items", []), (env.get("start") or 1)):
        print(_fmt_item(n, it, full))
    if full and env.get("facets"):
        print("facets (whole result set, not one copy):")
        for k, v in env["facets"].items():
            if v:
                print(f"   {k}: " + ", ".join(f"{a} {b}" for a, b in v.items()))


def _main(argv: Optional[list[str]] = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="print JSON")
    common.add_argument("--raw", action="store_true", help="include the original response text")
    ap = argparse.ArgumentParser(description="NDL Search (国立国会図書館サーチ) client")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("search", parents=[common], help="OpenSearch keyword/field search")
    s.add_argument("words", nargs="*", help="keywords (any field)")
    for f in ("title", "creator", "publisher", "isbn", "ndc", "until", "dpid", "mediatype"):
        s.add_argument(f"--{f}")
    s.add_argument("--from", dest="from_")
    s.add_argument("--cnt", type=int, default=10)
    s.add_argument("--idx", type=int, default=1)

    q = sub.add_parser("sru", parents=[common], help="SRU search with a CQL query (full records)")
    q.add_argument("query", help='CQL, e.g. title="儒学年表" AND from="1900"')
    q.add_argument("--start", type=int, default=1)
    q.add_argument("--max", type=int, default=5)
    q.add_argument("--schema", default="dcndl_v3", choices=list(SCHEMAS))
    q.add_argument("--only-bib", action="store_true", help="no holdings (onlyBib=true)")

    r = sub.add_parser("record", parents=[common], help="full record with holdings and digital copies")
    r.add_argument("item", nargs="?", help="item number R...-I... or NDL Search permalink")
    r.add_argument("--jpno")
    r.add_argument("--isbn")

    m = sub.add_parser("manifest", parents=[common], help="check the IIIF manifest of a Digital Collections PID")
    m.add_argument("pid")

    p = sub.add_parser("provider", parents=[common], help="look up a repository number or dpid (offline table)")
    p.add_argument("key")

    a = ap.parse_args(argv)
    api = NDLSearch()
    full = False
    try:
        if a.cmd == "search":
            env = api.search(any=" ".join(a.words) or None, title=a.title, creator=a.creator,
                             publisher=a.publisher, isbn=a.isbn, ndc=a.ndc, from_=a.from_, until=a.until,
                             dpid=a.dpid, mediatype=a.mediatype, cnt=a.cnt, idx=a.idx, raw=a.raw)
        elif a.cmd == "sru":
            env = api.sru(a.query, a.start, a.max, a.schema, a.only_bib, raw=a.raw)
            full = True
        elif a.cmd == "record":
            env = api.record(a.item, jpno=a.jpno, isbn=a.isbn, raw=a.raw)
            full = True
        elif a.cmd == "manifest":
            env = api.manifest(a.pid, raw=a.raw)
            if a.json:
                print(json.dumps(env, ensure_ascii=False, indent=1))
            else:
                if a.raw and env.get("raw") is not None:
                    print(env["raw"])
                if env["status"] == "ok":
                    print(f"{env.get('title')} — {env.get('canvas_count')} canvases (IIIF v{env.get('iiif_version')})")
                    if env.get("attribution"):
                        print(f"attribution: {env['attribution']}")
                    if env.get("license"):
                        print(f"license/terms page: {env['license']}")
                    print(f"manifest: {env['request_url']}")
                else:
                    print(f"[{env['status']}] {env.get('error')}")
                    if env.get("retry_at"):
                        print(f"retry at: {env['retry_at']}")
                print(f"viewer: {env['viewer']}")
            return 0 if env["status"] == "ok" else 1
        else:
            rows = api.find_provider(a.key.strip())
            res = {"status": "ok" if rows else "error", "key": a.key, "rows": rows,
                   "table": PROVIDER_TABLE_URL, "table_checked": api._table().get("checked")}
            if not rows:
                res["error"] = (f"{a.key!r} is not a repository number or dpid in the provider table "
                                f"snapshot ({res['table_checked']}); see {PROVIDER_TABLE_URL}")
            if a.json:
                print(json.dumps(res, ensure_ascii=False, indent=1))
            elif not rows:
                print(f"[error] {res['error']}")
            else:
                for row in rows:
                    print(f"{row['repository_no']} | {row['provider']} | {row['institution']} | dpid {row['dpid']}"
                          f" | metadata: {api.terms_text(row['metadata_terms'])}")
                    for n in row["note_texts"]:
                        print(f"   note ({n['note']}): {n['text']} <{n['url']}>")
            return 0 if rows else 1
    except ValueError as e:
        env = {"status": "error", "error": str(e), "total": None, "start": None, "count": 0, "items": []}
    if a.json:
        print(json.dumps(env, ensure_ascii=False, indent=1))
    else:
        if a.raw and env.get("raw") is not None:
            print(env["raw"])
        _print_env(env, full)
    return 0 if env.get("status") in ("ok", "zero") else 1


if __name__ == "__main__":
    sys.exit(_main())
