#!/usr/bin/env python3
"""
NDL Search (国立国会図書館サーチ) client: OpenSearch, SRU and NDL Digital
Collections IIIF manifests.

Python 3 standard library only. Library and command line.

Run from the repository root:

    python3 ndl-search/scripts/ndl_search.py search 日本儒學年表
    python3 ndl-search/scripts/ndl_search.py search --title 儒学年表 --publisher 斯文会 --from 1922 --until 1922
    python3 ndl-search/scripts/ndl_search.py sru 'title="儒学年表" AND from="1900" AND until="1950"'
    python3 ndl-search/scripts/ndl_search.py record R100000002-I000000572864
    python3 ndl-search/scripts/ndl_search.py record --jpno 43025433
    python3 ndl-search/scripts/ndl_search.py manifest 969133
    python3 ndl-search/scripts/ndl_search.py provider R100000136

Add --json for machine output (the same structure as the library returns),
--raw to include the original response text.
"""

from __future__ import annotations

import argparse
import email.utils
import json
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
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

PROVIDER_TABLE_URL = "https://ndlsearch.ndl.go.jp/help/api/provider"
TOKEN_RE = re.compile(r"(R\d{9}-I[0-9A-Za-z]+)")
PID_RE = re.compile(r"(?:dl\.ndl\.go\.jp/(?:pid|info:ndljp/pid)/|info:ndljp/pid/|^)(\d{5,9})(?:$|[/?#])")


