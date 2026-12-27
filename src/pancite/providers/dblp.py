"""DBLP's public query service: computer science papers, with or without a DOI."""

import json
import re
from typing import Any

from ..http import ProviderError
from ..identifiers import Identifier
from ..models import Author, Paper
from ..references import fold
from .base import Page, Provider, clean, integer

PREFIXES = (
    "PREFIX dblp: <https://dblp.org/rdf/schema#> "
    "PREFIX ql: <http://qlever.cs.uni-freiburg.de/builtin-functions/> "
)
OPTIONAL = {
    "yearOfPublication": "year",
    "publishedIn": "venue",
    "pagination": "pages",
    "publishedInJournalVolume": "volume",
    "publishedInJournalVolumeIssue": "issue",
    "doi": "doi",
    "primaryDocumentPage": "url",
}
TYPES = {
    "Article": "journal-article",
    "Inproceedings": "proceedings-article",
    "Incollection": "book-chapter",
    "Book": "book",
    "Proceedings": "proceedings",
    "Phdthesis": "dissertation",
}
RECORD = "https://dblp.org/rec/"
# Titles in one query. The service asks for ten seconds between queries.
BATCH = 40


def words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


class DBLP(Provider):
    id = "dblp"
    name = "DBLP"
    description = "Computer science bibliography: conference papers without a DOI (NeurIPS, ICLR, USENIX), journals and preprints. Plain queries require every word of the title, newest first. Paced at one request per ten seconds."
    documentation = "https://sparql.dblp.org/"
    kinds = ("dblp",)
    root = "https://sparql.dblp.org/sparql"

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self._titles: dict[str, list[Paper]] = {}

    async def _papers(self, chosen: str) -> list[Paper]:
        """Full records of the publications that the graph pattern binds to ?pub and ?title."""
        optional = "".join(f"OPTIONAL {{ ?pub dblp:{p} ?{v} }} " for p, v in OPTIONAL.items())
        query = (
            f"{PREFIXES} SELECT * WHERE {{ {chosen} ?pub dblp:title ?title . "
            f"?pub dblp:bibtexType ?type . {optional} OPTIONAL {{ ?pub dblp:hasSignature ?s . "
            "?s dblp:signatureOrdinal ?n . ?s dblp:signatureDblpName ?author } }"
        )
        data = await self.http.json(
            self.id,
            self.root,
            form={"query": query},
            headers={"Accept": "application/sparql-results+json"},
        )
        records: dict[str, dict[str, str]] = {}
        authors: dict[str, dict[int, str]] = {}
        for row in data["results"]["bindings"]:
            values = {key: cell["value"] for key, cell in row.items()}
            records.setdefault(values["pub"], values)
            if "author" in values:
                authors.setdefault(values["pub"], {})[int(values["n"])] = values["author"]
        return [
            self.parse(record, [name for _, name in sorted(authors.get(key, {}).items())])
            for key, record in records.items()
        ]

    def parse(self, data: dict[str, str], authors: list[str]) -> Paper:
        key = data["pub"].removeprefix(RECORD)
        volume = data.get("volume")
        preprint = re.fullmatch(r"abs/(.+)", volume or "")
        return self.paper(
            key,
            RECORD + key,
            identifiers={
                "dblp": key,
                "doi": data.get("doi"),
                "arxiv": preprint[1] if preprint else None,
            },
            title=re.sub(r"\.$", "", data["title"]),
            # DBLP numbers people who share a name: "Hai Zhao 0001".
            authors=[Author(name=re.sub(r"\s\d{4}$", "", name)) for name in authors],
            year=integer(data.get("year")),
            venue="arXiv" if preprint else clean(data.get("venue")),
            volume=None if preprint else volume,
            issue=data.get("issue"),
            pages=data.get("pages"),
            type="preprint" if preprint else TYPES.get(data["type"].rpartition("#")[2], "other"),
            url=data.get("url") or RECORD + key,
        )

    async def search(self, query: str, limit: int, offset: int) -> Page:
        terms = " ".join(words(query))
        if not terms:
            raise ProviderError(self.id, "invalid_query", "Use words of the title.")
        papers = await self._papers(
            f'{{ SELECT ?pub ?title WHERE {{ ?t ql:contains-entity ?title . ?t ql:contains-word "{terms}" . '
            "?pub dblp:title ?title . ?pub dblp:yearOfPublication ?y } "
            f"ORDER BY DESC(?y) ?pub LIMIT {limit} OFFSET {offset} }}"
        )
        papers.sort(key=lambda paper: (-(paper.year or 0), paper.id))
        return Page(papers, offset + limit if len(papers) == limit else None)

    def knows(self, title: str) -> bool:
        return fold(title) in self._titles

    async def by_title(self, titles: list[str]) -> list[Paper]:
        """Works with exactly these titles; every title of a call shares its queries."""
        wanted = {fold(t): t for t in titles if len(words(t)) > 1}
        missing = [t for key, t in wanted.items() if key not in self._titles]
        if len(self._titles) > 5000:
            self._titles.clear()
        for start in range(0, len(missing), BATCH):
            batch = missing[start : start + BATCH]
            found = await self._papers(
                "{ SELECT DISTINCT ?title WHERE { "
                + " UNION ".join(map(self._exact, batch))
                + " } }"
            )
            for title in batch:
                key = fold(title)
                self._titles[key] = [paper for paper in found if fold(paper.title) == key]
        return [
            paper.model_copy(deep=True) for key in wanted for paper in self._titles.get(key, [])
        ]

    @staticmethod
    def _exact(title: str) -> str:
        parts = words(title)
        gap = r"[^\\p{L}\\p{N}]*"
        return (
            '{ ?t ql:contains-entity ?title . ?t ql:contains-word "'
            + " ".join([w for w in parts if len(w) > 2] or parts)
            + f'" . FILTER REGEX(?title, "^{gap}{gap.join(parts)}{gap}$", "i") }}'
        )

    async def resolve(self, identifier: Identifier) -> Paper:
        papers = await self._papers(
            f"{{ VALUES ?pub {{ {json.dumps(RECORD + identifier.value)[1:-1].join('<>')} }} }}"
        )
        if not papers:
            raise ProviderError(self.id, "not_found", "Record was not found.")
        return papers[0]
