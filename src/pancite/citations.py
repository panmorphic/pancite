"""Deterministic exports from observed metadata. No model-generated facts."""

import hashlib
import json
import re
import unicodedata
from typing import Any, Literal

import bibtexparser
from bibtexparser.bwriter import BibTexWriter

from .models import Author, CitationResult, EnhancementResult, Paper
from .references import DAMAGED, parse_bibtex

CitationFormat = Literal["bibtex", "ris", "csl-json"]
# Source type names, without hyphens or spaces: BibTeX entry, CSL type, RIS type.
TYPES = {
    name: kinds
    for names, kinds in {
        "journalarticle article": ("article", "article-journal", "JOUR"),
        "proceedingsarticle conferencepaper paperconference": (
            "inproceedings",
            "paper-conference",
            "CPAPER",
        ),
        "book monograph editedbook referencebook": ("book", "book", "BOOK"),
        "bookchapter booksection bookpart referenceentry": ("incollection", "chapter", "CHAP"),
        "proceedings conferenceproceeding": ("proceedings", "book", "CONF"),
        "report reportcomponent standard": ("techreport", "report", "RPRT"),
        "dissertation": ("phdthesis", "thesis", "THES"),
        "dataset": ("misc", "dataset", "DATA"),
        "software": ("misc", "software", "COMP"),
        "patent": ("patent", "patent", "PAT"),
    }.items()
    for name in names.split()
}


def kinds(paper: Paper) -> tuple[str, str, str]:
    return TYPES.get(re.sub(r"[-_ ]", "", paper.type.lower()), ("misc", "article", "GEN"))


def warnings(paper: Paper) -> list[str]:
    result = list(paper.warnings)
    listed = paper.authors + paper.editors
    if not paper.authors and paper.editors:
        result.append("The source lists editors and no authors.")
    elif not paper.authors:
        result.append("The source did not supply authors; none were invented.")
    elif not paper.authors_complete:
        result.append("The source author list may be incomplete; verify it before publication.")
    if any(not a.family and not a.organization for a in paper.authors):
        result.append("The source gives undivided author names; check how family names are read.")
    if any(DAMAGED in text for text in (paper.title, paper.venue or "", *(a.name for a in listed))):
        result.append(
            "The source record has destroyed letters (�); restore them from the work itself."
        )
    if paper.year is None:
        result.append("The source did not supply a publication year.")
    result += [
        notice.type.replace("_", " ").capitalize()
        + (f" {notice.identifier}" if notice.identifier else "")
        + (f", {notice.date}" if notice.date else "")
        + f" (reported by {notice.source})."
        for notice in paper.notices
    ]
    if paper.is_retracted:
        result.insert(
            0, "RETRACTED: a source marks this work as retracted; do not cite it as valid."
        )
    return list(dict.fromkeys(result))


def names(people: list[Author]) -> str:
    """BibTeX name list. Organizations are braced; a person whose name the source does not divide
    is written as is, which leaves the division to BibTeX and claims nothing."""
    listed = []
    for person in people:
        family = tex(person.family or person.name)
        if (
            person.organization
            or person.family
            and not person.given
            or re.search(r",|\sand\s", family)
        ):
            family = "{" + family + "}"
        parts = [family, tex(person.suffix or ""), tex(person.given or "")]
        listed.append(", ".join(filter(None, parts)))
    return " and ".join(listed)


def citation_key(paper: Paper) -> str:
    lead = next(iter(paper.authors or paper.editors), None)
    author = (lead.family or lead.name.split()[-1]) if lead and lead.name.split() else "anon"
    word = paper.title.split()[0] if paper.title.split() else "work"
    raw = f"{author}{paper.year or 'nd'}{word}"
    key = re.sub(
        r"[^a-zA-Z0-9]", "", unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode()
    ).lower()
    return (key or "work") + hashlib.sha256(paper.id.encode()).hexdigest()[:6]


def tex(value: str) -> str:
    escapes = {
        "\\": r"\textbackslash{}",
        "{": r"\{",
        "}": r"\}",
        "&": r"\&",
        "%": r"\%",
        "_": r"\_",
        "#": r"\#",
        "$": r"\$",
        "~": r"\textasciitilde{}",
        "^": r"\textasciicircum{}",
    }
    return "".join(escapes.get(c, c) for c in " ".join(value.split()))