class _Failure(Exception):
    """A request that did not give a usable answer. `status` is an envelope status."""

    def __init__(self, status: str, message: str, http_status: Optional[int] = None,
                 retry_after: Optional[str] = None, body: Optional[str] = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.http_status = http_status
        self.retry_after = retry_after
        self.body = body


def _txt(el: Optional[ET.Element]) -> Optional[str]:
    if el is None or el.text is None:
        return None
    s = el.text.strip()
    return s or None


def _dedupe(seq: list) -> list:
    out = []
    for x in seq:
        if x not in out:
            out.append(x)
    return out


def _token(url_or_token: Optional[str]) -> Optional[str]:
    m = TOKEN_RE.search(url_or_token or "")
    return m.group(1) if m else None


def _pid(value: str) -> Optional[str]:
    m = PID_RE.search((value or "").strip())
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
    MAX_RETRIES = 3          # retries after the first request, on HTTP 429 / 503 only
    BACKOFF = (5.0, 15.0, 45.0)
    WAIT_BUDGET = 90.0       # total seconds we are willing to wait for retries

    def __init__(self, min_interval: float = 2.0, timeout: float = 30.0,
                 user_agent: str = USER_AGENT,
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.time):
        # 2 s between requests is OUR choice; NDL publishes no number (help §17-4).
        self.min_interval = min_interval
        self.timeout = timeout
        self.user_agent = user_agent
        self._sleep = sleep
        self._clock = clock
        self._last = 0.0
        self._providers: Optional[dict] = None

    # ── HTTP ────────────────────────────────────────────────────

    def _wait_turn(self) -> None:
        gap = self._clock() - self._last
        if self._last and gap < self.min_interval:
            self._sleep(self.min_interval - gap)
        self._last = self._clock()

    def _parse_retry_after(self, value: Optional[str]) -> Optional[float]:
        """Seconds to wait, from a Retry-After header (seconds or HTTP date). None if invalid."""
        if value is None:
            return None
        value = value.strip()
        if re.fullmatch(r"\d+(\.\d+)?", value):
            return float(value)
        try:
            when = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError):
            return None
        if when is None:
            return None
        return max(0.0, when.timestamp() - self._clock())

    def _send(self, url: str) -> tuple[int, dict, str]:
        """One HTTP GET. Returns (status, headers, body text). Never raises HTTPError."""
        self._wait_turn()
        req = urllib.request.Request(url, headers={"User-Agent": self.user_agent,
                                                   "Accept": "application/xml, application/json;q=0.9, */*;q=0.5"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                status = getattr(resp, "status", None) or resp.getcode() or 200
                headers = {k.lower(): v for k, v in (resp.headers.items() if resp.headers else [])}
                body = resp.read()
        except HTTPError as e:
            status = e.code
            headers = {k.lower(): v for k, v in (e.headers.items() if e.headers else [])}
            try:
                body = e.read() or b""
            except Exception:  # noqa: BLE001 - some HTTPError objects have no body
                body = b""
            finally:
                e.close()
        except (URLError, TimeoutError, OSError) as e:
            reason = getattr(e, "reason", e)
            raise _Failure("error", f"network error: {reason}") from e
        return status, headers, body.decode("utf-8", errors="replace")

    def _fetch(self, url: str) -> tuple[int, dict, str]:
        """GET with the retry policy. Returns a usable (status, headers, body) or raises _Failure."""
        waited = 0.0
        for attempt in range(self.MAX_RETRIES + 1):
            status, headers, body = self._send(url)
            if status not in (429, 503):
                break
            what = ("rate_limited", "NDL's concurrent-access limit (HTTP 429)") if status == 429 \
                else ("unavailable", "service unavailable (HTTP 503)")
            ra = self._parse_retry_after(headers.get("retry-after"))
            wait = ra if ra is not None else self.BACKOFF[min(attempt, len(self.BACKOFF) - 1)]
            if attempt == self.MAX_RETRIES or waited + wait > self.WAIT_BUDGET:
                when = None
                if ra is not None:
                    when = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(self._clock() + ra))
                msg = f"{what[1]}; gave up after {attempt + 1} request(s). Wait and try again"
                msg += f" after {when}." if when else " in a few minutes."
                raise _Failure(what[0], msg, http_status=status, retry_after=when, body=body)
            self._sleep(wait)
            waited += wait
        if status == 202 or headers.get("x-amzn-waf-action"):
            if headers.get("x-amzn-waf-action"):
                raise _Failure("unavailable", "the site's web firewall asked for a browser challenge "
                               f"(HTTP {status}, x-amzn-waf-action: {headers['x-amzn-waf-action']}); "
                               "no data was sent", http_status=status, body=body)
            if not body.strip():
                raise _Failure("unavailable", f"empty response (HTTP {status}); cause unknown",
                               http_status=status, body=body)
        if status >= 400:
            raise _Failure("error", f"HTTP {status}: {body.strip()[:200]}", http_status=status, body=body)
        if not body.strip():
            raise _Failure("unavailable", f"empty response (HTTP {status}, no body); cause unknown",
                           http_status=status, body=body)
        return status, headers, body

    @staticmethod
    def _url(base: str, params: dict) -> str:
        clean = {k: v for k, v in params.items() if v is not None and v != ""}
        # urlencode sends Chinese/Japanese text as UTF-8 percent-encoding.
        return base + "?" + urllib.parse.urlencode(clean)

    @staticmethod
    def _envelope(url: str, status: str = "ok") -> dict:
        return {"status": status, "total": None, "start": None, "count": 0, "items": [],
                "next_start": None, "request_url": url}

    def _fail(self, env: dict, f: _Failure, raw: bool) -> dict:
        env["status"] = f.status
        env["error"] = f.message
        if f.http_status is not None:
            env["http_status"] = f.http_status
        if f.retry_after:
            env["retry_after"] = f.retry_after
        if raw and f.body is not None:
            env["raw"] = f.body
        return env

    # ── Providers (offline table) ───────────────────────────────

    def provider(self, code: Optional[str], rights_uri: Optional[str] = None,
                 rights_label: Optional[str] = None, provenance: Optional[str] = None,
                 source: str = "") -> dict:
        """Who supplied a record, and the metadata terms, from its repository number.

        `code` is a repository number such as 'R100000002' (from dcndl:bibRecordCategory or
        the item number in the permalink). Uses the NDL provider table snapshot. Facets and
        dpid filters never decide the provider of one record."""
        if self._providers is None:
            self._providers = load_providers()
        rows = [r for r in self._providers["providers"] if code and r["repository_no"] == code]
        out: dict[str, Any] = {"repository_no": code, "from": source or None,
                               "name": provenance, "institution": None,
                               "ndl_made": None, "metadata_terms": None,
                               "record_rights": None, "candidates": rows,
                               "table": PROVIDER_TABLE_URL,
                               "table_checked": self._providers.get("checked")}
        if rights_uri:
            out["record_rights"] = {"uri": rights_uri, "label": rights_label}
        if not rows:
            out["metadata_terms"] = ("unknown: this repository number is not in NDL's API provider "
                                     f"table (snapshot {self._providers.get('checked')}); see the provider table")
            return out
        names = _dedupe([r["provider"] for r in rows])
        insts = _dedupe([r["institution"] for r in rows])
        terms = _dedupe([json.dumps(r["metadata_terms"], ensure_ascii=False, sort_keys=True) for r in rows])
        out["candidates"] = [{"provider": r["provider"], "dpid": r["dpid"],
                              "metadata_terms": self._terms_text(r["metadata_terms"])} for r in rows]
        # One repository number can cover several providers (R100000002 has five).
        out["name"] = provenance or (names[0] if len(names) == 1 else None)
        out["institution"] = insts[0] if len(insts) == 1 else " / ".join(insts)
        out["ndl_made"] = insts == ["国立国会図書館"]
        if len(terms) == 1:
            out["metadata_terms"] = self._terms_text(rows[0]["metadata_terms"])
        else:
            out["metadata_terms"] = ("depends on the data provider: this repository number has "
                                     f"{len(rows)} providers with different terms; see candidates")
        return out

    def _terms_text(self, t: dict) -> str:
        legend = (self._providers or {}).get("legend", {})
        if "license" in t:
            return f"{t['license']} ({t.get('license_url')})" if t.get("license_url") else t["license"]
        nc, c = t.get("noncommercial", "?"), t.get("commercial", "?")
        return (f"non-commercial: {nc} {legend.get(nc, '')}; commercial: {c} {legend.get(c, '')}").strip()

    def find_provider(self, key: str) -> list[dict]:
        """Rows of the provider table matching a repository number or a dpid."""
        if self._providers is None:
            self._providers = load_providers()
        return [r for r in self._providers["providers"] if key in (r["repository_no"], r["dpid"])]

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
        if not [v for v in (any, title, creator, publisher, isbn, ndc,
                            digitized_publisher, from_, until, mediatype) if v]:
            raise ValueError("Give at least one search field (any, title, creator, publisher, isbn, ndc, ...). "
                             "NDL does not allow a search by dpid alone.")
        idx, cnt, note = self._window(idx, cnt)
        params = {"any": any, "title": title, "creator": creator, "publisher": publisher,
                  "digitized_publisher": digitized_publisher, "isbn": isbn, "ndc": ndc,
                  "from": from_, "until": until, "dpid": dpid, "mediatype": mediatype,
                  "idx": idx, "cnt": cnt}
        url = self._url(self.OPENSEARCH_URL, params)
        env = self._envelope(url)
        if note:
            env["note"] = note
        try:
            _, _, body = self._fetch(url)
        except _Failure as f:
            return self._fail(env, f, raw)
        if raw:
            env["raw"] = body
        try:
            self._parse_opensearch(body, env)
        except (ET.ParseError, ValueError) as e:
            env.update(status="error", error=f"could not read NDL's answer as OpenSearch RSS: {e}")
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
            raise ValueError(f"NDL error {root.findtext('code')}: {root.findtext('message')}")
        channel = root.find("channel")
        if channel is None:
            raise ValueError("no <channel> in the answer")
        total = int(channel.findtext("openSearch:totalResults", default="0", namespaces=NS) or 0)
        start = int(channel.findtext("openSearch:startIndex", default="1", namespaces=NS) or 1)
        items = [self._os_item(it) for it in channel.findall("item")]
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
        token = _token(link)
        identifiers = []
        for el in it.findall("dc:identifier", NS):
            t = (el.get(XSI_TYPE) or "").split(":")[-1] or "identifier"
            if _txt(el):
                identifiers.append({"type": t, "value": _txt(el)})
        for el in it.findall("dc:subject", NS):
            t = (el.get(XSI_TYPE) or "").split(":")[-1]
            if t in ("NDC", "NDC9", "NDC10", "NDC8", "NDLC") and _txt(el):
                identifiers.append({"type": t, "value": _txt(el)})
        links = []
        if link:
            links.append({"role": "permalink", "url": link})
        digital = []
        for el in it.findall("rdfs:seeAlso", NS):
            url = el.get(RDF_RESOURCE)
            if not url or url == link:
                continue
            pid = _pid(url) if "dl.ndl.go.jp" in url else None
            if pid:
                links.append({"role": "viewer", "url": url})
                digital.append(self._digital(pid))
            elif "ndlsearch.ndl.go.jp/books/" in url:
                links.append({"role": "permalink", "url": url})
            else:
                # A record at a partner system or a library catalogue. OpenSearch does
                # not say which library a link belongs to; use `record` for that.
                links.append({"role": "source_record", "url": url})
        if token:
            identifiers.insert(0, {"type": "NDLSearchItemNo", "value": token})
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
            "identifiers": identifiers,
            "links": _dedupe(links),
            "digital_copies": digital,
            "provider": self.provider(code, source="item number in the permalink") if code else None,
            "holdings": None,   # not in OpenSearch; use record() / SRU
            "status": "ok",
        }

    def _digital(self, pid: str, **extra: Any) -> dict:
        d = {"pid": pid, "viewer": self.VIEWER.format(pid=pid),
             "manifest_to_try": self.MANIFEST.format(pid=pid)}
        d.update({k: v for k, v in extra.items() if v})
        return d

    # ── SRU ─────────────────────────────────────────────────────

    @staticmethod
    def cql(**fields: Any) -> str:
        """Build a CQL query: cql(title='儒学年表', from_='1900', until='1950').

        Every value is quoted; fields are joined with AND. Index names follow NDL:
        anywhere, title, creator, publisher, digitized_publisher, ndc, ndlc, description,
        subject, isbn, issn, jpno, from, until, itemno, dpid, mediatype."""
        parts = []
        for k, v in fields.items():
            if v is None or v == "":
                continue
            k = k.rstrip("_")
            v = str(v).replace("\\", "\\\\").replace('"', '\\"')
            parts.append(f'{k}="{v}"')
        if not parts:
            raise ValueError("Give at least one field")
        return " AND ".join(parts)

    def sru(self, query: str, start: int = 1, maximum: int = 10, schema: str = "dcndl_v3",
            only_bib: bool = False, raw: bool = False) -> dict:
        """SRU searchRetrieve with a CQL query. Full DC-NDL records with holdings and facets.

        schema: 'dcndl_v3' (default; adds the provider name and a rights URI), 'dcndl' or 'dc'.
        only_bib=True drops item (holding) data. start is 1-based; positions > 500 cannot be fetched."""
        if schema not in ("dcndl_v3", "dcndl", "dc"):
            raise ValueError("schema must be dcndl_v3, dcndl or dc")
        start, maximum, note = self._window(start, maximum)
        params = {"operation": "searchRetrieve", "version": "1.2", "query": query,
                  "startRecord": start, "maximumRecords": maximum,
                  "recordSchema": schema, "recordPacking": "xml",
                  "onlyBib": "true" if only_bib else None}
        url = self._url(self.SRU_URL, params)
        env = self._envelope(url)
        env["query"] = query
        if note:
            env["note"] = note
        try:
            _, _, body = self._fetch(url)
        except _Failure as f:
            return self._fail(env, f, raw)
        if raw:
            env["raw"] = body
        try:
            self._parse_sru(body, env, start)
        except (ET.ParseError, ValueError) as e:
            env.update(status="error", error=f"could not read NDL's SRU answer: {e}")
        return env

    def _parse_sru(self, body: str, env: dict, start: int) -> None:
        root = ET.fromstring(body)
        if root.tag == "error":
            raise ValueError(f"NDL error {root.findtext('code')}: {root.findtext('message')}")
        diags = [(_txt(d.find("diag:message", NS)) or _txt(d.find("diag:details", NS)) or "")
                 for d in root.iter("{%s}diagnostic" % NS["diag"])]
        total_txt = root.findtext("srw:numberOfRecords", namespaces=NS)
        total = int(total_txt) if total_txt and total_txt.strip().isdigit() else None
        if diags and not (total == 0 or any("does not exist" in d for d in diags)):
            env.update(status="error", error="SRU diagnostic: " + "; ".join(diags), total=total)
            return
        facets: dict[str, dict] = {}
        for lst in root.iter("{%s}lst" % NS["srw"]):
            vals = {i.get("name"): int(i.text) for i in lst.findall("srw:int", NS)
                    if i.text and i.text.strip().isdigit()}
            facets[lst.get("name")] = vals
        items = []
        for rec in root.findall("srw:records/srw:record", NS):
            data = rec.find("srw:recordData", NS)
            if data is None:
                continue
            rdf = data.find("rdf:RDF", NS)
            if rdf is None and data.text and data.text.strip().startswith("<"):
                rdf = ET.fromstring(data.text.strip())       # recordPacking=string
            if rdf is None:
                continue
            item = self._dcndl_item(rdf)
            pos = rec.findtext("srw:recordPosition", namespaces=NS)
            item["position"] = int(pos) if pos and pos.strip().isdigit() else None
            items.append(item)
        nxt_txt = root.findtext("srw:nextRecordPosition", namespaces=NS)
        nxt = int(nxt_txt) if nxt_txt and nxt_txt.strip().isdigit() else 0
        if total is None and diags:
            total = 0
        env.update(total=total, start=start, count=len(items), items=items, facets=facets)
        env["facets_note"] = "Facets count the whole result set; they do not say who holds one record."
        env["status"] = "zero" if total == 0 else "ok"
        env["next_start"] = nxt if 0 < nxt <= self.MAX_POSITION else None

    def _dcndl_item(self, rdf: ET.Element) -> dict:
        admin = rdf.find("dcndl:BibAdminResource", NS)
        bibs = rdf.findall("dcndl:BibResource", NS)     # dcndl (v2) splits it in two
        token = _token(admin.get(RDF_ABOUT) if admin is not None else (bibs[0].get(RDF_ABOUT) if bibs else ""))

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
        for el in all_("dcterms:identifier"):
            t = (el.get(RDF_DATATYPE) or "").rsplit("/", 1)[-1] or "identifier"
            if _txt(el):
                identifiers.append({"type": t, "value": _txt(el)})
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
        code, prov_name, rights_uri, rights_label = None, None, None, None
        if admin is not None:
            code = _txt(admin.find("dcndl:bibRecordCategory", NS))
            for p in admin.findall("dcterms:provenance/rdf:Description", NS):
                for n in p.findall("foaf:name", NS):
                    if _txt(n) and (n.get("{%s}lang" % NS["xml"]) in (None, "ja")):
                        prov_name = prov_name or _txt(n)
            r = admin.find("dcndl:rights", NS)
            if r is not None:
                rights_uri, rights_label = r.get(RDF_RESOURCE), r.get(RDFS_LABEL)
        if not code and token:
            code = token.split("-")[0]
        holdings, digital = [], []
        for it in rdf.findall("dcndl:Item", NS):
            self._item_entry(it, holdings, digital)
        for d in digital:
            links.append({"role": "viewer", "url": d["viewer"]})
        return {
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
            "provider": self.provider(code, rights_uri, rights_label, prov_name,
                                      source="dcndl:bibRecordCategory" if admin is not None else "item number"),
            "holdings": holdings,
            "digital_copies": digital,
            "status": "ok",
        }

    def _item_entry(self, it: ET.Element, holdings: list, digital: list) -> None:
        token = _token(it.get(RDF_ABOUT) or "")
        repo = token.split("-")[0] if token else None
        see = [s.get(RDF_RESOURCE) for s in it.findall("rdfs:seeAlso", NS) if s.get(RDF_RESOURCE)]
        pids = _dedupe([p for p in (_pid(u) for u in see if "dl.ndl.go.jp" in u) if p])
        if pids:
            doi = next((u.split("doi.org/", 1)[1] for u in see if "doi.org/" in u), None)
            coll = it.find("dcndl:collection/rdf:Description/rdf:value", NS)
            r = it.find("dcndl:rights", NS)
            rights = {"uri": r.get(RDF_RESOURCE), "label": r.get(RDFS_LABEL)} if r is not None else None
            for pid in pids:
                digital.append(self._digital(pid, item_id=token, doi=doi,
                                             access_rights=_txt(it.find("dcterms:accessRights", NS)),
                                             rights=rights, collection=_txt(coll)))
            return
        agent = it.find("dcndl:holdingAgent/foaf:Agent", NS)
        lib, code = None, None
        if agent is not None:
            lib = _txt(agent.find("foaf:name", NS))
            for idel in agent.findall("dcterms:identifier", NS):
                if (idel.get(RDF_DATATYPE) or "").endswith("NDLLibCode"):
                    code = _txt(idel)
        repo_name = None
        if repo:
            rows = self.find_provider(repo)
            repo_name = rows[0]["provider"] if rows else None
        links = []
        for u in see:
            if "id.ndl.go.jp/" in u or "ndlsearch.ndl.go.jp/books/" in u:
                continue
            links.append({"role": "opac" if agent is not None else "source_record", "url": u})
        holdings.append({
            "library": lib,
            "library_code": code,
            "call_number": _txt(it.find("dcndl:callNumber", NS)),
            "local_call_number": _txt(it.find("dcndl:localCallNumber", NS)),
            "availability": _txt(it.find("dcndl:availability", NS)),
            "notes": [t for t in (_txt(e) for e in it.findall("dcterms:description", NS)) if t],
            "item_id": token,
            "repository_no": repo,
            "repository_name": repo_name,
            "links": links,
        })

    def sru_all(self, query: str, page_size: int = 100, limit: int = 500, schema: str = "dcndl_v3",
                only_bib: bool = False) -> dict:
        """Follow nextRecordPosition page by page (serially) up to `limit` records (max 500)."""
        limit = min(limit, self.MAX_POSITION)
        env = self.sru(query, 1, min(page_size, limit), schema, only_bib)
        while env["status"] == "ok" and env.get("next_start") and len(env["items"]) < limit:
            page = self.sru(query, env["next_start"], min(page_size, limit - len(env["items"])), schema, only_bib)
            if page["status"] not in ("ok",) or not page["items"]:
                if page["status"] != "ok":
                    env["status"], env["error"] = page["status"], page.get("error")
                    if page.get("retry_after"):
                        env["retry_after"] = page["retry_after"]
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
            token = _token(item)
            if not token:
                raise ValueError("Give an NDL Search item number like R100000002-I000000572864 "
                                 "or a permalink https://ndlsearch.ndl.go.jp/books/R...-I...")
            query = self.cql(itemno=token)
        elif jpno:
            query = self.cql(jpno=str(jpno).strip())
        elif isbn:
            query = self.cql(isbn=re.sub(r"[\s-]", "", str(isbn)))
        else:
            raise ValueError("Give item, jpno or isbn")
        return self.sru(query, 1, 10, schema=schema, raw=raw)

    # ── NDL Digital Collections ─────────────────────────────────

    def manifest(self, pid: str, raw: bool = False) -> dict:
        """Fetch and check the IIIF manifest of an NDL Digital Collections PID.

        A PID does not promise a manifest, nor reuse rights for the images."""
        p = _pid(str(pid))
        if not p:
            raise ValueError("Give a PID like 969133 or https://dl.ndl.go.jp/pid/969133")
        url = self.MANIFEST.format(pid=p)
        env = {"status": "ok", "pid": p, "viewer": self.VIEWER.format(pid=p), "request_url": url,
               "links": [{"role": "viewer", "url": self.VIEWER.format(pid=p)}]}
        try:
            _, _, body = self._fetch(url)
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
            env.update(status="unavailable", error="the answer is JSON but not a IIIF manifest")
            return env
        env.update(info)
        env["links"].append({"role": "iiif_manifest", "url": url})
        return env

    @staticmethod
    def check_manifest(data: Any) -> Optional[dict]:
        """Title, canvas count, attribution if `data` is a IIIF Presentation 2 or 3 manifest."""
        if not isinstance(data, dict):
            return None
        kind = data.get("@type") or data.get("type")
        if kind not in ("sc:Manifest", "Manifest"):
            return None
        if kind == "sc:Manifest":
            seqs = data.get("sequences") or []
            canvases = (seqs[0].get("canvases") if seqs and isinstance(seqs[0], dict) else None)
        else:
            canvases = data.get("items")
        if not isinstance(canvases, list):
            return None

        def label(v: Any) -> Optional[str]:
            if isinstance(v, str):
                return v
            if isinstance(v, list) and v:
                return label(v[0])
            if isinstance(v, dict):
                if "@value" in v:
                    return v["@value"]
                for k in ("ja", "none", "en"):
                    if k in v:
                        return label(v[k])
                return label(next(iter(v.values()), None))
            return None

        out: dict[str, Any] = {"title": label(data.get("label")), "canvas_count": len(canvases),
                               "iiif_version": 2 if kind == "sc:Manifest" else 3}
        if data.get("attribution"):
            out["attribution"] = label(data["attribution"])
        if data.get("requiredStatement"):
            rs = data["requiredStatement"]
            out["attribution"] = f"{label(rs.get('label'))}: {label(rs.get('value'))}"
        if data.get("license") or data.get("rights"):
            out["license"] = data.get("license") or data.get("rights")
        meta = {label(m.get("label")): label(m.get("value")) for m in data.get("metadata") or [] if isinstance(m, dict)}
        if meta.get("Persistent ID"):
            out["persistent_id"] = meta["Persistent ID"]
        return out


