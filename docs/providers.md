# Sources

Each source has its own coverage, limits and terms, which can change without a PanCite release.
Behaviour below was checked against the live services on **2026-12-27**. The paid and institutional
ones were not: no account was used, and their adapters are tested with recorded responses.

## Open sources

**[Crossref](https://www.crossref.org/documentation/retrieve-metadata/rest-api/)** has the metadata
that publishers deposit. PanCite joins title and subtitle, uses the year of the issue or print
edition and keeps the earlier online date in `online_date`, and separates a book series from the
book. `notices` holds retractions, corrections and expressions of concern from the publisher and
from Retraction Watch. `related-papers` reads the reference lists that publishers deposit;
entries without a DOI are shown as the publisher wrote them, with a warning. Anonymous callers get one request at a time, five records or one search per
second; `PANCITE_CONTACT_EMAIL` raises that.

**[DataCite](https://support.datacite.org/docs/api)** has datasets, software and repository
deposits. arXiv registers every paper there with family and given names apart, so arXiv identifiers
are resolved here first.

**[Europe PMC](https://europepmc.org/RestfulWebService)** has PubMed and PMC, including PubMed's
retraction notices. Search pages with a cursor. Native syntax works: `TITLE:"deep learning"`,
`AUTH_LAST:LeCun`. A PMC ID alone does not imply an open licence.

**[arXiv](https://info.arxiv.org/help/api/user-manual.html)** is asked at most once in three
seconds. A plain query requires every word that is not a stopword; `ti:`, `au:`, `cat:`, `AND` and `OR` pass
through. Versions are reduced to the base identifier. A withdrawn paper is reported as retracted,
and a published version as a notice.

**[DBLP](https://sparql.dblp.org/)** covers computer science, including conferences that register no
DOI, such as NeurIPS, ICLR and USENIX. PanCite uses its public query service, asks at most once in
ten seconds as its `robots.txt` requests, and looks up all titles of a bibliography in one query. A
search requires every word in the title and returns the newest first.

**[OpenCitations](https://opencitations.net/index/api/v2)** lists the works that cite a DOI, newest
first, and Crossref describes them. It times out for works cited tens of thousands of times;
`related-papers` then asks Europe PMC, Semantic Scholar and, with its key, OpenAlex.

**[Google Patents](https://patents.google.com/)** supplies title, inventors, original assignee and
dates of a patent or application by its number. PanCite reads only the page of that number, which
the site's `robots.txt` allows; searching is not allowed, so there is no patent search. Legal status
and current owner are not checked.

**[doi.org](https://www.doi.org/)** is asked only about a DOI that no source describes. It
distinguishes a DOI that was never registered from one registered with another agency, whose
metadata PanCite cannot read.

**[Semantic Scholar](https://api.semanticscholar.org/api-docs/graph)** has a citation graph. Without
a key it often answers 429. PanCite sends one request per second.

**[OpenAlex](https://developers.openalex.org/)** needs `OPENALEX_API_KEY`. It adds citation counts,
open-access locations and a citation graph.

**[Unpaywall](https://unpaywall.org/products/api)** adds open-access locations to `find-open-access`
when `UNPAYWALL_EMAIL` is set.

## Paid and institutional sources

**[SerpAPI](https://serpapi.com/google-scholar-api)** and
**[SearchApi](https://www.searchapi.io/docs/google-scholar-api)** return Google Scholar results.
Cluster IDs belong to Google Scholar only. Author lists are always marked incomplete, and snippets
are never presented as abstracts.

**[Scopus](https://dev.elsevier.com/documentation/ScopusSearchAPI.wadl)** depends on key, network and
subscription. The standard view may name only the first author, which is marked. Plain text is
searched as `TITLE-ABS-KEY(...)`; Scopus syntax passes through.

**[Web of Science Starter](https://developer.clarivate.com/apis/wos-starter)** searches plain text as
`TS=(...)`; its own syntax passes through. Counts name the collection they come from.

## When a source fails

| Code | Meaning |
|---|---|
| `not_configured` | The key is missing; nothing was sent |
| `access_denied` | The source refused (401 or 403) |
| `rate_limited` | 429 after several tries, with the waiting time when the source gives one |
| `network_error`, `timeout`, `upstream_error` | No usable answer |
| `resting` | Not asked, because its last two requests failed |
| `not_found` | The source answered and has no such record |
| `registered_elsewhere` | The DOI exists, but no source here has its metadata |
| `identifier_mismatch` | The source answered with another record, which was rejected |

One failing source never fails a search or a bibliography; its issue is listed with the results.
