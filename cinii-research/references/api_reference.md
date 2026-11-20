# CiNii Research and CiNii Books: API reference

Both services are run by the National Institute of Informatics (NII, 国立情報学研究所), Japan.

**Evidence labels.** Every behaviour below carries one label:

- **[live]** — checked live on 2026-11-20 (JST) with the User-Agent `humanities-skills/cinii-research/1.0.0 (+https://github.com/kltng/humanities-skills)`, **no appid**, serial requests at least 1.5 s apart.
- **[failed live]** — tried live on 2026-11-20 (JST); it did not work.
- **[docs]** — written in NII's documentation only; we did not test it.

Where a row was checked under different conditions (for example with a made-up appid, or curl's default User-Agent), the row says so; that is an exception to the legend above.

Counts (for example "4551 hits") are what we saw on that date. They will change.

## 1. Common rules

| Rule | Evidence |
|---|---|
| All requests are HTTP GET. Send UTF-8 text percent-encoded (`儒学` → `%E5%84%92%E5%AD%A6`). | [live] |
| OpenSearch requests need `format=json` for JSON. Without it, Research answers HTML and Books answers Atom. | [docs] (we always sent `format=json`) |
| `appid` (application ID) is listed as **Required** on every OpenSearch, holder and library endpoint, and NII asks for it on `.json`/`.rdf` record URLs too. | [docs] https://support.nii.ac.jp/en/cinii/api/developer |
| Without an appid, every search, holder and library call below still answered 200. | [live] |
| A made-up appid (`appid=INVALID-TEST-ID`) got **HTTP 403** with an HTML "アクセスが拒否されました / Forbidden" page. So a wrong appid is worse than none. | [live] — exception: sent **with** a made-up appid |
| Never put the appid in links you show to people, and never share it: Web API regulations Art. 5.1, "The User shall not lend, loan or assign the API Key to a third party." | [docs] https://support.nii.ac.jp/sites/default/files/cinii/en_webapi-term.pdf |
| `access-control-allow-origin: *` was present on the Research article search and the Books search answers, but **absent** on the Research holder answer (`/opensearch/holder?ncid=AA1258552X&year=2005`). Do not rely on it for browser pages. | [live] (those three requests only) |
| Step 1's article search with curl's **default** User-Agent (`curl/8.7.1`) answered 200 with the same hit. | [live] — exception: no custom User-Agent, one request only |

### How to read the HTTP answer (also for tools that only fetch a URL)

| What you see | Meaning | What to do |
|---|---|---|
| `200`, JSON, `opensearch:totalResults` > 0 | Results | Read `items`. |
| `200`, JSON, `opensearch:totalResults` = 0, `items: []` | **Zero results** (a real answer) | Change the query. |
| `202`, empty body, header `x-amzn-waf-action: challenge` | **Firewall challenge** (AWS WAF wants a browser) | Do not retry. Use the search summary or the CiNii Books record. |
| Empty body and you cannot see the status or headers | **Empty response, cause unknown** | Do not call it "zero results". Try the search URL instead. |
| `429` (with or without `Retry-After`) | **Rate-limited** | Wait. Honour `Retry-After`. |
| `503` | Service unavailable | Wait and try later. |
| `403`, HTML page | Refused (we saw this with a wrong appid) | Check the appid. |
| `404`, empty body | Wrong path (for example v1 `researchers`) | Check the URL. |

## 2. CiNii Research OpenSearch (search)

```
v1: https://cir.nii.ac.jp/opensearch/{type}?{params}
v2: https://cir.nii.ac.jp/opensearch/v2/{type}?{params}
```

### Types

| Type | v1 | v2 | `q=儒学` total (2026-11-20) | Evidence |
|---|---|---|---|---|
| `all` | research products **and** projects, incl. research data | adds **researchers** | v1 4551 / v2 4925 | [live] |
| `projectsAndProducts` | — | same population as v1 `all` | 4551 | [live] |
| `articles` | yes | yes | 1521 | [live] |
| `books` | yes | yes | 2519 | [live] |
| `dissertations` | yes | yes | 92 | [live] |
| `data` | yes | yes | 12 | [live] |
| `projects` | yes | yes | 328 | [live] |
| `researchers` | **404, empty body** | 374 | — | v1 [failed live], v2 [live] |

The researcher 404 is a version boundary: `researchers` exists only under `/opensearch/v2/`. The client sends `researchers` and `projectsAndProducts` to v2 automatically.

### Parameters

| Parameter | Meaning | Evidence (controls change one parameter only) |
|---|---|---|
| `q` | free words | [live] |
| `title` | title words. `title=経済倫理と儒学` → 1 hit, CRID 1520572357593323264 | [live] |
| `creator` | author name. Base (title only) 1 hit; `+creator=谷口` 1 hit; `+creator=ZZZXYZ` **0** | [live] |
| `from`, `until` | year `YYYY` or `YYYYMM`. With `title=経済倫理と儒学` (article dated 2005-02), one bound at a time: `from=2005` → 1, `from=2006` → **0**; `until=2005` → 1, `until=2004` → **0** | [live] |
| `languageType` | language of the **material**, ISO 639-1, comma list. `ja` → 1; `fr` → **0** | [live] |
| `lang` | language of the **answer** (`ja` default, `en`). `lang=en` changed `@context.@language` to `en`; titles stayed Japanese | [live] |
| `isFullTitle=true` | exact title match, **books only** (NII's table). `books?title=儒学` 1248 → with `isFullTitle=true` **1**. The one hit was "Li Zehou and Confucian philosophy". The answer does not show which field matched; a title form not included in the search answer is our **hypothesis**, not checked. `title=日本儒学年表`: 3 → 3 (all three really have that title) | [live] |
| `hasLinkToFullText=true` | only records with a full-text link. `q=儒学` articles 1521 → **545**. `=false` gave **1521** (no filter), so never send `false` | [live] |
| `dataSourceType` | source database, e.g. `IRDB` (institutional repositories), `JALC`, `CROSSREF`, `NDL_SEARCH`, `CIB`, `KAKEN`. `q=儒学&dataSourceType=IRDB` → 445 | [live] (IRDB only) |
| `doi` | DOI. `doi=10.11517/jjsai.36.3_331` → 1 hit, CRID 1390006432294648704 | [live] |
| `ncid` (books) | NCID. `ncid=BN03966690` → 1 hit, CRID 1970867909861418798 | [live] |
| `fano` (books) | holding library ID. v2 `ncid=BN03966690&fano=FA001007` → 1; `fano=FA999999` → **0** | [live] |
| `projectId` (projects) | KAKEN project number. `24K00001` → 1 | [live] |
| `sortorder` | 0 newest, 1 oldest, 4 relevance (default), 10 most cited (articles only). `10` changed the first hit | [live] (10), [docs] (others) |
| `start` | 1-based position, max 10000. `start=2` gave a different second article | [live] |
| `count` | 1–200, default 20 | [docs] |
| `issn`, `isbn`, `publisher`, `affiliation`, `researcherId`, `volume`, `number`, `pages`, `category`, `description`, `awardInstitution`, `degree`, `resourceType`, … | see NII's table | [docs] https://support.nii.ac.jp/en/cir/r_opensearch |

Ready-encoded example (works in any fetch tool) [live]:
```
https://cir.nii.ac.jp/opensearch/articles?title=%E7%B5%8C%E6%B8%88%E5%80%AB%E7%90%86%E3%81%A8%E5%84%92%E5%AD%A6&count=1&format=json
```

### Response (JSON) [live]

Top level: `opensearch:totalResults` (number), `opensearch:startIndex` (1-based), `opensearch:itemsPerPage`, `items` (list), `@context` (`@language` = answer language).

Item fields (all optional; lists may be single values):

| Field | Example | Normalised as |
|---|---|---|
| `@id`, `link.@id` | `https://cir.nii.ac.jp/crid/1520572357593323264` | `source_id` (CRID), link role `permalink` |
| `rdfs:seeAlso.@id` | `…/crid/1520572357593323264.json` | link role `record_json` (often blocked, see §3) |
| `title` | `経済倫理と儒学` | `title` |
| `dc:creator` | list of names | `creators` |
| `dc:publisher` | `いわき : 昌平黌儒学文化研究所` | `publisher` |
| `dc:type` | `Article`, `Book`, `Dissertation`, `Dataset`, `Project`, `Researcher` | `type` |
| `prism:publicationName`, `prism:issn`, `prism:volume`, `prism:number`, `prism:startingPage`, `prism:endingPage` | journal data. The 谷口 article has `prism:number` 6 and **no** volume | `publication`, ISSN in `identifiers` |
| `prism:publicationDate` or `dc:date` | `2005-02`; dissertations use `dc:date` (`2001-02-22`) | `date` |
| `dc:identifier[]` | `{"@type": "cir:NAID", "@value": "40007363600"}`; types seen: NCID, ISBN, LCCN, DOI, NAID, NDL_BIB_ID, KAKEN, JGN, KAKEN_RESEARCHERS, NRID, RESEARCHMAP, CINII_AUTHOR_ID, URI | `identifiers` (type without `cir:`, value always a string; URI entries dropped) |
| `dc:source[].@id` | NDL Search page, `https://dl.ndl.go.jp/pid/3181693`, KAKEN page, `https://ci.nii.ac.jp/ncid/…#entity` | link role `source_record` |
| `dc:subject` | list of keywords (the KAKEN project 24K00001 has 12) | `subjects` (list of strings) |
| `description`, `ndl:degreeName`, `ndl:dissertationNumber` | | kept when present |

**Shape check (per endpoint).** The client accepts a search answer only if all of these hold:
- it is a JSON object, with the channel at the top level (Research search) or in `@graph[0]` (Books search, holder, library);
- the channel's own `@id` points to the endpoint that was asked: `cir.nii.ac.jp/opensearch/<type>` (or `/opensearch/v2/<type>`), `ci.nii.ac.jp/books/opensearch/search`, `cir.nii.ac.jp/opensearch/holder` or `cir.nii.ac.jp/opensearch/library`;
- `opensearch:totalResults` is a whole number, and there are never more rows than the total;
- every row `@id` has the right ID type: a CRID page (`cir.nii.ac.jp/crid/<digits>`) for Research search, an NCID page (`ci.nii.ac.jp/ncid/<NCID>`) for Books search, a library page (`ci.nii.ac.jp/library/FA…`) for holder and library;
- `items` is a list of objects. One real exception: CiNii Books zero-hit and past-the-end pages have **no** `items` key and `opensearch:itemsPerPage` `"0"` (live, reviewer, 2026-11-20; samples `books_search_zero.json`, `books_search_past_end.json`); these count as zero rows. Missing `items` with a positive total is otherwise an error.

Anything else — `null`, `[]`, `{"error": ...}`, or another endpoint's JSON (for example a Books ISSN answer given to the holder call) — gives `status: "error"` with `unexpected response shape`, never a false `ok`. A record must have a text `@id` that is the requested CRID page (`cir.nii.ac.jp/crid/<CRID>`; NII's documented example uses `test.cir.nii.ac.jp`) or the requested NCID page (`ci.nii.ac.jp/ncid/<NCID>`).

## 3. One full record (`/crid/<CRID>.json`)

| Route | Result | Evidence |
|---|---|---|
| `https://cir.nii.ac.jp/crid/1520572357593323264.json` | **HTTP 202, `content-length: 0`, `x-amzn-waf-action: challenge`** | [failed live] (13:11, 13:18 and, with `curl -G`, 13:37 JST) |
| Same with `Accept: application/ld+json`, `.rdf`, and NII's own example CRID 1390006432294648704 | same 202 challenge | [failed live] (reviewer's capture, same day) |
| With a registered appid | unknown | not tested (we have no appid) |
| The browser page `https://cir.nii.ac.jp/crid/<CRID>` | for people in a browser | — |

