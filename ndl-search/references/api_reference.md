# NDL Search API: reference

NDL Search (国立国会図書館サーチ) is run by the National Diet Library, Japan (NDL). It merges the NDL's own catalogue with records from partner databases: public libraries, university repositories, CiNii, digital archives and others. NDL's API provider table had 118 rows on 2026-11-20 (some rows are NDL's own sub-collections, and several rows can share one repository number).

**How to read the evidence marks**

- **[live 2026-11-20 JST]** — we sent the request and saw this answer on that day (no key, User-Agent `humanities-skills/ndl-search/1.0.0 (+https://github.com/kltng/humanities-skills)`, requests at least 2 s apart). For a filter, "live" means we also saw a **control**: the same request with only that parameter changed gave a different result.
- **[live, no control]** — the request worked, but we did not isolate this one parameter.
- **[failed live 2026-11-20 JST]** — we tried and it did not work, or it worked only some of the time.
- **[docs only]** — the provider documents it; we did not test it.

Counts (for example "15 hits") are what we saw on that day. They change.

Official sources:
- API help (Japanese): https://ndlsearch.ndl.go.jp/help/api — English: https://ndlsearch.ndl.go.jp/en/help/api/
- Interface specification, version 1.5, 2026-09-25 (PDF, Japanese): https://ndlsearch.ndl.go.jp/file/help/api/specifications/ndlsearch_api_20260925.pdf
- Data provider table (repository numbers, dpids, terms): https://ndlsearch.ndl.go.jp/help/api/provider
- NDL Digital Collections IIIF: https://dl.ndl.go.jp/ja/help_iiif

## 1. Common rules

| Rule | Evidence |
|---|---|
| No API key. All requests are plain HTTPS GET. Text is UTF-8; send Japanese/Chinese as UTF-8 percent-encoding (`%E5%84%92…`). | [live 2026-11-20 JST] |
| NDL limits **concurrent** requests and does not publish a number. English help §17-4: "We restrict the number of concurrent accesses to prevent server overload. When we receive a large amounts of requests from a particular IP address on a continuous basis, we might block access to the website." The Japanese help asks users to avoid overlapping requests ("多重アクセスが生じないようご対応をお願いいたします"). | [docs only] |
| A request over the limit gets **HTTP 429** with an XML body `<error><code>429</code><message>Too Many Requests/同時アクセス数の上限に達したため、リクエストの制限を行っています。</message></error>` and **no `Retry-After` header**. | [live 2026-11-20 JST]: about 11 of about 60 requests got 429, on SRU and on OpenSearch, even with ≥2.5 s between our requests. Sometimes waiting 15 s was enough; twice the limit lasted more than 65 s. Three times (in our build runs) a request timed out after 30 s instead. The scope of the limit (one address, or all users) is not published. |
| Our client waits **2 s** between requests. This is our choice; NDL gives no number. | — |
| A partner database's metadata may need an application for commercial use (see §6). NDL asks continuous users to tell them about their use through the API application form (help §17-2/17-3). | [docs only] |

How to tell what happened, for a client that can see status and body:

| What you see | Meaning |
|---|---|
| HTTP 200, XML with `totalResults` / `numberOfRecords` > 0 | results |
| HTTP 200, OpenSearch `<openSearch:totalResults>0</openSearch:totalResults>` | zero results |
| HTTP 200, SRU `<diagnostics>` with `<message>Record does not exist</message>` and no `numberOfRecords` | zero results (SRU says it this way) [live 2026-11-20 JST] |
| HTTP 200, SRU `<diagnostics>` with another message (e.g. `illegal query syntax`), even with `numberOfRecords` 0 | an error, not zero results [docs only; table 3-5] |
| HTTP 200 with HTML or another XML shape | not an API answer; the client reports `error` |
| HTTP 429, XML `<error><code>429</code>…同時アクセス数の上限…` | rate-limited. If there is a `Retry-After` header, wait at least that long; if none (what we saw), wait about a minute, then send one request. Many users on one network: see SKILL.md "Using this in a workshop". |
| HTTP 200 with an empty body | empty response, cause unknown (an earlier session saw this once; not seen on 2026-11-20) |
| HTTP 202 with header `x-amzn-waf-action` | a web-firewall challenge; no data. Not seen at NDL; seen at CiNii. The client reports it as unavailable and does not retry. |
| HTTP 404 from the IIIF manifest URL, body `{"itemId":"info:ndljp/pid/…","checkResult":"NG"}` | no manifest for that PID [live 2026-11-20 JST] |

## 2. OpenSearch (quick search, RSS)

`GET https://ndlsearch.ndl.go.jp/api/opensearch?<params>` → RSS 2.0 (XML). [live 2026-11-20 JST]

| Parameter | Meaning | Match | Evidence |
|---|---|---|---|
| `any` | all fields (like the simple search box) | partial | [live] `any=日本儒學年表` → 6 hits (also 日本漢学年表) |
| `title` | title (also matches the kana reading) | partial | [live] `title=儒学年表` → 15; `title=ジュガク ネンピョウ` → 17 |
| `creator` | author / creator | partial | [live] `title=儒学年表&creator=今関` → 3; control `creator=ZZQXW` → 0 [live 2026-11-20] |
| `publisher` | publisher | partial | [live] `title=儒学年表&publisher=斯文会&from=1922&until=1922` → 2; control `publisher=ZZQXW社` → 0 |
| `digitized_publisher` | who made the digital copy | partial | [docs only] |
| `ndc` | NDC / NDLC class | prefix | [live] `title=儒学年表&ndc=125` → 1 (宋元明清儒学年表); control `ndc=9` → 0 |
| `isbn` | ISBN. 10 or 13 digits: both forms are tried, exact match. Other lengths: **prefix** match (spec table 4-1). SRU `isbn` is always exact. | exact / prefix | [live, no control] `isbn=9784844702368` → 2; prefix rule [docs only] |
| `from`, `until` | publication date `YYYY`, `YYYY-MM` or `YYYY-MM-DD`; both in the same form | exact | `until`: [live] `title=儒学年表&until=1920` → 3 (all 1919) vs 15 without it. `from`: [live, no control] — the one-parameter check `from=1923` got HTTP 429 twice (2026-11-20) |
| `dpid` | data provider ID (e.g. `iss-ndl-opac`, `ndl-dl`), data group or access-rights code; several = OR; **not allowed alone** | exact | [live 2026-11-20 JST, spec reviewer's run; not repeated by us] `dpid=ndl-dl&title=儒学年表` → 3 |
| `mediatype` | material type code (appendix 2 of the spec) | exact | [docs only] |
| `cnt` | records per call, default 200, **max 500** | — | [docs only for the max] |
| `idx` | start position, **1-based**, default 1 | — | [live] |
| `title` (as a control) | | | [live] `title=儒学年表ZZQXW` → 0 |

- Several words in one field (space-separated) are ANDed (dpid and mediatype: ORed). Fields are always ANDed. [docs only]
- A wrong parameter gives zero results, not an error. [docs only]
- **Only positions 1–500 can be fetched.** `any=日本&idx=501&cnt=1` → `totalResults` 0 and no items [live 2026-11-20 JST], even though 日本 has far more hits. Narrow the search instead of paging further.

Response, per `<item>` (all fields optional and some repeat):

| Field | Use |
|---|---|
| `link`, `guid` | permalink `https://ndlsearch.ndl.go.jp/books/R100000002-I000000572864`. The last part is the **item number**: repository number `R100000002` + `-I` + item ID. The item ID can contain `_` (e.g. `R100000092-I2324_418254`, `R100000146-I106433_BB00083761`): keep it whole. The English record page `https://ndlsearch.ndl.go.jp/en/books/<item number>` is the same record (the client accepts both) |
| `dc:title`, `dcndl:titleTranscription` | title and its reading (katakana) |
| `dc:creator`, `dcndl:creatorTranscription` | creators and readings |
| `dc:publisher`, `dcndl:publicationPlace` | publisher, country code |
| `dc:date` (W3CDTF), `dcterms:issued` | date; `issued` may be an era date (大正8) or `[製作年不明]` |
| `dc:extent`, `dc:description`, `category` | size, notes, material type (図書, 紙…) |
| `dc:identifier xsi:type="dcndl:NDLBibID"` | NDL bibliographic ID, e.g. `000000572864` (keep as text: leading zeros) |
| `dc:identifier xsi:type="dcndl:JPNO"` | JP number (全国書誌番号), e.g. `43025433` |
| `dc:identifier xsi:type="dcndl:ISBN"` / `ISBN13`, `NIIBibID` (= CiNii NCID, e.g. `BA76667123`) | other identifiers |
| `dc:subject xsi:type="dcndl:NDC"` (also `NDC9`, `NDC8`, `NDLC`) | classification |
| `rdfs:seeAlso rdf:resource` | links: `https://dl.ndl.go.jp/pid/<PID>` = **digitised copy** in NDL Digital Collections; `https://cir.nii.ac.jp/crid/…` = CiNii record; other URLs = records in library catalogues or partner sites. OpenSearch does **not** say which library a link belongs to — use SRU for that. |

Header: `openSearch:totalResults`, `openSearch:startIndex` (1-based), `openSearch:itemsPerPage`.

## 3. SRU (full records, holdings, facets)

`GET https://ndlsearch.ndl.go.jp/api/sru?operation=searchRetrieve&query=<CQL>&recordSchema=dcndl_v3&recordPacking=xml&startRecord=1&maximumRecords=10` [live 2026-11-20 JST]

| Parameter | Meaning |
|---|---|
| `operation` | always `searchRetrieve` (no explain, no scan) |
| `version` | `1.2` (default) or `1.1` |
| `query` | CQL, see below |
| `startRecord` | 1-based start, default 1 |
| `maximumRecords` | default 200, max 500 [docs only for the max] |
| `recordSchema` | `dc` (NDL's default), `dcndl` (DC-NDL v2) or `dcndl_v3`. **Use `dcndl_v3`**: it adds the provider name (`dcterms:provenance`) and a rights URI (`dcndl:rights`) [live 2026-11-20 JST]. The client offers `dcndl_v3` (default) and `dcndl`; it does not read `dc`. Lead decision (spec amendment, 2026-11-20): v3 is the default because the provider rule (B6) uses its provenance and rights. |
| `recordPacking` | `string` (default: the record **and the facets** come as escaped text) or **`xml`** (real elements; use this) [live]. The client reads both. |
| `onlyBib` | `true` = bibliographic part only, no holdings. Leave it off when you want holdings. [live] |
| `inprocess` | `true` = only new records still being made [docs only] |

CQL indexes (table 3-2/3-3 of the spec): `anywhere`, `title`, `creator`, `publisher`, `digitized_publisher`, `description`, `subject` (partial match); `ndc`, `ndlc` (prefix); `isbn`, `issn`, `jpno`, `from`, `until`, `itemno`, `dpid`, `mediatype` (exact). Join with `AND` / `OR`. Put values in double quotes: `title="儒学年表" AND from="1900" AND until="1950"`. The spec says a keyword containing the letters "and"/"or" (e.g. `andy`, `organic`) makes a search error, and that it works when `%20` (a space) is put before and after `%3d` (`=`); its example is `title%20%3d%20%22andy%22`, i.e. `title = "andy"` [docs only; live check in §8]. The client's `cql()` builder always writes `index = "value"` and accepts only the indexes listed here. `sortBy` (title, creator, issued_date, created_date, modified_date; version 1.2) [docs only].

Checked indexes [live 2026-11-20 JST]: `title`, `from`, `until`, `itemno` (`itemno="R100000002-I000000572864"` → 1 record; also a partner record `R100000136-I1970023484892095916` → 1), `jpno` (`jpno="43036177"` → 1), `isbn` (`isbn="9784844702368"` → 2), `dpid` (spec reviewer's live run 2026-11-20: `dpid="iss-ndl-opac" AND title="儒学年表" …` → 3). Not checked: `subject`, `description`, `ndlc`, `issn`, `digitized_publisher`, `mediatype`, `sortBy`.

**Paging:** `numberOfRecords` = total. `nextRecordPosition` = next start; on the last page it is **absent** [live: `startRecord=3&maximumRecords=1` of 3 → no element] or `0` [docs]. Positions after 500 cannot be fetched [docs only for SRU; live for OpenSearch].

**Zero results:** no `numberOfRecords`; a `<diagnostics>` block with `Record does not exist` [live]. Any other diagnostic is an error. A record that is not `rdf:RDF` with a `dcndl:BibResource` is reported as an error ("unrecognised record shape"), never as zero.

### DC-NDL record (inside `recordData/rdf:RDF`), what to read

Parse by namespace (`dcndl` = `http://ndl.go.jp/dcndl/terms/`). The envelope says `info:srw/schema/1/dc-v1.1` even for `dcndl_v3` — ignore that label.

| Path | Meaning |
|---|---|
| `dcndl:BibAdminResource/@rdf:about` | permalink of the record (item number at the end) |
| `dcndl:BibAdminResource/dcndl:bibRecordCategory` | **repository number of this record**, e.g. `R100000002` → look it up in the provider table (§6) |
| `…/dcterms:provenance/rdf:Description/foaf:name` (v3) | provider name, e.g. 国立国会図書館蔵書, CiNii Research, 公共図書館蔵書 |
| `…/dcndl:rights/@rdf:resource` and `@rdfs:label` (v3) | rights of this metadata, e.g. `https://creativecommons.org/licenses/by/4.0/` "CC BY（表示）". Partner records may have none. |
| `dcndl:BibResource/dcterms:identifier` with `rdf:datatype` `…/JPNO`, `…/NDLBibID`, `…/ISBN`, `…/NIIBibID` | identifiers |
| `dcndl:BibResource/dcterms:title`, `dc:title/rdf:Description/rdf:value` + `dcndl:transcription` | title + reading |
| `dcterms:creator/foaf:Agent/foaf:name` + `dcndl:transcription`; authority link in `@rdf:about` (v2) or `rdfs:seeAlso` (v3), e.g. `http://id.ndl.go.jp/auth/entity/00100859` | creator, reading, NDL authority |
| `dcterms:issued` (W3CDTF) and `dcterms:date` (as printed, 大正8) | date |
| `dc:subject rdf:datatype=…/NDC` | class |
| In `dcndl` (v2) the BibResource comes in **two blocks** with the same `rdf:about`; read both | — |
| **`dcndl:Item`** (one per copy) → `dcndl:holdingAgent/foaf:Agent/foaf:name` | **holding library** (e.g. 岩手県立図書館) |
| `…/foaf:Agent/dcterms:identifier rdf:datatype=…/NDLLibCode` | library code (e.g. `0311`; NDL = `0000`) |
| `dcndl:Item/dcndl:callNumber`, `dcndl:localCallNumber` (both can repeat: NDL `0000` gave `R121.3-Sh21ウ` plus local `510-19イ` and `YD5-H-R121.3-Sh21ウ`), `dcndl:availability` (**optional**; only some libraries send it), `dcterms:description` | call numbers (client: lists `call_numbers`, `local_call_numbers`), availability (帯出禁止, 館内利用…), location notes |
| `dcndl:Item/rdfs:seeAlso` | that library's catalogue (OPAC) link — may be a generic search page |
| `dcndl:Item` with `rdfs:seeAlso https://dl.ndl.go.jp/pid/<PID>` | **digitised copy**: `dcterms:accessRights` (インターネット公開 = open on the internet), `dcndl:rights` (item rights, e.g. PDM [live for PID 969133]), `https://doi.org/10.11501/<PID>` DOI, `dcndl:collection` |
| `dcndl:Item/dcterms:accessRights` (can repeat: PID 13145345 had `国立国会図書館内限定公開` and `図書館・個人送信対象外`) and `dcterms:rights` (can repeat: text in Japanese and English, guidance URLs, or `pdm`) | conditions for **this copy or the material**, not for the metadata. The client keeps all of them on the entry: `access_rights`, `rights_statements`; for digital copies also `call_numbers` |
| `dcndl:BibResource/dcterms:accessRights` (record level, e.g. `インターネット公開` on `R100000039-I1000732` with `rdfs:seeAlso https://dl.ndl.go.jp/pid/1000732`) [spec reviewer's live capture 2026-11-20] | access condition of the material. The client keeps it as `material_access_rights` (with its source) and copies it onto the digital copy with the same PID |
| `dcndl:Item` without `holdingAgent` (e.g. `R100000147-I900040335`, or a CiNii Research CRID link) | a record in a partner catalogue; **not** a named holding. It can carry identifiers (e.g. `NIIBibID` BN03966690). The source name is only in the provider table. The client puts these in `source_records`, not in `holdings` |
| An `Item` can hold both a `holdingAgent` and a PID link | the client records both a holding and a digital copy |

Examples [live 2026-11-20 JST]:
- `itemno="R100000002-I000000572864"` (宋元明清儒学年表, 1919): 5 named holdings (岩手 0311 `１２５／イ２／１` 帯出禁止; 群馬 1011; 京都 2611; 長崎 4211; NDL 0000 `370-107`), 1 source record without a name (大倉精神文化研究所, `R100000147`), and 1 digitised copy PID 957484 (インターネット公開, no item rights element).
- `itemno="R100000002-I000000583552"` (日本儒学年表, 1922; saved in `samples/`): 5 named holdings, 2 source records (CiNii Research, ディープライブラリー, both NIIBibID BN03966690), and PID 969133 (インターネット公開, item rights PDM).
- With `onlyBib=true` there are no `Item`s at all: holdings are "not requested", not zero.

### Facets (`extraResponseData/facets`)

`<lst name="REPOSITORY_NO">`, `NDC` (first digit), `ISSUED_DATE`, `LIBRARY` with `<int name="…">count</int>`. [live] With `recordPacking=string` the facets are escaped text inside `extraResponseData` (no namespace); the client decodes them. **Facets count the whole result set.** They do not tell you who supplied or who holds one particular record. Empty facet lists happen.

## 4. NDL Digital Collections (IIIF)

| URL | Answer |
|---|---|
| `https://dl.ndl.go.jp/pid/<PID>` (also `/pid/<PID>/<bundle>/<page>`, e.g. `/pid/969133/1/15`) | viewer page (HTML). The client takes the PID from either form [live 2026-11-20 JST, spec reviewer's run: 957484 → 200] |
| `https://dl.ndl.go.jp/api/iiif/<PID>/manifest.json` | IIIF Presentation 2 manifest when one exists: `@type` `sc:Manifest`, `label`, `attribution` "国立国会図書館 National Diet Library, JAPAN", `license` (link to NDL's IIIF help), `metadata` (Persistent ID `info:ndljp/pid/<PID>`), `sequences[0].canvases` [live: 969133 → 232 canvases] |
| same, no manifest | HTTP 404 `{"itemId":"info:ndljp/pid/957484","checkResult":"NG"}` [live: 957484] |

The client accepts a manifest only if it is IIIF v2 (`sc:Manifest` with `sequences[0].canvases`, each `sc:Canvas`) or v3 (`Manifest` with `items`, each `Canvas`), with at least one canvas. Anything else is `unavailable`, and no `iiif_manifest` link is given.

A PID does not promise a manifest, and a manifest does not by itself give reuse rights for the images. Keep the PID (and the canvas number when you cite one page). The spec's sample URL uses `www.dl.ndl.go.jp`; `dl.ndl.go.jp` works the same [live 2026-11-20 JST, spec reviewer's run; not repeated by us].

## 5. Other routes (not used by the client)

- OpenURL `https://ndlsearch.ndl.go.jp/api/openurl?…` returns an HTML page for browsers [docs only].
- OAI-PMH `https://ndlsearch.ndl.go.jp/api/oaipmh?verb=GetRecord&metadataPrefix=dcndl&identifier=oai:ndlsearch.ndl.go.jp:R100000002-I000000572864` returns the provider's record **before** merging, so its holdings differ from SRU [live 2026-11-20 JST, spec reviewer's run; not repeated by us].
- Internal JSON `https://ndlsearch.ndl.go.jp/api/bib/external/search?cs=bib&f-token=R100000039-I1000732` [docs; one live 200 and one 429 in the spec reviewer's run 2026-11-20]. Not a stable API; not used.

## 6. Providers and terms

Every record belongs to one repository number (`R…`). The number is in the record's `bibRecordCategory` and also in its item number (the provider table says: "各メタデータに付与されるアイテム番号にも含まれています"). Look it up in the provider table: https://ndlsearch.ndl.go.jp/help/api/provider . The client ships a copy as `scripts/ndl_providers.json` (118 rows **and the 7 footnotes**, copied 2026-11-20 JST; the live page wins).

**Footnotes change the terms** (quoted from the table, 2026-11-20):
- (1) NDL-made bibliographic data: "クリエイティブ・コモンズ 表示 4.0 国際 パブリックライセンス（CC BY）と互換性がある".
- (2) J-STAGE (shown ○/○): abstracts (`dcterms:abstract`) "については一律で利用不可" — may not be reused; see JaLC's terms.
- (4) ADEAC: a recommended credit sentence is given.
- (5) University of Tokyo archives portal: "個々のメタデータに利用条件が明示されている場合、明示された利用条件が優先される" — a record's own terms come first.
- (7) Kobe University rare collections (shown CC BY): "メタデータごとに異なっており、CC BYもしくはCC0" — varies by record.
- (3) some providers are "更新作業中のため現在NDLサーチでは検索不能"; (6) explains the JPRO sub-sets.

**How the client decides `effective_terms`** (lead ruling, 2026-11-20): the record's own rights URI (`dcndl:rights`, v3) > the provider-table row with its notes (when every row for that number agrees) > "candidates, see provider table" (rows disagree) > unknown (number not in the table). It returns `record_rights`, `table_terms`, `candidates` and `evidence` (where the repository number came from) separately.

- One number can cover several providers: `R100000002` = 5 NDL providers (all CC BY); `R100000039` = 4 NDL Digital Collections providers with **different** terms (CC BY, or ○/△). Then the record's own `dcndl:rights` (v3) decides; if there is none, say "see provider table".
- Some numbers are missing from the table, e.g. `R100000001` (v3 provenance: 公共図書館蔵書, public library holdings). Terms: unknown → see the table / ask NDL.
- Table symbols: ○ = no application needed (利用申請は不要), △ = application needed (利用申請が必要), × = not offered. A licence (CC BY, CC0…) means no application; follow the licence. These are terms **for metadata**, not for images or full text.
- Examples: `R100000136` CiNii Research (国立情報学研究所, dpid `ciniir`): non-commercial ○, commercial △. `R100000147` 大倉精神文化研究所: CC BY.
- **NDL's own records**: institution 国立国会図書館 and, in v3, rights `https://creativecommons.org/licenses/by/4.0/`. The table notes that NDL-made bibliographic data is "クリエイティブ・コモンズ 表示 4.0 国際 パブリックライセンス（CC BY）と互換性がある".
- `dpid` filters and `REPOSITORY_NO` facets never decide the provider of a single record.

## 7. What is not available

- No full text search inside books through these APIs (OpenSearch/SRU search metadata only).
- No positions after 500 in one result.
- OpenSearch has no holdings per library; no CQL in OpenSearch.
- No `explain`/`scan` in SRU.
- No numeric rate limit is published.
- Coverage: only data providers listed in the provider table are searchable by API.

## 8. Saved answers and later live checks

**Saved answers** (`references/samples/`, real responses recorded 2026-11-20 JST; `.headers.txt` files hold the HTTP headers):

| File | Request |
|---|---|
| `2026-11-20_opensearch_title-jugaku-nenpyo_publisher-shibunkai.xml` | OpenSearch `title=儒学年表&publisher=斯文会&cnt=2` (Quick Start step 1) |
| `2026-11-20_sru_itemno-R100000002-I000000583552_dcndl_v3.xml` | SRU `itemno="R100000002-I000000583552"`, v3, xml (step 2) |
| `2026-11-20_iiif_manifest_969133.json` | IIIF manifest, PID 969133 (step 3) |
| `2026-11-20_opensearch_zero-results.xml` | OpenSearch `title=儒学年表ZZQXW&cnt=1` |
| `2026-11-20_sru_zero-results.xml` | SRU `title="儒学年表ZZQXW"` (body copied from the client's raw output) |
| `2026-11-20_http429_rate-limited.xml` | an SRU request that got HTTP 429 (no Retry-After) |

**Live checks after the review fixes** (2026-11-20, 13:44–13:55 JST, 15 requests, one at a time, ≥3.5 s apart, no automatic retries):

| Check | Result |
|---|---|
| provider table page (to copy the footnotes) | 200 |
| `search --title 儒学年表 --until 1920` | ok, 3 (all 1919) — `until` works |
| `search --title 儒学年表 --creator ZZQXW` | zero — `creator` control |
| `search 儒学 --cnt 1 --json` | ok, 8856; `source_id` `R100000092-I2324_418254` (whole ID kept) |
| `record R100000092-I2324_418254` | ok, 1 record (round trip of the long ID); record rights CC0 |
| `record R100000002-I000000583552` | 429 on the first try; ok on a later run: 5 holdings, 2 source records, PID 969133 |
| `sru 'title="儒学年表" AND from="1900" AND until="1950"' --max 2 --only-bib` | ok, 10; holdings "not requested" |
| `manifest 969133` | ok, 232 canvases |
| `sru 'jpno="43036177"' --schema dcndl` | 429 on the first try; ok on a later run: v2 (dcndl) record parsed, 5 holdings |
| `search --title 儒学年表 --from 1923` | 429 twice — **not verified** |
| `sru 'title = "andy"' --max 1 --only-bib` | 429 twice — the spaced CQL form is **not verified** live (the code reviewer saw `title="andy"` return 1,899 matches) |

6 of the 15 requests got 429 (no `Retry-After`).

**Live checks after review round 2** (2026-11-20, 14:13–14:14 JST, 3 requests, ≥6 s apart, all 200):

| Check | Result |
|---|---|
| `record https://ndlsearch.ndl.go.jp/en/books/R100000002-I000000583552` | ok; same record as the Japanese permalink; digital copy PID 969133 shows call no. `R121.3-Sh21ウ` and rights statement `pdm` |
| `manifest https://dl.ndl.go.jp/pid/969133/1/15` | ok; PID 969133, 232 canvases |
| `record R100000092-I2324_418254` | ok; metadata CC0 (record rights), and the source item's four rights statements (Japanese, English, two guidance URLs) |
