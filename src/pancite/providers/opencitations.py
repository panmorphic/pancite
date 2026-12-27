"""OpenCitations: which works cite a DOI, as open data. Crossref describes the citing works."""

import re

from ..config import Settings
from ..http import HTTP, ProviderError
from ..identifiers import Identifier
from .base import Page, Provider
from .open_metadata import Crossref


class OpenCitations(Provider):
    id = "opencitations"
    name = "OpenCitations"
    description = "Open citation index of DOIs: the works that cite a work, newest first. Works cited many tens of thousands of times are too large for it."
    documentation = "https://opencitations.net/index/api/v2"
    kinds = ("doi",)
    capabilities = ("citations",)
    root = "https://api.opencitations.net/index/v2"

    def __init__(self, http: HTTP, settings: Settings):
        super().__init__(http, settings)
        self.crossref = Crossref(http, settings)

    async def graph(self, identifier: Identifier, direction: str, limit: int, offset: int) -> Page:
        if direction != "citations":
            return await super().graph(identifier, direction, limit, offset)
        data = await self.http.listing(
            self.id, f"{self.root}/citations/doi:{identifier.value}", {"sort": "desc(creation)"}
        )
        citing = [
            found[1].lower()
            for row in data
            if (found := re.search(r"\bdoi:(\S+)", str(row.get("citing"))))
        ]
        if not citing:
            raise ProviderError(self.id, "not_found", "No citing work is recorded.")
        page = citing[offset : offset + limit]
        papers = await self.crossref.described(page)
        return Page(papers, offset + limit if offset + limit < len(citing) else None)
