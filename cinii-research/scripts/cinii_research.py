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
import json
import os
import re
import sys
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
WAIT_BUDGET = 90.0                # total seconds we are willing to wait in one call

CHALLENGE_MSG = ("full record unavailable (CiNii's web firewall asked for a browser challenge: "
                 "HTTP 202, empty body, x-amzn-waf-action: challenge)")
EMPTY_MSG = "empty response, cause unknown"

# One note per process when no appid is set (see _appid_params).
_APPID_NOTE_SHOWN = False


# ── small helpers ───────────────────────────────────────────────

def parse_retry_after(value: Optional[str], now: Optional[datetime] = None) -> Optional[float]:
    """Seconds to wait from a Retry-After header (seconds or HTTP date). None if absent/invalid."""
    if value is None:
        return None
    v = str(value).strip()
    if not v:
        return None
    if v.isdigit():
        return float(int(v))
    try:
        when = email.utils.parsedate_to_datetime(v)
    except (TypeError, ValueError, IndexError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    return max(0.0, (when - now).total_seconds())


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
                if isinstance(v, dict) and v.get("@language") == lang and "@value" in v:
                    return str(v["@value"])
        for v in vals:
            t = _text(v)
            if t:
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
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _add_link(links: list, role: str, url: Optional[str]) -> None:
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


def follow_links(item: dict) -> list[dict]:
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
        self._last = None  # time of the last request

    # ── appid policy (owner decision C1: use if set, else warn once and go on) ──

    def _appid_params(self) -> dict:
        """The ONE place where the appid policy lives. Change it here only."""
        global _APPID_NOTE_SHOWN
        if self._appid:
            return {"appid": self._appid}
        if not _APPID_NOTE_SHOWN:
            print(APPID_NOTE, file=self._stderr or sys.stderr)
            _APPID_NOTE_SHOWN = True
        return {}

    def mask(self, text: Any) -> Any:
        """Hide the appid in any text we show (URLs, errors, raw bodies)."""
        if not isinstance(text, str):
            return text
        if self._appid:
            text = text.replace(self._appid, "***")
            text = text.replace(urllib.parse.quote(self._appid, safe=""), "***")
        return re.sub(r"(appid=)[^&\s\"'<>]+", r"\1***", text)

    # ── transport ──

    def _throttle(self) -> None:
        if self._last is not None:
            gap = self._clock() - self._last
            if gap < self._min_interval:
                self._sleep(self._min_interval - gap)
        self._last = self._clock()

    def _http_get(self, url: str, accept: str) -> tuple[int, dict, bytes]:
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
            except Exception:
                body = b""
            finally:
                e.close()
            return e.code, headers, body

    def _request(self, url: str, params: Optional[dict] = None, api: bool = True,
                 accept: str = "application/json") -> dict:
        """GET with throttle, appid policy and the 429/503 retry policy.

        Returns {http_status, headers, body, request_url (masked)} or, on failure,
        {status, error, request_url, retry_after?}.
        """
        clean = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
        if api:
            clean.update(self._appid_params())
        full = url + ("?" + urllib.parse.urlencode(clean) if clean else "")
        shown = self.mask(full)
        waited, retries = 0.0, 0
        while True:
            self._throttle()
            try:
                status, headers, body = self._http_get(full, accept)
            except (URLError, TimeoutError, OSError) as e:
                return {"status": "error", "error": self.mask(f"network error: {e}"), "request_url": shown}
            if status in (429, 503):
                ra = parse_retry_after(headers.get("retry-after"))
                wait = ra if ra is not None else RETRY_WAITS[min(retries, len(RETRY_WAITS) - 1)]
                if retries >= self._max_retries or waited + wait > self._wait_budget:
                    retry_at = (datetime.now(timezone.utc) + timedelta(seconds=wait)).isoformat(timespec="seconds")
                    if status == 429:
                        return {"status": "rate_limited", "http_status": 429, "request_url": shown,
                                "retry_after": wait, "retry_at": retry_at,
                                "error": f"CiNii answered 429 (too many requests). Wait about {int(wait)} s "
                                         f"(until {retry_at}) and try again."}
                    return {"status": "unavailable", "http_status": 503, "request_url": shown,
                            "retry_after": wait, "retry_at": retry_at,
                            "error": f"CiNii answered 503 (service unavailable). Try again after {retry_at}."}
                self._sleep(wait)
                waited += wait
                retries += 1
                continue
            return {"http_status": status, "headers": headers, "body": body, "request_url": shown}

    def _get_json(self, url: str, params: Optional[dict] = None, api: bool = True) -> tuple[Any, dict]:
        """(parsed JSON or None, info). info has status/error when parsing is impossible."""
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
            info.update(status="unavailable", error=CHALLENGE_MSG)
            return None, info
        if 200 <= st < 300 and not text.strip():
            info.update(status="unavailable", error=EMPTY_MSG + f" (HTTP {st})")
            return None, info
        if st == 403:
            hint = (" Check that CINII_APPID holds a valid registered appid." if self._appid
                    else " NII may be blocking this address or request.")
            info.update(status="error", error="CiNii refused the request (HTTP 403)." + hint)
            return None, info
        if st == 404:
            info.update(status="error", error="not found (HTTP 404). Check the ID or the search type "
                                              "(researchers needs /opensearch/v2/).")
            return None, info
        if not 200 <= st < 300:
            info.update(status="error", error=f"HTTP {st}")
            return None, info
        try:
            return json.loads(text), info
        except json.JSONDecodeError:
            info.update(status="error", error=self.mask(f"response is not JSON (HTTP {st}): {text[:150]!r}"))
            return None, info

    def _envelope(self, info: dict, source: str, raw: bool, items: Optional[list] = None,
                  total: Optional[int] = None, start: Optional[int] = None, **extra) -> dict:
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

    # ── CiNii Research: search ──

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
        start is 1-based (max 10000); count 1-200.
        """
        if type not in ALL_TYPES:
            raise ValueError(f"Unknown type {type!r}. Use one of: {', '.join(ALL_TYPES)}")
        if not 1 <= int(count) <= 200:
            raise ValueError("count must be 1-200 (CiNii Research limit)")
        if not 1 <= int(start) <= 10000:
            raise ValueError("start must be 1-10000 (CiNii Research limit)")
        if full_title and type != "books":
            raise ValueError("full_title (isFullTitle) works only with type='books' (NII documentation)")
        path = f"v2/{type}" if (v2 or type in V2_ONLY_TYPES) else type
        params = {"q": q, "title": title, "creator": creator, "name": name,
                  "from": year_from, "until": year_until, "languageType": language_type,
                  "lang": lang, "isFullTitle": "true" if full_title else None,
                  # Only 'true' filters; 'false' returns everything (checked 2026-11-20), so never send it.
                  "hasLinkToFullText": "true" if has_fulltext else None,
                  "dataSourceType": data_source, "doi": doi, "ncid": ncid, "fano": fano,
                  "projectId": project_id, "issn": issn, "isbn": isbn,
                  "sortorder": sortorder, "start": start, "count": count}
        params.update(extra or {})
        params["format"] = "json"
        data, info = self._get_json(f"{RESEARCH_BASE}/opensearch/{path}", params)
        if data is None:
            return self._envelope(info, "cinii_research_opensearch", raw)
        items = [self.normalise_research_hit(i) for i in _as_list(data.get("items"))]
        total = _to_int(data.get("opensearch:totalResults"))
        st = _to_int(data.get("opensearch:startIndex")) or int(start)
        return self._envelope(info, "cinii_research_opensearch", raw, items, total, st)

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
                "date": it.get("prism:publicationDate") or it.get("dc:date"),
                "type": it.get("dc:type"), "identifiers": ids, "links": links,
                "provider": "CiNii Research (NII)", "status": "ok"}
        if it.get("dc:publisher"):
            item["publisher"] = _text(it.get("dc:publisher"))
        if pub:
            item["publication"] = pub
        if it.get("description"):
            item["description"] = _text(it.get("description"))
        for k in ("ndl:degreeName", "ndl:dissertationNumber"):
            if it.get(k):
                item[k.split(":")[1]] = it[k]
        return item

    # ── CiNii Research: one full record ──

    def record(self, crid: str, summary: Optional[dict] = None, title: Optional[str] = None,
               doi: Optional[str] = None, fallback: bool = True, raw: bool = False) -> dict:
        """Full record /crid/<CRID>.json.

        In Nov 2026 this route answered HTTP 202 with an empty body and an AWS WAF
        challenge header for scripts. Then the result has status 'unavailable', keeps
        the CRID permalink, and keeps a summary only if its CRID is the same CRID:
        the `summary` you pass, or a doi=/title= search hit (one extra request).
        With fallback=True and a known NCID, it also fetches the CiNii Books record
        and labels it with its own source.
        """
        crid = crid_of(crid)
        permalink = f"{RESEARCH_BASE}/crid/{crid}"
        data, info = self._get_json(f"{RESEARCH_BASE}/crid/{crid}.json")
        if data is not None:
            item = self.parse_detail(data)
            out = {"status": "ok", "item": item, "source": "cinii_research_detail",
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
        item = None
        if summary and summary.get("source_id") == crid:
            item = dict(summary, summary_source="caller's search hit")
        elif summary:
            out["note"] = "the summary passed in has a different CRID; not used"
        if item is None and fallback and (doi or title) and out["status"] != "rate_limited":
            kind = "articles" if doi else "all"
            hit = self.search(type=kind, doi=doi, title=None if doi else title, count=20)
            match = [i for i in hit.get("items", []) if i.get("source_id") == crid]
            if match:
                item = dict(match[0], summary_source=f"cinii_research_opensearch ({'doi' if doi else 'title'} search)")
            else:
                out["note"] = (f"{'DOI' if doi else 'title'} search ({hit['status']}) found no hit with CRID {crid}; "
                               "nothing reused")
        if item is None:
            item = {"source_id": crid, "title": None, "creators": [], "date": None,
                    "identifiers": [{"type": "CRID", "value": crid}],
                    "links": [{"role": "permalink", "url": permalink}],
                    "provider": "CiNii Research (NII)"}
        item["status"] = out["status"]
        _add_link(item.setdefault("links", []), "permalink", permalink)
        out["item"] = item
        ncid = identifier(item, "NCID")
        if fallback and ncid and out["status"] != "rate_limited":
            fb = self.book(ncid)
            out["fallback"] = {"source": "cinii_books_ncid", "status": fb["status"],
                               "item": fb.get("item"), "error": fb.get("error")}
        return out

    @staticmethod
    def parse_detail(d: dict) -> dict:
        """CiNii Research JSON-LD detail (schema: support.nii.ac.jp/en/cir/r_json) → normalised dict."""
        url = d.get("@id", "")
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
            rids = []
            for p in _as_list(r.get("productIdentifier")):
                node = p.get("identifier", p) if isinstance(p, dict) else {}
                _add_id(rids, str(node.get("@type", "ID")), node.get("@value"))
            related.append({"source_id": _last_segment(r.get("@id")), "type": r.get("@type"),
                            "title": _text(r.get("dc:title")),
                            "relation": [str(x) for x in _as_list(r.get("relationType"))],
                            "identifiers": rids})
        item = {"source_id": crid, "title": _text(d.get("dc:title")), "creators": creators,
                "date": pub.get("prism:publicationDate") or d.get("dc:date"),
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

    def books_search(self, q: Optional[str] = None, *, title: Optional[str] = None,
                     author: Optional[str] = None, publisher: Optional[str] = None,
                     isbn: Optional[str] = None, issn: Optional[str] = None,
                     ncid: Optional[str] = None, year_from: Optional[str] = None,
                     year_to: Optional[str] = None, title_exact: bool = False,
                     material: Optional[int] = None, p: int = 1, count: int = 20,
                     raw: bool = False) -> dict:
        """CiNii Books OpenSearch. `p` is the 1-based page; the reply's startIndex is 0-based."""
        if int(p) < 1 or int(count) < 1:
            raise ValueError("p and count must be 1 or more")
        params = {"q": q, "title": title, "author": author, "publisher": publisher,
                  "isbn": isbn, "issn": issn, "ncid": ncid, "year_from": year_from,
                  "year_to": year_to, "title_exact": "true" if title_exact else None,
                  "type": material, "p": p, "count": count, "format": "json"}
        data, info = self._get_json(f"{BOOKS_BASE}/books/opensearch/search", params)
        if data is None:
            return self._envelope(info, "cinii_books_opensearch", raw)
        ch = (data.get("@graph") or [{}])[0]
        items = [self.normalise_books_hit(i) for i in _as_list(ch.get("items"))]
        total = _to_int(ch.get("opensearch:totalResults"))
        si = _to_int(ch.get("opensearch:startIndex"))
        st = si + 1 if si is not None else (int(p) - 1) * int(count) + 1
        return self._envelope(info, "cinii_books_opensearch", raw, items, total, st)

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
                "date": it.get("prism:publicationDate") or it.get("dc:date"),
                "owner_count": _to_int(it.get("cinii:ownerCount")),
                "identifiers": ids, "links": links, "provider": "CiNii Books (NII)", "status": "ok"}

    def book(self, ncid: str, raw: bool = False) -> dict:
        """CiNii Books record /ncid/<NCID>.json with the holding libraries (bibo:owner).

        One call; the owner list is not paged. Returns {status, item, holdings_summary, ...}.
        """
        ncid = (ncid or "").strip()
        if not re.fullmatch(r"[A-Z]{2}\d{7}[\dX]", ncid):
            raise ValueError(f"Not an NCID: {ncid!r} (looks like BN03966690)")
        data, info = self._get_json(f"{BOOKS_BASE}/ncid/{ncid}.json")
        out = {"status": info.get("status", "ok"), "request_url": info["request_url"],
               "source": "cinii_books_ncid"}
        for k in ("error", "retry_after", "retry_at", "http_status"):
            if k in info and data is None:
                out[k] = info[k]
        if raw:
            out["raw"] = self.mask(info.get("_text", ""))
        if data is None:
            return out
        node = (data.get("@graph") or [{}])[0]
        out["item"] = self.parse_books_record(node)
        out["holdings_summary"] = out["item"].pop("holdings_summary")
        return out

    @staticmethod
    def parse_books_record(b: dict) -> dict:
        titles = _as_list(b.get("dc:title"))
        title = next((_text(t) for t in titles if not (isinstance(t, dict) and t.get("@language"))), None)
        reading = next((_text(t) for t in titles if isinstance(t, dict) and t.get("@language") == "ja-hrkt"), None)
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
        holdings = [CiNiiClient._owner(o) for o in _as_list(b.get("bibo:owner"))]
        makers = []
        for m in _as_list(b.get("foaf:maker")):
            names = _as_list(m.get("foaf:name")) if isinstance(m, dict) else []
            n = next((_text(x) for x in names if not (isinstance(x, dict) and x.get("@language"))), None)
            if n:
                makers.append(n)
        links: list = []
        _add_link(links, "permalink", f"{BOOKS_BASE}/ncid/{ncid}")
        _add_link(links, "record_json", _id_of(b.get("foaf:isPrimaryTopicOf")))
        dates = _as_list(b.get("prism:publicationDate")) or _as_list(b.get("dc:date"))
        item = {"source_id": ncid, "title": title, "title_reading": reading,
                "alternative_titles": [str(_text(a)) for a in _as_list(b.get("dcterms:alternative"))],
                "creators": [str(_text(c)) for c in _as_list(b.get("dc:creator"))],
                "authors": makers,
                "publisher": ", ".join(str(_text(p)) for p in _as_list(b.get("dc:publisher"))) or None,
                "date": str(dates[0]) if dates else None, "type": b.get("@type"),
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
        return {"library_id": _last_segment(url), "name": _text(o.get("foaf:name")), "links": links}

    @staticmethod
    def _holdings_summary(provider_count: Optional[int], holdings: list) -> dict:
        ids = [h.get("library_id") for h in holdings]
        return {"provider_count": provider_count, "entries": len(holdings),
                "unique_libraries": len(set(ids)),
                "without_opac_link": sum(1 for h in holdings
                                         if not any(l["role"] == "opac" for l in h["links"]))}

    # ── CiNii Research: holdings and libraries ──

    def holders(self, ncid: str, *, year: Optional[str] = None, vol: Optional[str] = None,
                issue: Optional[str] = None, fano: Optional[str] = None, raw: bool = False) -> dict:
        """Libraries that hold an NCID: /opensearch/holder (one call, never paged).

        year/vol/issue apply to journals only. In our test (2026-11-20) `year` changed the
        answer but `issue` did not, so treat an issue filter as unproven.
        """
        ncid = (ncid or "").strip()
        params = {"ncid": ncid, "year": year, "vol": vol, "issue": issue, "fano": fano, "format": "json"}
        data, info = self._get_json(f"{RESEARCH_BASE}/opensearch/holder", params)
        if data is None:
            return self._envelope(info, "cinii_research_holder", raw, ncid=ncid)
        ch = (data.get("@graph") or [{}])[0]
        items = []
        for it in _as_list(ch.get("items")):
            url = it.get("@id") or _id_of(it.get("link"))
            links: list = []
            _add_link(links, "permalink", _id_of(it.get("link")) or url)
            _add_link(links, "library_json", _id_of(it.get("rdfs:seeAlso")))  # holder search: seeAlso = library JSON
            _add_link(links, "opac", _id_of(it.get("cir:catalogUrl")))
            items.append({"library_id": _last_segment(url), "name": _text(it.get("title")), "links": links})
        total = _to_int(ch.get("opensearch:totalResults"))
        filters = {k: v for k, v in (("year", year), ("vol", vol), ("issue", issue), ("fano", fano)) if v}
        return self._envelope(info, "cinii_research_holder", raw, items, total, 1 if items else None,
                              ncid=ncid, filters=filters,
                              holdings_summary=self._holdings_summary(total, items))

    def library(self, name: str, p: int = 1, count: int = 20, raw: bool = False) -> dict:
        """Find a library by FA-ID (exact) or by name (partial): /opensearch/library (paged by p)."""
        params = {"name": name, "p": p, "count": count, "format": "json"}
        data, info = self._get_json(f"{RESEARCH_BASE}/opensearch/library", params)
        if data is None:
            return self._envelope(info, "cinii_research_library", raw)
        ch = (data.get("@graph") or [{}])[0]
        items = []
        for it in _as_list(ch.get("items")):
            url = it.get("@id")
            links: list = []
            _add_link(links, "permalink", _id_of(it.get("link")) or url)
            _add_link(links, "library_json", _id_of(it.get("rdfs:seeAlso")))
            items.append({"library_id": _last_segment(url), "name": _text(it.get("title")), "links": links})
        total = _to_int(ch.get("opensearch:totalResults"))
        si = _to_int(ch.get("opensearch:startIndex"))
        st = si + 1 if si is not None else (int(p) - 1) * int(count) + 1
        return self._envelope(info, "cinii_research_library", raw, items, total, st)


# ── command line ────────────────────────────────────────────────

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
        lines.append(f"   held by {i['owner_count']} libraries (CiNii's count)")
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
            print(f"[{status}] total {res.get('total')} | showing {res.get('count')} from position {res.get('start')}")
        if cmd == "holders" and status in ("ok", "zero"):
            print(_fmt_holdings(res["items"], res.get("holdings_summary")))
            if res.get("filters", {}).get("issue") or res.get("filters", {}).get("vol"):
                print("Note: in our test (2026-11-20) the issue filter did not change the answer. "
                      "Read this as a title- or year-level holding, not proof of one issue.")
        elif cmd == "library":
            for n, x in enumerate(res.get("items", []), 1):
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
                print(f"   reading: {item['title_reading']}")
            print(_fmt_holdings(item.get("holdings", []), res.get("holdings_summary")))


def _main(argv: Optional[list] = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="print the normalised result as JSON")
    common.add_argument("--raw", action="store_true", help="include the original response text (appid masked)")
    ap = argparse.ArgumentParser(prog="cinii_research.py", description=__doc__.split("\n\n")[0])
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
    except ValueError as e:
        res = {"status": "error", "error": str(e)}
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
