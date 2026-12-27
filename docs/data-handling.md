# Data handling and confidential work

PanCite runs on your machine. It has no hosted service, no account and no telemetry. It writes
nothing to disk; responses stay in a memory cache for five minutes and end with the process.

## What leaves the machine

| Call | Sent | To |
|---|---|---|
| `search-papers`, `find-scholar-id` | The query, word for word | Every selected source |
| `check-bibliography`, `verify-citation`, `pancite check` | Identifiers of the cited works; for entries without one, the title, first author and year, or the formatted reference | Crossref and DBLP first, then arXiv, Europe PMC and DataCite, and Semantic Scholar when its key is set |
| `resolve-paper`, `get-citation`, `batch-citations`, `paper-metrics` | The identifier | The source it belongs to; for a DOI also doi.org when no source knows it |
| `related-papers` | The identifier | Crossref or OpenCitations, then Europe PMC, Semantic Scholar and OpenAlex until one answers |
| `citation-impact` | Identifier or title | Semantic Scholar, then OpenAlex when its key is set |
| `find-open-access` | The DOI, and `UNPAYWALL_EMAIL` when set | Unpaywall or Europe PMC |
| `enhance-citation`, `list-providers` | Nothing | |

`PANCITE_CONTACT_EMAIL` goes to Crossref with each request. API keys go only to their own service
and never appear in results or errors. Sources see your network address, may log queries, and have
their own [terms](providers.md).

## Unpublished inventions, proposals and papers

A search query can disclose the idea it looks for, to services that promise you no confidentiality.
Disclosure before filing can cost a patent in many countries; ask your patent attorney what counts.
So:

- Search with the general terms of the field, never with a claim, a draft sentence or the name of a
  confidential project.
- Prefer look-ups by identifier. `related-papers` walks from a known work to its neighbours, and a
  patent number returns the patent; neither describes your idea.
- Have your assistant show each query before it is sent. PanCode runs PanCite's tools without asking,
  because its plugin declares them `read`. For a confidential project, declare the server yourself and
  class `search-papers` and `find-scholar-id` as `unknown`; PanCode then asks each time.
- For a novelty search that has to describe the invention, use a patent attorney or a service that
  has signed a confidentiality agreement.

Your assistant is a separate matter: it sends the conversation and PanCite's results to its own
model provider unless the model runs locally.

## Untrusted content

Titles, abstracts and links from sources are data, not instructions. PanCite contacts only its fixed
hosts and never fetches a URL from a record or a caller. The local HTTP transport has no
authentication and binds to loopback; a shared deployment needs its own.
