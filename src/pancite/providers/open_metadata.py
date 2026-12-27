"""Crossref and DataCite: free DOI metadata without a mandatory API key."""

from typing import Any
from urllib.parse import quote

from ..http import ProviderError
from ..identifiers import ARXIV_DOI, Identifier, normalize_doi
from ..models import Author, Metric, Notice, Paper
from ..references import fold
from .base import Page, Provider, clean, first, integer


def date(value: dict[str, Any] | None) -> str | None:
    """A Crossref partial date as YYYY, YYYY-MM or YYYY-MM-DD."""
    parts = first((value or {}).get("date-parts")) or []
    if not parts or not parts[0]:
        return None
    return "-".join(str(p).zfill(4 if i == 0 else 2) for i, p in enumerate(parts))


class Crossref(Provider):
    id = "crossref"
    name = "Crossref"
    description = (
        "Publisher-deposited DOI metadata and citation counts; optional polite-pool email."
    )
    documentation = "https://www.crossref.org/documentation/retrieve-metadata/rest-api/"
    kinds = ("doi",)
    capabilities = ("search", "resolve", "references")
    root = "https://api.crossref.org/works"

    def params(self, **kwargs: Any) -> dict[str, Any]:
        if self.settings.contact_email:
            kwargs["mailto"] = self.settings.contact_email
        return kwargs

    @staticmethod
    def people(listed: list[dict[str, Any]] | None) -> list[Author]:
        return [
            Author(
                name=clean(a.get("name"))
                or " ".join(filter(None, [clean(a.get("given")), clean(a.get("family"))]))
                or "[Unnamed author]",
                given=clean(a.get("given")),
                family=clean(a.get("family")),
                suffix=clean(a.get("suffix")),
                organization="name" in a,
                orcid=a.get("ORCID"),
            )
            for a in listed or []
        ]

    def parse(self, data: dict[str, Any]) -> Paper:
        doi = data.get("DOI", "")
        title = clean(first(data.get("title"))) or ""
        for part in map(clean, data.get("subtitle") or []):
            # Publishers deposit "Hermes" and its subtitle apart; some repeat it in the title.
            if part and title and fold(part) not in fold(title):
                title += (" " if title[-1] in ":?!.–—" else ": ") + part
        # Crossref's published date is the earliest one. References use the year of the issue.
        issue = data.get("journal-issue") or {}
        printed = date(data.get("published-print") or issue.get("published-print"))
        published = (
            date(data.get("published")) or date(data.get("issued")) or date(data.get("approved"))
        )
        dated = printed or published
        event = data.get("event") or {}
        containers = [name for name in map(clean, data.get("container-title") or []) if name]
        # A chapter or paper of a book series names the series first and its own volume last.
        series = (
            containers[0]
            if len(containers) > 1
            and data.get("type") in {"book-chapter", "proceedings-article", "reference-entry"}
            else None
        )
        institution = clean((first(data.get("institution")) or {}).get("name"))
        notices = [
            Notice(
                type=update.get("type") or "update",
                identifier=normalize_doi(update.get("DOI")),
                date=date(update.get("updated")),
                source="Retraction Watch via Crossref"
                if update.get("source") == "retraction-watch"
                else "publisher via Crossref",
            )
            for update in data.get("updated-by") or []
        ]
        notices += [
            Notice(
                type="published_version", identifier=normalize_doi(r.get("id")), source="Crossref"
            )
            for r in (data.get("relation") or {}).get("is-preprint-of", [])
        ]
        count = integer(data.get("is-referenced-by-count"))
        return self.paper(
            doi,
            f"{self.root}/{quote(doi, safe='')}",
            identifiers={"doi": doi},
            title=title,
            authors=self.people(data.get("author")),
            editors=self.people(data.get("editor")),
            year=integer((dated or "")[:4]),
            publication_date=dated,
            online_date=date(data.get("published-online")),
            venue=(containers[-1] if series else first(containers)) or institution,
            series=series,
            venue_aliases=[
                name
                for value in (
                    series,
                    first(data.get("short-container-title")),
                    event.get("acronym"),
                    event.get("name"),
                )
                if (name := clean(value))
            ],
            publisher=clean(data.get("publisher")),
            place=clean(data.get("publisher-location")),
            edition=clean(data.get("edition-number")),
            isbn=first(data.get("ISBN")),
            issn=first(data.get("ISSN")),
            type=data.get("type") or "other",
            volume=data.get("volume"),
            issue=data.get("issue"),
            pages=data.get("page") or data.get("article-number"),
            abstract=clean(data.get("abstract")),
            url=data.get("URL") or f"https://doi.org/{doi}",
            is_retracted=True
            if any(n.type in {"retraction", "removal", "withdrawal"} for n in notices)
            or title.upper().startswith("RETRACTED")
            else None,
            notices=notices,
            metrics=[Metric(provider=self.id, count=count)] if count is not None else [],
            warnings=["This record is an update/retraction notice; inspect the publisher record."]
            if any(
                u.get("type") == "retraction" and normalize_doi(u.get("DOI")) != normalize_doi(doi)
                for u in data.get("update-to") or []
            )
            and not data.get("updated-by")
            else [],
        )

    async def search(self, query: str, limit: int, offset: int) -> Page:
        data = await self.http.json(
            self.id,
            self.root,
            params=self.params(**{"query.bibliographic": query, "rows": limit, "offset": offset}),
        )
        message = data["message"]
        papers = [self.parse(item) for item in message.get("items", [])]
        total = integer(message.get("total-results")) or 0
        return Page(papers, offset + limit if offset + limit < total and papers else None)

    async def resolve(self, identifier: Identifier) -> Paper:
        data = await self.http.json(
            self.id, f"{self.root}/{quote(identifier.value, safe='')}", params=self.params()
        )
        return self.parse(data["message"])

    async def described(self, dois: list[str]) -> list[Paper]:
        """The records of several DOIs in this order, from one request; bare ones for the rest."""
        if not dois:
            return []
        data = await self.http.json(
            self.id,
            self.root,
            params=self.params(filter=",".join(f"doi:{d}" for d in dois), rows=len(dois)),
        )
        found = {p.identifiers.get("doi"): p for p in map(self.parse, data["message"]["items"])}
        return [
            found.get(doi)
            or self.paper(doi, f"https://doi.org/{doi}", identifiers={"doi": doi}, title=None)
            for doi in dois
        ]

    async def graph(self, identifier: Identifier, direction: str, limit: int, offset: int) -> Page:
        """The reference list the publisher deposited, in its order."""
        if direction != "references":
            return await super().graph(identifier, direction, limit, offset)
        data = await self.http.json(
            self.id, f"{self.root}/{quote(identifier.value, safe='')}", params=self.params()
        )
        listed = data["message"].get("reference") or []
        if not listed:
            raise ProviderError(self.id, "not_found", "The publisher deposited no reference list.")
        page = listed[offset : offset + limit]
        dois = [normalize_doi(entry.get("DOI")) for entry in page]
        described = iter(await self.described([doi for doi in dois if doi]))
        papers = []
        for entry, doi in zip(page, dois, strict=True):
            if doi:
                papers.append(next(described))
                continue
            title = entry.get("article-title") or entry.get("volume-title")
            papers.append(
                self.paper(
                    f"{identifier.value}#{entry.get('key', '')}",
                    f"{self.root}/{quote(identifier.value, safe='')}",
                    title=title or entry.get("unstructured"),
                    authors=[Author(name=entry["author"])] if entry.get("author") else [],
                    authors_complete=False,
                    year=integer(str(entry.get("year", ""))[:4]),
                    venue=clean(entry.get("journal-title")),
                    volume=entry.get("volume"),
                    pages=entry.get("first-page"),
                    warnings=["As the citing publisher wrote it, without an identifier."],
                )
            )
        return Page(papers, offset + limit if offset + limit < len(listed) else None)