def bibtex(paper: Paper, key: str | None = None) -> str:
    entry_type = kinds(paper)[0]
    fields: dict[str, str] = {"title": "{" + tex(paper.title) + "}"}
    if paper.authors:
        fields["author"] = names(paper.authors) + ("" if paper.authors_complete else " and others")
    if paper.editors:
        # Styles print editors for books only; an RFC names its editors where a paper has authors.
        whole = entry_type in {"book", "incollection", "inproceedings", "proceedings"}
        fields["editor" if whole or paper.authors else "author"] = names(paper.editors)
    if paper.year is not None:
        fields["year"] = str(paper.year)
    venue = {"article": "journal", "inproceedings": "booktitle", "incollection": "booktitle"}
    publisher = {"techreport": "institution", "phdthesis": "school", "patent": "holder"}
    series = {"book": "series", "proceedings": "series", "techreport": "series"}
    for name, value in {
        venue.get(entry_type) or series.get(entry_type, "howpublished"): paper.venue,
        publisher.get(entry_type, "publisher"): paper.publisher,
        "series": paper.series,
        "address": paper.place,
        "edition": paper.edition if paper.edition != "1" else None,
        "volume": paper.volume,
        "number": paper.identifiers.get("patent") or paper.issue,
        "pages": re.sub(r"(?<=\w)-(?=\w)", "--", paper.pages or ""),
        "version": paper.version,
        "isbn": paper.isbn,
    }.items():
        if value:
            fields.setdefault(name, tex(value))
    if paper.is_retracted and "retracted" not in paper.title.lower():
        fields["note"] = "Retracted"
    if paper.type == "standard":
        fields["type"] = "Standard"
    if arxiv := paper.identifiers.get("arxiv"):
        fields.update(eprint=arxiv, archivePrefix="arXiv")
    # Styles print these verbatim or hand them to \\url, so an escape would break the link.
    for name, value in {"doi": paper.identifiers.get("doi"), "url": paper.url}.items():
        if value:
            fields[name] = re.sub(
                r"[{}\\\s]", lambda c: "".join(f"%{b:02X}" for b in c[0].encode()), value
            )
    body = ",\n".join(f"  {name} = {{{value}}}" for name, value in fields.items())
    return f"@{entry_type}{{{key or citation_key(paper)},\n{body}\n}}"


def csl(paper: Paper) -> dict[str, Any]:
    result: dict[str, Any] = {
        "id": citation_key(paper),
        "type": kinds(paper)[1],
        "title": paper.title,
    }
    for role, people in (("author", paper.authors), ("editor", paper.editors)):
        if people:
            result[role] = [
                {k: v for k in ("family", "given", "suffix") if (v := getattr(a, k))}
                if a.family and a.given
                else {"literal": a.name}
                for a in people
            ]
    if paper.year:
        date = [int(part) for part in (paper.publication_date or "").split("-") if part.isdigit()]
        result["issued"] = {"date-parts": [date if date[:1] == [paper.year] else [paper.year]]}
    for key, value in {
        "container-title": paper.venue,
        "publisher": paper.publisher,
        "collection-title": paper.series,
        "publisher-place": paper.place,
        "edition": paper.edition,
        "version": paper.version,
        "volume": paper.volume,
        "issue": paper.issue,
        "page": paper.pages,
        "number": paper.identifiers.get("patent"),
        "ISBN": paper.isbn,
        "ISSN": paper.issn,
        "PMID": paper.identifiers.get("pmid"),
        "PMCID": paper.identifiers.get("pmcid"),
        "DOI": paper.identifiers.get("doi"),
        "URL": paper.url,
        "abstract": paper.abstract,
    }.items():
        if value:
            result[key] = value
    return result


def ris(paper: Paper) -> str:
    kind = kinds(paper)[2]
    fields = [("TY", kind), ("ID", citation_key(paper)), ("TI", paper.title)]
    for tag, people in (("AU", paper.authors), ("ED", paper.editors)):
        fields += [
            (tag, ", ".join(filter(None, [a.family, a.given, a.suffix])) if a.family else a.name)
            for a in people
        ]
    first, _, last = (paper.pages or "").partition("-")
    fields += [
        (key, value)
        for key, value in {
            "PY": str(paper.year or ""),
            "JO" if kind == "JOUR" else "T2": paper.venue,
            "PB": paper.publisher,
            "T3": paper.series,
            "CY": paper.place,
            "ET": paper.edition or paper.version,
            "VL": paper.volume,
            "IS": paper.identifiers.get("patent") or paper.issue,
            "SP": first,
            "EP": last,
            "SN": paper.isbn or paper.issn,
            "DO": paper.identifiers.get("doi"),
            "UR": paper.url,
            "AB": paper.abstract,
        }.items()
        if value
    ]
    # One metadata field per line; embedded newlines cannot inject RIS records.
    return "\n".join(f"{key}  - {' '.join(value.split())}" for key, value in fields) + "\nER  -\n"


def format_citation(paper: Paper, format: CitationFormat = "bibtex") -> CitationResult:
    if not paper.title.strip() or paper.title == "[Title unavailable]":
        raise ValueError("Cannot export a citation without a source-supplied title.")
    if format == "bibtex":
        citation = bibtex(paper)
    elif format == "ris":
        citation = ris(paper)
    elif format == "csl-json":
        citation = json.dumps(csl(paper), ensure_ascii=False, indent=2)
    else:
        raise ValueError("format must be bibtex, ris, or csl-json.")
    return CitationResult(format=format, citation=citation, paper=paper, warnings=warnings(paper))


def enhance(text: str, template: str = "default") -> EnhancementResult:
    if template not in {"default", "compact"}:
        raise ValueError(
            "Supported templates: default, compact. Use a CSL processor for journal styles; free-form AI enrichment is no longer applied to bibliographic facts."
        )
    database = parse_bibtex(text)
    writer = BibTexWriter()
    writer.indent = "  "
    writer.order_entries_by = None
    if template == "compact":
        writer.entry_separator = ""
    return EnhancementResult(
        bibtex=bibtexparser.dumps(database, writer=writer).strip(),
        warnings=[
            "Formatting normalized only. Metadata was preserved, not verified or inferred; use verify-citation to check it against sources."
        ],
    )