# ── Command line ────────────────────────────────────────────────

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
                     + (f" ({pv['institution']})" if pv.get("institution") else ""))
        if full:
            lines.append(f"   metadata terms: {pv.get('metadata_terms')}")
            if pv.get("record_rights"):
                rr = pv["record_rights"]
                lines.append(f"   record rights: {rr.get('label') or ''} {rr.get('uri')}".rstrip())
    if full and it.get("holdings") is not None:
        named = sum(1 for h in it["holdings"] if h.get("library"))
        lines.append(f"   holdings in this record: {named} with a library name"
                     + (f", {len(it['holdings']) - named} other source record(s)" if len(it["holdings"]) > named else ""))
        for h in it["holdings"]:
            who = h.get("library") or (f"(no library name; source {h.get('repository_no')} "
                                       f"{h.get('repository_name') or ''})".replace(" )", ")"))
            bits = [who]
            if h.get("library_code"):
                bits.append(f"code {h['library_code']}")
            if h.get("call_number"):
                bits.append(f"call no. {h['call_number']}")
            if h.get("availability"):
                bits.append(h["availability"])
            lines.append("    - " + " | ".join(bits))
            for l in h.get("links", []):
                lines.append(f"      {l['role']}: {l['url']}")
    if it.get("digital_copies"):
        for d in it["digital_copies"]:
            extra = f" ({d['access_rights']})" if d.get("access_rights") else ""
            if d.get("rights"):
                extra += f" [item rights: {d['rights'].get('label') or d['rights'].get('uri')}]"
            lines.append(f"   digital copy: PID {d['pid']}{extra} -> manifest {d['pid']} to check IIIF")
    return "\n".join(lines)


