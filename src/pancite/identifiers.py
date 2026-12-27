"""Parse identifiers, never fetch arbitrary user-supplied URLs."""

import re
from dataclasses import dataclass
from urllib.parse import unquote, urlparse

DOI = re.compile(r"10\.\d{4,9}/[^\s<>\"]+", re.I)
# Publishers whose article addresses contain the DOI.
PUBLISHERS = (
    "dl.acm.org",
    "link.springer.com",
    "onlinelibrary.wiley.com",
    "journals.aps.org",
    "www.science.org",
    "www.pnas.org",
    "www.tandfonline.com",
    "journals.sagepub.com",
    "iopscience.iop.org",
    "pubs.acs.org",
    "www.biorxiv.org",
    "www.medrxiv.org",
)
ARXIV_DOI = re.compile(r"10\.48550/arxiv\.(.+)", re.I)
# Publication numbers of the offices a reference is likely to name: US10452538B2, EP1000000B1.
PATENT = re.compile(
    r"(?:US|EP|WO|CN|JP|KR|DE|GB|FR|CA|AU|IN|TW)(?:D|RE|PP)?\d{5,13}(?:[A-Z]\d?)?", re.I
)
ARXIV = re.compile(r"(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?", re.I)


@dataclass(frozen=True)
class Identifier:
    kind: str
    value: str

    @property
    def canonical(self) -> str:
        return f"{self.kind}:{self.value}"


def normalize_doi(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip()
    if value.startswith(("https://", "http://")) and urlparse(value).hostname in {
        "doi.org",
        "dx.doi.org",
    }:
        url = urlparse(value)
        value = (url.path + (f";{url.params}" if url.params else "")).lstrip("/")
    value = re.sub(r"^doi:\s*", "", unquote(value), flags=re.I)
    # Wiley's older DOIs contain "<" and ">", which end a DOI only inside running text.
    match = re.fullmatch(r"10\.\d{4,9}/\S+>\S+", value) or DOI.search(value)
    if not match:
        return None
    doi = match.group().rstrip(".,;")
    # Strip citation delimiters without damaging balanced DOI suffix parentheses.
    while doi.endswith(")") and doi.count(")") > doi.count("("):
        doi = doi[:-1]
    doi = doi.rstrip("}]")
    return doi.lower()


def parse_identifier(text: str) -> Identifier | None:
    text = unquote(text.strip())
    if not text or len(text) > 2000:
        return None
    doi = normalize_doi(text)
    if doi and (
        text.lower().startswith(
            ("10.", "doi:", "https://doi.org/", "http://doi.org/", "https://dx.doi.org/")
        )
    ):
        # arXiv's own DOIs name the same record as the arXiv ID.
        if preprint := ARXIV_DOI.fullmatch(doi):
            return parse_identifier("arxiv:" + preprint[1])
        return Identifier("doi", doi)
    candidate = re.sub(r"^arxiv:\s*", "", text, flags=re.I)
    if text.startswith(("https://", "http://")):
        url = urlparse(text)
        host = (url.hostname or "").lower()
        if host in {"arxiv.org", "www.arxiv.org", "export.arxiv.org"}:
            candidate = re.sub(r"^/(abs|pdf)/", "", url.path).removesuffix(".pdf")
        elif host == "pubmed.ncbi.nlm.nih.gov":
            candidate = "pmid:" + url.path.strip("/")
        elif host == "pmc.ncbi.nlm.nih.gov":
            candidate = url.path.strip("/").removeprefix("articles/")
        elif host in {"openalex.org", "api.openalex.org"}:
            candidate = url.path.strip("/")
        elif host.endswith(PUBLISHERS) and (found := DOI.search(url.path)):
            doi = re.sub(r"(?:/(?:full|abstract|pdf|epdf|html|meta))?(?:\.pdf)?$", "", found[0])
            return Identifier("doi", doi.lower())
        elif host == "patents.google.com":
            return parse_patent(url.path.removeprefix("/patent/").split("/")[0])
    if patent := parse_patent(text):
        return patent
    if ARXIV.fullmatch(candidate):
        return Identifier("arxiv", re.sub(r"v\d+$", "", candidate, flags=re.I))
    patterns = {
        "pmid": r"pmid:\s*(\d+)",
        "pmcid": r"(?:pmcid:)?(PMC\d+)",
        "openalex": r"(?:openalex:)?(W\d+)",
        "semantic_scholar": r"(?:s2:|semantic_scholar:)([a-f0-9]{40}|CorpusId:\d+)",
        "scholar": r"scholar:(\d+)",
        "scopus": r"scopus:(?:SCOPUS_ID:)?(\d+)",
        "dblp": r"(?:dblp:|https://dblp\.org/rec/)((?:conf|journals|books|phd|series|reference|tr)/[\w./-]+)",
        "wos": r"(?:wos:)([a-z0-9]+)",
        "europe_pmc": r"europe_pmc:([A-Z]+:[A-Za-z0-9.-]+)",
    }
    for kind, pattern in patterns.items():
        if match := re.fullmatch(pattern, candidate, re.I):
            value = match[1]
            if kind in {"pmcid", "openalex"}:
                value = value.upper()
            return Identifier(kind, value)
    return None


def parse_patent(text: str, inside: bool = False) -> Identifier | None:
    """A patent number as offices and authors write it: "U.S. Patent No. 10,452,538 B2"."""
    if inside:
        found = re.search(
            r"(?:\bU\.?\s?S\.?\s+(?:Patent|Pat\.?)[^\d]{0,24}|\b(?:US|EP|WO)\s?)"
            r"\d[\d,/ ]{4,14}\d(?:\s?[A-Z]\d?\b)?",
            text,
        )
        return parse_patent(found[0]) if found else None
    text = re.sub(
        r"^patent:|\b(?:patents?|pat|no|number|application|appl|publication|pub)\b",
        " ",
        text.strip(),
        flags=re.I,
    )
    number = re.sub(r"[\s.,/-]", "", text)
    return Identifier("patent", number.upper()) if PATENT.fullmatch(number) else None


def find_identifier(text: str) -> Identifier | None:
    """An arXiv or PubMed ID named inside prose, such as "arXiv preprint arXiv:1706.03762"."""
    if found := re.search(rf"\barxiv[:\s/]+(?:abs/|pdf/)?({ARXIV.pattern})", text, re.I):
        return parse_identifier("arxiv:" + found[1])
    if found := re.search(r"\bPMID:?\s*(\d+)", text, re.I):
        return Identifier("pmid", found[1])
    return None


def title_key(title: str) -> str:
    return " ".join(re.findall(r"\w+", title.casefold()))
