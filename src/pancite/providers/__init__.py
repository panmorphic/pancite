"""Built-in scholarly sources; all adapters use the shared HTTP policy."""

from typing import Literal

from ..config import Settings
from ..http import HTTP
from .academic import Arxiv, EuropePMC
from .base import Provider
from .commercial import Scopus, SearchAPI, SerpAPI, WebOfScience
from .dblp import DBLP
from .graphs import OpenAlex, SemanticScholar
from .open_metadata import Crossref, DataCite
from .opencitations import OpenCitations
from .patents import GooglePatents

# The provider IDs in the registry's order; a test keeps the two in step.
ProviderId = Literal[
    "crossref",
    "datacite",
    "europe_pmc",
    "arxiv",
    "dblp",
    "semantic_scholar",
    "opencitations",
    "google_patents",
    "openalex",
    "serpapi",
    "searchapi",
    "scopus",
    "wos",
]

PROVIDER_CLASSES: tuple[type[Provider], ...] = (
    Crossref,
    DataCite,
    EuropePMC,
    Arxiv,
    DBLP,
    SemanticScholar,
    OpenCitations,
    GooglePatents,
    OpenAlex,
    SerpAPI,
    SearchAPI,
    Scopus,
    WebOfScience,
)


def registry(http: HTTP, settings: Settings) -> dict[str, Provider]:
    return {provider.id: provider(http, settings) for provider in PROVIDER_CLASSES}