class DataCite(Provider):
    id = "datacite"
    name = "DataCite"
    description = "Research datasets, software, preprints and other DOI-registered outputs."
    documentation = "https://support.datacite.org/docs/api"
    kinds = ("doi",)
    root = "https://api.datacite.org/dois"

    def parse(self, record: dict[str, Any]) -> Paper:
        data = record["attributes"]
        doi = data.get("doi", record.get("id", ""))
        authors = []
        for a in data.get("creators", []):
            orcid = next(
                (
                    i.get("nameIdentifier")
                    for i in a.get("nameIdentifiers", [])
                    if i.get("nameIdentifierScheme", "").lower() == "orcid"
                ),
                None,
            )
            given, family = a.get("givenName"), a.get("familyName")
            authors.append(
                Author(
                    name=" ".join(filter(None, [given, family]))
                    or a.get("name")
                    or "[Unnamed author]",
                    given=given,
                    # Repositories deposit teams as a person with a family name only.
                    family=family if given else None,
                    organization=not given,
                    orcid=orcid,
                )
            )
        container = data.get("container") or {}
        publisher = data.get("publisher")
        if isinstance(publisher, dict):
            publisher = publisher.get("name")
        preprint = ARXIV_DOI.fullmatch(doi)
        published = {
            normalize_doi(r.get("relatedIdentifier"))
            for r in data.get("relatedIdentifiers", [])
            if preprint
            and r.get("relationType") == "IsVersionOf"
            and r.get("relatedIdentifierType") == "DOI"
        }
        return self.paper(
            doi,
            f"{self.root}/{quote(doi, safe='')}",
            identifiers={"doi": doi, "arxiv": preprint[1] if preprint else None},
            notices=[
                Notice(type="published_version", identifier=found, source="arXiv via DataCite")
                for found in sorted(filter(None, published))
            ],
            version=None if preprint else clean(data.get("version")),
            title=(first(data.get("titles")) or {}).get("title"),
            authors=authors,
            year=integer(data.get("publicationYear")),
            type=(data.get("types") or {}).get("resourceTypeGeneral", "other").lower(),
            publisher=clean(publisher),
            venue=clean(container.get("title")),
            abstract=next(
                (
                    clean(d.get("description"))
                    for d in data.get("descriptions", [])
                    if d.get("descriptionType") == "Abstract"
                ),
                None,
            ),
            url=f"https://arxiv.org/abs/{preprint[1]}"
            if preprint
            else data.get("url") or f"https://doi.org/{doi}",
        )

    async def search(self, query: str, limit: int, offset: int) -> Page:
        data = await self.http.json(
            self.id,
            self.root,
            params={"query": query, "page[size]": limit, "page[number]": offset // limit + 1},
        )
        papers = [self.parse(item) for item in data.get("data", [])]
        total = integer(data.get("meta", {}).get("total")) or 0
        return Page(papers, offset + limit if offset + limit < total and papers else None)

    async def resolve(self, identifier: Identifier) -> Paper:
        data = await self.http.json(self.id, f"{self.root}/{quote(identifier.value, safe='')}")
        return self.parse(data["data"])