def _print_env(env: dict, full: bool) -> None:
    st = env.get("status")
    if st not in ("ok", "zero"):
        print(f"[{st}] {env.get('error', '')}")
        if env.get("retry_after"):
            print(f"retry after: {env['retry_after']}")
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
    q.add_argument("--schema", default="dcndl_v3", choices=["dcndl_v3", "dcndl", "dc"])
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
    try:
        if a.cmd == "search":
            env = api.search(any=" ".join(a.words) or None, title=a.title, creator=a.creator,
                             publisher=a.publisher, isbn=a.isbn, ndc=a.ndc, from_=a.from_, until=a.until,
                             dpid=a.dpid, mediatype=a.mediatype, cnt=a.cnt, idx=a.idx, raw=a.raw)
            full = False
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
                if env["status"] == "ok":
                    print(f"{env.get('title')} — {env.get('canvas_count')} canvases (IIIF v{env.get('iiif_version')})")
                    if env.get("attribution"):
                        print(f"attribution: {env['attribution']}")
                    if env.get("license"):
                        print(f"license/terms page: {env['license']}")
                    print(f"manifest: {env['request_url']}")
                else:
                    print(f"[{env['status']}] {env.get('error')}")
                print(f"viewer: {env['viewer']}")
            return 0 if env["status"] == "ok" else 1
        else:
            rows = api.find_provider(a.key)
            if a.json:
                print(json.dumps(rows, ensure_ascii=False, indent=1))
            elif not rows:
                print(f"{a.key}: not in the provider table snapshot; see {PROVIDER_TABLE_URL}")
            else:
                for row in rows:
                    print(f"{row['repository_no']} | {row['provider']} | {row['institution']} | dpid {row['dpid']}"
                          f" | metadata: {api._terms_text(row['metadata_terms'])}")
            return 0 if rows else 1
    except ValueError as e:
        env = {"status": "error", "error": str(e), "total": None, "start": None, "count": 0, "items": []}
        full = False
    if a.json:
        print(json.dumps(env, ensure_ascii=False, indent=1))
    else:
        if a.raw and env.get("raw"):
            print(env["raw"])
        _print_env(env, full)
    return 0 if env.get("status") in ("ok", "zero") else 1


if __name__ == "__main__":
    sys.exit(_main())