The 202 is AWS WAF's "challenge" action: the server wants JavaScript from a real browser. It is not a job to poll. The client reports `status: "unavailable"` and makes **no retry**. It keeps:
- the summary you already have, but only if its CRID is the same CRID;
- or, with `--title` / `--doi`, one search hit whose CRID is the same (one extra request);
- the permalink `https://cir.nii.ac.jp/crid/<CRID>`;
- for a record with an NCID, the CiNii Books record as a `fallback` labelled `cinii_books_ncid`.

A bare CRID with no summary gives only the permalink.

The detail schema [docs] (https://support.nii.ac.jp/en/cir/r_json): `@type`, `dc:title[]` (`@language`, `@value`), `creator[].foaf:name[]`, `productIdentifier[].identifier.{@type,@value}` (different from search `dc:identifier[]`), `publication.{prism:publicationName, publicationIdentifier[], prism:volume, prism:number, prism:startingPage, prism:endingPage, prism:publicationDate}`, `relatedProduct[].{@id, @type, productIdentifier[], relationType[]}` (citations, references) and `relatedProductListTruncated`. The parser is tested on NII's published example (`references/samples/nii_doc_example_crid_1390006432294648704.json`, copied from https://support.nii.ac.jp/en/cinii/api/api_outline).

## 4. CiNii Books

### Search: `https://ci.nii.ac.jp/books/opensearch/search`

| Parameter | Evidence |
|---|---|
| `q` (free words), `issn` (no hyphen), `format=json`, `count`, `p` | [live] |
| `title`, `title_exact`, `author`, `publisher`, `isbn`, `ncid`, `year_from`, `year_to`, `type` (1 books, 2 journals), `fano`, `lang`, `sortorder` | [docs] https://support.nii.ac.jp/en/cib/api/b_opensearch |

Paging: `p` is the **1-based page**; the answer's `opensearch:startIndex` is **0-based** and a string. `q=日本儒學年表&count=2` → startIndex `"0"`, 2 items; `&p=2` → startIndex `"2"`, the third record BN05051729. [live]

Response [live]: `@graph[0]` is the channel: `opensearch:totalResults` (string, e.g. `"3"`), `items[]`. Item: `@id` and `link.@id` = `https://ci.nii.ac.jp/ncid/BN03966690` (the **NCID is the last part of `@id`**; there is no `cinii:ncid` field in search items), `title`, `dc:creator` (string), `dc:publisher` (list), `dc:date`, `prism:publicationDate`, `cinii:ownerCount` (string, `"50"`), `rdfs:seeAlso.@id` (`.json` record), and for journals `dcterms:hasPart[].@id` = `urn:issn:13457977`.

`issn=13457977` → NCID `AA1258552X` (研究論集儒学文化, ownerCount 1). [live]

### Record with holding libraries: `https://ci.nii.ac.jp/ncid/<NCID>.json` [live]

- `@graph[0]`: `@type` `bibo:Book` or `bibo:Journal`, `dc:title` (plain value + reading with `@language: ja-hrkt`), `dcterms:alternative`, `dc:creator`, `foaf:maker[].foaf:name`, `dc:publisher`, `dcterms:extent`, `dc:language`, `dc:date`, `prism:publicationDate`, `cinii:ncid`, `cinii:ownerCount`, `dc:subject` (`NDC8:121.53`), journals: `prism:issn`, `cinii:volumeYear`, `cinii:note`.
- `bibo:owner[]`: `@id` (`https://ci.nii.ac.jp/library/FA001007`), `foaf:name`, `rdfs:seeAlso.@id` = the library's **OPAC** link (may be missing).
- The title reading is the `dc:title` entry that has a `@language`: `ja-hrkt` (kana) for 日本儒學年表, but `ko` (hangul, `유학 연구`) for the Korean journal AA12583160 (reviewer's live capture, same day). The client keeps it as `title_reading` + `title_reading_language`.
- `prism:publicationDate` can be `[null]` (AA12583160). The client takes the first non-empty value of `prism:publicationDate`, then `dc:date`, else JSON `null`.
- BN03966690: ownerCount **50**, 50 entries, **48 unique library IDs** (FA001798 and FA011758 appear twice). Some owners are outside Japan (ミュンヘン大学, オックスフォード大学 ボドリアン図書館, ケンブリッジ大学) and have no OPAC link.
- **Not paged**: `?p=2&count=2` returned the same 50 (reviewer, same day). One call is enough; never loop.

## 5. CiNii Research holdings and libraries

### `https://cir.nii.ac.jp/opensearch/holder` (preferred route)

| Parameter | Evidence |
|---|---|
| `ncid` (required, exact), `format=json` | [live] |
| `fano` (one library) | [live] (`ncid=BN03966690&fano=FA001007` → 1) |
| `year` (journals) | [live]: `ncid=AA1258552X&year=2005` → 1 holder; `year=1800` → **0** |
| `issue` (journals) | [live] but **no effect seen**: `year=2005` with `issue=6`, `issue=5` and `issue=99` all → the same 1 holder |
| `vol`, `cont`, `ill`, `ill_stat`, `ill_copys`, `ill_loans`, … | [docs] https://support.nii.ac.jp/en/cir/r_opensearch_hold |

- Not paged: one call returns every holder (`BN03966690` → 50 items). [live]
- Response: `@graph[0].opensearch:totalResults` (number) and `items[]`: `@id`/`link.@id` (library page), `title` (library name), `rdfs:seeAlso.@id` = **library JSON** (not the OPAC), `dc:identifier[]` (`cir:FANO`), `cir:catalogUrl.@id` = the library's **OPAC** link (may be missing). [live]
- So the holder search gives `library_json` and `opac`; the NCID record gives only `opac`. Keep the roles apart.
- Each library row is normalised with the common fields (`source_id` = FA-ID, `title` = name, `creators` [], `date` null, `identifiers` [{`FANO`}], `links`, `provider`, `status`) plus `library_id` and `name`. A row without a library ID is counted as an entry but not as a unique library.

**What a journal holding proves.** For the article 谷口 典子「経済倫理と儒学」(研究論集儒学文化 no. 6, 2005): ISSN 13457977 → NCID AA1258552X → holder 国文学研究資料館 (FA009188). The `year=2005` / `year=1800` pair shows that the library's holding range covers 2005. The `issue` filter did not change anything, and the library's OPAC refused our script (HTTP 403 at `opac.nijl.ac.jp`), so **holding of issue no. 6 itself is not established**. Say "the library holds this journal, including 2005", not "the library holds no. 6".

### `https://cir.nii.ac.jp/opensearch/library`

`name` = FA-ID (exact) or name words (partial). Paged with `p` (1-based) and `count` (default 20); `opensearch:startIndex` was `0` on page 1. `name=FA001007` → 1 (北海道大学 附属図書館); `name=北海道大学&count=3` → 18 total. [live] Other parameters (`sortorder`) [docs] https://support.nii.ac.jp/en/cir/r_opensearch_lib.

## 6. Identifiers and where they lead

| ID | Example | Next step | Evidence |
|---|---|---|---|
| CRID | 1520572357593323264 | `https://cir.nii.ac.jp/crid/<CRID>` (browser) | [live] (in search hits) |
| NAID (old CiNii Articles ID) | 40007363600 | `https://ci.nii.ac.jp/naid/40007363600` → **301** to the CRID page | [live] |
| DOI | 10.11517/jjsai.36.3_331 | `https://doi.org/<DOI>`; or Research `articles?doi=` | [live] (search); DOI resolver 302 to J-STAGE (reviewer, same day) |
| NCID | BN03966690 | `/ncid/<NCID>.json`, `/opensearch/holder?ncid=` | [live] |
| ISSN | 13457977 | Books `search?issn=` → journal NCID | [live] |
| FA-ID (library) | FA001007 | `/opensearch/library?name=` | [live] |
| NDL_BIB_ID | 8002551 | `http://id.ndl.go.jp/bib/8002551` (see the `ndl-search` skill) | seen in hits [live] |
| KAKEN project / researcher | 24K00001 / 70708031 | `https://kaken.nii.ac.jp/grant/KAKENHI-PROJECT-24K00001/` (given in the hit) | [live] |

## 7. Limits, rate and errors

- Research: `count` ≤ 200, `start` ≤ 10000 [docs]; positions after 10000 cannot be reached.
- NII publishes no request rate. Its registration page warns that "huge accesses in short time which affect other users may be blocked without notice". [docs] The client waits ≥ 1 s between its own requests (our choice), never runs requests in parallel, and cannot control other users on the same network (for example a whole workshop room behind one address).
- One request at a time: all clients in one Python process share one lock and one "last request" time, so threads and several clients still send requests one by one, ≥ 1 s apart. The spacing is measured with the client's clock. All default clients share `time.monotonic`. If you inject your own `clock=` (tests), spacing is shared only among clients given **the same clock object**; two separate bound-method lookups such as `clock.now` and `clock.now` count as different clocks.
- Retry policy (client): only on 429 and 503. First request + up to 3 retries. Wait = `Retry-After` (seconds or HTTP date) when valid, else 5, 15, 45 s. Total wait budget 90 s, **including** the 1 s spacing. Before each retry the client checks the remaining budget under the shared lock, so a request by another client during the wait cannot push it past 90 s. If the next wait would pass the budget, it stops: 429 → `rate_limited`; 503 → `unavailable`; both with `retry_after` (seconds) and `retry_at` (ISO time).
- `Retry-After` is read as ASCII decimal seconds (`[0-9]+`) or an HTTP date. Any other text (for example `²` or `1_0`) is ignored and the normal 5/15/45 s backoff is used. A deadline that can be written as a date is kept even when it is far beyond the budget (`Retry-After: 1000000001` → `retry_after` 1000000001, a `retry_at` in 2058). A number longer than 12 digits, or a date that cannot be represented, gives `retry_after: null` and `retry_at: "unknown"`.
- With `raw=True` the final 429/503 body is kept (masked). If an error body is cut off, the client keeps its HTTP status and `Retry-After`, keeps the part that arrived, and adds "The response body was cut off." to `error`. A cut-off successful answer (`IncompleteRead`) or a network error gives `status: "error"`. We did not see a 429 or 503 from CiNii on 2026-11-20.
- `record` fetches more (a title/DOI search, the CiNii Books record) **only** after the firewall challenge. After 429, 503, 403 or another error it returns at once. The top-level `status` is always the detail request's status. The extra requests report separately: `fallback_search` = `{by: title|doi, status, matched, error?, retry_after?, retry_at?, request_url, source}` and `fallback` = `{source: cinii_books_ncid, status, item (or null), error?, retry_after?, retry_at?}`. If the fallback search failed, `note` says the CRID could not be checked; it never says "found no hit".
- `學`/`学`: Research `q=儒學` and `q=儒学` → both 4551 with the same first CRID; Books `日本儒學年表` / `日本儒学年表` → both 3 with the same first two NCIDs (reviewer, same day). This compares totals and the first hits only, not every record. [live]

## 8. CiNii Books → CiNii Research merger

NII completed functional integration of CiNii Books into CiNii Research on March 30, 2026. "CiNii Books parallel operation period: Around March 2026 to around March 2027." After that, CiNii Books URLs will redirect to CiNii Research, so hosts and JSON shapes may change. Prefer the Research holder route. Source: https://support.nii.ac.jp/en/cir/cib_integration [docs, read 2026-11-20].

## 9. Recorded samples (`references/samples/`)

Real responses recorded on 2026-11-20 (JST), no appid. Use them to practise offline or when the service is down. `*_trimmed.json` files keep only a few holders; their counts (`ownerCount`, `totalResults`) still show the full number.

| File | Request |
|---|---|
| `research_articles_title.json` | `/opensearch/articles?title=経済倫理と儒学&count=1&format=json` |
| `research_articles_zero.json` | same + `creator=ZZZXYZ` (zero results) |
| `research_researchers_v2.json` | `/opensearch/v2/researchers?q=儒学&count=1&format=json` |
| `research_dissertations.json` | `/opensearch/dissertations?q=儒学&count=1&format=json` |
| `books_search_p1.json`, `books_search_p2.json` | Books `search?q=日本儒學年表&count=2&format=json` (`&p=2`) |
| `books_search_issn.json` | Books `search?issn=13457977&count=1&format=json` |
| `books_search_zero.json`, `books_search_past_end.json` | Books zero-hit title search and `issn=13457977&p=2&count=1` (no `items` key); recorded by the code reviewer on 2026-11-20 |
| `books_ncid_AA12583160_trimmed.json` | `/ncid/AA12583160.json` (Korean journal: `ko` title reading, `prism:publicationDate: [null]`; from the code reviewer's live capture on 2026-11-20, 2 owners kept) |
| `books_ncid_BN03966690_trimmed.json` | `/ncid/BN03966690.json` (6 of 50 owners kept, incl. a repeated ID and two without OPAC) |
| `research_holder_BN03966690_trimmed.json` | `/opensearch/holder?ncid=BN03966690&format=json` (4 of 50 kept) |
| `research_holder_AA1258552X_year2005_issue6.json` | `/opensearch/holder?ncid=AA1258552X&year=2005&issue=6&format=json` |
| `research_library_FA001007.json` | `/opensearch/library?name=FA001007&format=json` |
| `nii_doc_example_crid_1390006432294648704.json` | **Not recorded by us**: NII's documented JSON-LD example (support.nii.ac.jp/en/cinii/api/api_outline) |

## 10. Official documentation

- Research OpenSearch: https://support.nii.ac.jp/en/cir/r_opensearch
- Research holdings: https://support.nii.ac.jp/en/cir/r_opensearch_hold
- Research library: https://support.nii.ac.jp/en/cir/r_opensearch_lib
- Research JSON-LD: https://support.nii.ac.jp/en/cir/r_json
- Books OpenSearch: https://support.nii.ac.jp/en/cib/api/b_opensearch
- Books JSON-LD: https://support.nii.ac.jp/en/cib/api/b_json
- API overview and open data: https://support.nii.ac.jp/en/cinii/api/api_outline
- API registration (appid): https://support.nii.ac.jp/en/cinii/api/developer (form: https://api.ci.nii.ac.jp/en/)
- Web API regulations: https://support.nii.ac.jp/sites/default/files/cinii/en_webapi-term.pdf
