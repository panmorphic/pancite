"""What a reference claims, and where that disagrees with a source record.

BibTeX, RIS, CSL-JSON and formatted text all become a Reference. compare() then marks each claimed
field match, differs or unknown; unknown is the honest answer when the record lacks the field or
the two spellings cannot be told apart.
"""

import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Literal

import bibtexparser
from bibtexparser.bparser import BibTexParser
from bibtexparser.customization import splitname
from bibtexparser.latexenc import latex_to_unicode

from .identifiers import DOI, find_identifier, normalize_doi, parse_identifier, parse_patent
from .models import Author, Difference, Paper

State = Literal["match", "differs", "unknown"]
MAX_ENTRIES = 300
DAMAGED = "\ufffd"
PREPRINTS = frozenset({"preprint", "posted-content"})
# Journal names come with and without these: PNAS of the United States of America.
# Letters that are not a plain letter with an accent.
LETTERS = str.maketrans(
    {"æ": "ae", "œ": "oe", "ø": "o", "ł": "l", "đ": "d", "ð": "d", "þ": "th", "ı": "i"}
)
STOPWORDS = frozenset(
    "a america an and at de der des die et for in la le of on states the to und united usa with".split()
)
SOCIETIES = frozenset(
    "aaas acm acs aip aps biomed bmc bmj ieee ifip iop jama plos rsc siam spie usa usenix".split()
)
VENUE_FILLER = STOPWORDS | frozenset(
    "acm annual conf conference ieee int international intl meeting proc proceedings symposium "
    "usenix workshop".split()
)


@dataclass
class Reference:
    key: str | None = None
    identifier: str | None = None
    title: str | None = None
    authors: list[Author] = field(default_factory=list)
    truncated: bool = False
    year: int | None = None
    venue: str | None = None
    volume: str | None = None
    issue: str | None = None
    pages: str | None = None
    url: str | None = None
    web: bool = False
    # A formatted reference: fields are looked for inside it instead of being compared.
    text: str | None = None
    # Set when the entry could not be read, or states an identifier that is not one.
    problem: str | None = None
    bad_identifier: str | None = None


# --- reading -------------------------------------------------------------------------------------


def bibtex_text(value: str) -> str:
    """Decode literal escapes and common LaTeX accents for source comparisons."""
    value = (
        value.replace(r"\textbackslash{}", "\\")
        .replace(r"\textasciitilde{}", "~")
        .replace(r"\textasciicircum{}", "^")
    )
    value = re.sub(r"\\([{}&%_#$])", r"\1", value)
    return " ".join(latex_to_unicode(value).replace("~", " ").split())


def parse_bibtex(text: str) -> Any:
    if len(text) > 100_000:
        raise ValueError("BibTeX input exceeds 100,000 characters.")
    parser = BibTexParser(common_strings=True)
    parser.ignore_nonstandard_types = False
    try:
        database = bibtexparser.loads(text, parser=parser)
    except Exception:
        raise ValueError("Invalid BibTeX. Check braces, quotes, and string definitions.") from None
    if not database.entries or database.comments:
        raise ValueError("Expected complete BibTeX entries without unparsed text.")
    keys = [entry["ID"] for entry in database.entries]
    if len(set(keys)) != len(keys):
        raise ValueError("Duplicate BibTeX citation keys; assign unique keys before normalizing.")
    return database


def _blocks(text: str) -> list[tuple[str, str]]:
    """(type, source) of each @block, by brace matching: one broken entry must not hide the next."""
    starts = [m for m in re.finditer(r"^[ \t]*@(\w+)\s*[{(]", text, re.M)]
    blocks = []
    for i, start in enumerate(starts):
        end = starts[i + 1].start() if i + 1 < len(starts) else len(text)
        depth = 0
        for position in range(start.start(), end):
            if text[position - 1 : position] == "\\":
                continue
            depth += {"{": 1, "(": 0, "}": -1}.get(text[position], 0)
            if depth == 0 and text[position] == "}":
                end = position + 1
                break
        blocks.append((start[1].lower(), text[start.start() : end].strip()))
    return blocks


def _people(value: str) -> tuple[list[Author], bool]:
    """Authors of a BibTeX name list, and whether it ends in "and others"."""
    names, depth, start = [], 0, 0
    for match in re.finditer(r"[{}]|\s+and\s+", value + " and "):
        if match[0] in "{}":
            depth += 1 if match[0] == "{" else -1
        elif depth == 0:
            names.append(value[start : match.start()].strip())
            start = match.end()
    truncated = bool(names) and bibtex_text(names[-1]).casefold() in {"others", "et al.", "et al"}
    people = []
    for name in names[:-1] if truncated else names:
        if not name:
            continue
        if re.fullmatch(r"\{.*\}", name):
            people.append(Author(name=bibtex_text(name), organization=True))
            continue
        try:
            parts = splitname(name, strict_mode=False)
        except Exception:
            people.append(Author(name=bibtex_text(name)))
            continue
        family = bibtex_text(" ".join(parts["von"] + parts["last"]))
        given = bibtex_text(" ".join(parts["first"])) or None
        people.append(Author(name=f"{given or ''} {family}".strip(), family=family, given=given))
    return people, truncated


def _year(*values: Any) -> int | None:
    for value in values:
        if match := re.search(r"\b(1[4-9]\d\d|20\d\d|21\d\d)\b", str(value or "")):
            return int(match[1])
    return None


def _from_bibtex(entry: dict[str, str]) -> Reference:
    get = {k.lower(): v for k, v in entry.items()}
    plain = {k: bibtex_text(v) for k, v in get.items() if k not in {"author", "editor"}}
    people, truncated = _people(get.get("author") or get.get("editor") or "")
    prose = " ".join(plain.get(k, "") for k in ("journal", "note", "howpublished", "volume"))
    identifier = parse_identifier(plain.get("doi", ""))
    if identifier is None and plain.get("doi"):
        identifier = parse_identifier(normalize_doi(plain["doi"]) or "")
    for kind in ("eprint", "pmid", "pmcid"):
        if identifier is None and (value := plain.get(kind)):
            prefix = {"eprint": "arxiv:", "pmid": "pmid:"}.get(kind, "")
            identifier = parse_identifier(value) or parse_identifier(prefix + value)
    if identifier is None and (get["entrytype"] == "patent" or "patent" in prose.casefold()):
        office = " ".join(plain.get(k, "") for k in ("nationality", "type", "location"))
        office = "US" if re.search(r"\bU\.?S\.?|united states|patentus", office, re.I) else ""
        identifier = parse_patent(office + plain.get("number", "")) or parse_patent(
            plain.get("number", "") or prose
        )
    if identifier is None:
        identifier = parse_identifier(plain.get("url", "")) or find_identifier(prose)
    return Reference(
        key=get["id"],
        identifier=identifier.canonical if identifier else None,
        bad_identifier=plain.get("doi") if identifier is None else None,
        title=plain.get("title"),
        authors=people,
        truncated=truncated,
        year=_year(plain.get("year"), plain.get("date")),
        venue=plain.get("journal") or plain.get("journaltitle") or plain.get("booktitle"),
        volume=plain.get("volume"),
        # In a report or patent, number is the document's own number.
        issue=plain.get("number") if get["entrytype"] == "article" else None,
        pages=plain.get("pages"),
        url=plain.get("url"),
        web=get["entrytype"] in {"online", "www", "electronic", "webpage"},
    )


def _bibtex(text: str) -> list[Reference]:
    blocks = [b for b in _blocks(text) if b[0] not in {"comment", "preamble"}]
    strings = "\n".join(source for kind, source in blocks if kind == "string")
    entries: list[dict[str, str] | Reference] = []
    for kind, source in blocks:
        if kind == "string":
            continue
        found = re.match(r"@\w+\s*[{(]\s*([^,\s}]*)", source)
        key = found[1] if found else ""
        try:
            database = parse_bibtex(strings + "\n" + source)
            entries.append(database.entries[0])
        except ValueError:
            entries.append(
                Reference(
                    key=key, problem="Invalid BibTeX: check braces, commas and @string names."
                )
            )
    parents = {e["ID"]: e for e in entries if isinstance(e, dict)}
    result = []
    for entry in entries:
        if isinstance(entry, Reference):
            result.append(entry)
            continue
        if parent := parents.get(entry.get("crossref", "")):
            inherited = {k: v for k, v in parent.items() if k not in {"title", "doi", "url"}}
            entry = {"booktitle": parent.get("title", ""), **inherited, **entry}
        result.append(_from_bibtex(entry))
    return result


def _ris(text: str) -> list[Reference]:
    result: list[Reference] = []
    tags: dict[str, list[str]] = {}
    for line in text.splitlines():
        found = re.match(r"([A-Z][A-Z0-9])  -(?: (.*))?$", line.rstrip())
        if not found:
            continue
        tag, value = found[1], (found[2] or "").strip()
        if tag == "TY":
            tags = {"TY": [value]}
        elif tag == "ER":
            result.append(_from_tags(tags))
        elif value:
            tags.setdefault(tag, []).append(value)
    return result


def _from_tags(tags: dict[str, list[str]]) -> Reference:
    def one(*names: str) -> str | None:
        return next((tags[n][0] for n in names if n in tags), None)

    people = []
    for name in tags.get("AU") or tags.get("A1") or []:
        family, _, given = (part.strip() for part in name.partition(","))
        people.append(
            Author(name=f"{given} {family}", family=family, given=given)
            if given
            else Author(name=name)
        )
    first, last = one("SP"), one("EP")
    identifier = parse_identifier(one("DO") or "") or parse_identifier(one("UR") or "")
    return Reference(
        key=one("ID"),
        identifier=identifier.canonical if identifier else None,
        bad_identifier=one("DO") if identifier is None else None,
        title=one("TI", "T1"),
        authors=people,
        year=_year(one("PY", "Y1", "DA")),
        venue=one("JO", "JF", "T2", "JA", "BT"),
        volume=one("VL"),
        issue=one("IS"),
        pages=f"{first}-{last}" if first and last else first,
        url=one("UR"),
        web=one("TY") in {"ELEC", "WEB", "BLOG"},
    )


def _csl(text: str) -> list[Reference]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise ValueError("The file is not valid JSON.") from None
    items = data if isinstance(data, list) else [data]
    if not all(isinstance(item, dict) for item in items):
        raise ValueError("CSL-JSON must be an item or a list of items.")
    result = []
    for item in items:
        value = {k: str(v).strip() for k, v in item.items() if isinstance(v, str | int | float)}
        people = []
        listed = item.get("author") or item.get("editor")
        for person in listed if isinstance(listed, list) else []:
            part = person if isinstance(person, dict) else {}
            part = {k: v for k, v in part.items() if isinstance(v, str)}
            family = " ".join(filter(None, map(part.get, ("non-dropping-particle", "family"))))
            name = part.get("literal") or f"{part.get('given', '')} {family}".strip()
            if name:
                people.append(Author(name=name, family=family or None, given=part.get("given")))
        identifier = parse_identifier(value.get("DOI", "")) or parse_identifier(
            f"pmid:{value.get('PMID', '')}"
        )
        identifier = identifier or parse_identifier(value.get("URL", ""))
        if identifier is None and value.get("type") == "patent":
            identifier = parse_patent(value.get("number", ""))
        result.append(
            Reference(
                key=value.get("id"),
                identifier=identifier.canonical if identifier else None,
                bad_identifier=value.get("DOI") if identifier is None else None,
                title=value.get("title"),
                authors=people,
                year=_year(json.dumps(item.get("issued"))),
                venue=value.get("container-title"),
                volume=value.get("volume"),
                issue=value.get("issue"),
                pages=value.get("page"),
                url=value.get("URL"),
                web=value.get("type") in {"webpage", "post", "post-weblog"},
            )
        )
    return result


def guess_title(text: str) -> str:
    """The likeliest title inside a formatted reference, only to search with, never to judge."""
    if quoted := re.search(r"[\"“”‘]([^\"“”]{8,}?)[,.]?[\"“”’]", text):
        return quoted[1]
    text = re.sub(r"https?://\S+|\bdoi:\S+", "", text)
    parts = re.split(r"(?<=\w)[.?!]\s+(?=[A-Z\d])|\(\d{4}\w?\)[.,:]?\s*", text)
    small = re.compile(r"\b(?!and\b|et\b|al\b|in\b)[a-z]{2,}\b")
    return max(parts, key=lambda part: len(small.findall(part))).strip(" .")


def _formatted(text: str) -> list[Reference]:
    """One reference per blank-line-separated block or numbered line, else one per line."""
    text = text.strip()
    parts = re.split(r"\n\s*\n", text)
    if len(parts) == 1:
        numbered = re.split(r"\n(?=\s*(?:\[\d+\]|\d+[.)])\s)", text)
        parts = numbered if len(numbered) > 1 else text.splitlines()
    result = []
    for number, part in enumerate(filter(None, (" ".join(p.split()) for p in parts)), 1):
        label = re.match(r"\[(\w+)\]\s*|(\d+)[.)]\s+", part)
        body = part[label.end() :] if label else part
        identifier = parse_identifier(body)
        whole = identifier is not None
        if identifier is None and (doi := DOI.search(body)):
            identifier = parse_identifier(normalize_doi(doi[0]) or "")
        identifier = identifier or find_identifier(body) or parse_patent(body, inside=True)
        result.append(
            Reference(
                key=(label[1] or label[2]) if label else str(number),
                identifier=identifier.canonical if identifier else None,
                text=None if whole else body,
                url=found[0] if (found := re.search(r"https?://\S+", body)) else None,
            )
        )
    return result


def read_references(format: str, text: str) -> list[Reference]:
    """Every reference in a bibliography, in order. Raises ValueError when there is none."""
    if format == "text":
        format = "bibtex" if re.search(r"^\s*@\w+\s*[{(]", text, re.M) else "text"
        format = "ris" if re.match(r"\s*TY  -", text) else format
        format = "csl-json" if re.match(r"\s*[\[{]\s*[{\"]", text) else format
    readers = {"bibtex": _bibtex, "ris": _ris, "csl-json": _csl, "text": _formatted}
    if format not in readers:
        raise ValueError(f"Unsupported file format: {format}.")
    found = readers[format](text)
    if not found:
        raise ValueError(f"No {format} reference was found.")
    if len(found) > MAX_ENTRIES:
        raise ValueError(f"{len(found)} references; check at most {MAX_ENTRIES} per call.")
    return found


# --- comparing -----------------------------------------------------------------------------------


def fold(value: str) -> str:
    """Letters and digits only, without case, accents, markup or the spelling of Greek letters."""
    value = re.sub(r"<[^>]+>", "", value).replace("&", " and ")
    result = []
    for char in unicodedata.normalize("NFKD", value).casefold().translate(LETTERS):
        if "\u0370" <= char <= "\u03ff":
            char = unicodedata.name(char, "").rpartition(" ")[2].casefold()
        if char.isalnum():
            result.append(char)
    return "".join(result)


def _words(value: str) -> list[str]:
    return [w for w in (fold(w) for w in re.split(r"[\s\-–—/,.:;()]+", value)) if w]


def _segments(title: str) -> list[str]:
    """The title's own parts, joined from the front and from the back: section labels and
    subtitles come and go between sources."""
    parts = re.split(r"(?<=[:.?!])\s+|\s+[–—-]\s+", title)
    joined = [" ".join(parts[:i]) for i in range(1, len(parts))]
    joined += [" ".join(parts[i:]) for i in range(1, len(parts))]
    return [part for part in joined if len(_words(part)) >= 3]


def same_title(left: str, right: str) -> bool:
    left, right = (re.sub(r"^\W*retracted( article)?\W+", "", t, flags=re.I) for t in (left, right))
    a, b = fold(left), fold(right)
    return a == b or b in map(fold, _segments(left)) or a in map(fold, _segments(right))


def _name(value: str) -> str:
    return re.sub(r"(?<=[aou])e", "", fold(value))  # Müller, Mueller and Muller are one name.


def _same_person(a: Author, b: Author) -> bool:
    left, right = _name(a.family or a.name), _name(b.family or b.name)
    for one, other in ((a, b), (b, a)):
        # A name in another order or without its parts marked: "Cohen Jon" for Jon Cohen.
        words = [_name(w) for w in _words(other.name)]
        family = [_name(w) for w in _words(one.family or one.name)]
        if (not one.given or not other.given) and set(family) <= set(words):
            rest = [w for w in words if w not in family]
            initial = _name(one.given or "")[:1]
            return not initial or not rest or any(w.startswith(initial) for w in rest)
        if sorted(family + [_name(w) for w in _words(one.given or "")]) == sorted(words):
            return True
    if a.given and b.given and left == _name(b.given) and _name(a.given)[:1] == right[:1]:
        return True  # The source has family and given name swapped.
    halves = [{_name(w) for w in _words(x.family or x.name)} for x in (a, b)]
    if min(len(left), len(right)) < 2 or not (
        left.endswith(right)
        or right.endswith(left)
        or halves[0] <= halves[1]
        or halves[1] <= halves[0]
    ):
        return False  # Double surnames may be given by one half.
    first, second = _name(a.given or ""), _name(b.given or "")
    return not first or not second or first[0] == second[0]


def _listed(people: list[Author]) -> str:
    return "; ".join(a.name for a in people[:10]) + (" …" if len(people) > 10 else "")


def _authors(ref: Reference, paper: Paper) -> tuple[State, Difference | None]:
    source = paper.authors or paper.editors
    if not source:
        return "unknown", None
    # A consortium beside named authors is listed by some sources and not by others.
    source = [a for a in source if not a.organization] or source
    claimed = [a for a in ref.authors if not a.organization] or ref.authors
    left, extra = list(source), []
    for person in claimed:
        found = next((s for s in left if _same_person(person, s)), None)
        if found is None:
            extra.append(person)
        else:
            left.remove(found)
    complete = paper.authors_complete or not paper.authors
    if not complete and len(claimed) - len(extra) >= len(source):
        return "unknown", None
    ordered = all(_same_person(a, b) for a, b in zip(claimed, source, strict=False))
    if not extra and ordered and (ref.truncated or not left):
        return "match", None
    detail = []
    if extra:
        detail.append("not in the source: " + _listed(extra))
    if left and not ref.truncated:
        detail.append("missing: " + _listed(left))
    if not detail:
        detail.append("order differs")
    return "differs", Difference(
        field="authors",
        claimed=f"{_listed(claimed)} ({', '.join(detail)})",
        source=_listed(source),
    )


def _abbreviates(short: list[str], long: list[str]) -> bool:
    """Every word of short shortens the word of long in the same place: Proc Natl Acad Sci."""

    def shortens(a: str, b: str) -> bool:
        letters = iter(b)
        return a[0] == b[0] and all(char in letters for char in a)

    if len(short) == len(long) == 1:
        return long[0].startswith(short[0])  # Neurology is not Neuroradiology.
    if len(short) == len(long):
        return all(map(shortens, short, long))
    # Long names lose words too: Proc Math Phys Eng Sci. The last word must still be the last, for
    # Int J Environ Res is not the International Journal of Environmental Research and Public Health.
    rest = iter(long[:-1])
    return (
        4 <= len(short) < len(long)
        and shortens(short[-1], long[-1])
        and all(any(shortens(a, b) for b in rest) for a in short[:-1])
    )


def _spells(letters: str, words: list[str], used: int = 0) -> bool:
    """letters are the starts of two or more of the words, in order: NeurIPS, CVPR, TPDS."""
    return (not letters and used > 1) or any(
        letters[:n] == word[:n] and _spells(letters[n:], words[i + 1 :], used + 1)
        for i, word in enumerate(words)
        for n in range(1, min(len(word), len(letters)) + 1)
    )


def _acronyms(name: str) -> set[str]:
    """Words written as acronyms, without the societies and families that many venues share."""
    if name.isupper() and len(set(_words(name)) - SOCIETIES) > 1:
        return set()  # A name in capitals throughout.
    return {fold(w) for w in re.findall(r"\b\w*[A-Z]\w*[A-Z]\w*", name)} - (
        SOCIETIES if len(_words(name)) > 1 else set()
    )


def _venue(claimed: str, paper: Paper) -> State:
    names = [n for n in (paper.venue, *paper.venue_aliases) if n]
    if paper.type in PREPRINTS:
        archive = any(fold(n) in fold(claimed) for n in [*names, "arxiv", "corr"])
        return "match" if archive else "unknown"
    if not names:
        return "unknown"

    def head(name: str) -> list[str]:
        name = re.split(r"\s*[:;(\[]|\s+[=–—-]\s+", name)[0] or name
        name = re.sub(r"\bU\.?\s?S\.?\s?A\b|\b[dl]['’]", "", name)
        return [w for w in _words(name) if w not in STOPWORDS]

    mine = head(claimed)
    whole = [w for w in _words(claimed) if w != "series"]
    for name in names:
        theirs = head(name)
        if not mine or not theirs or "".join(mine) == "".join(theirs):
            return "match"
        full = [w for w in _words(name) if w != "series"]
        pairs = ((mine, theirs), (theirs, mine), (whole, full), (full, whole))
        if any(_abbreviates(*pair) for pair in pairs):
            return "match"
        if _acronyms(claimed) & _acronyms(name):
            return "match"
        if any(_spells(a, _words(name)) for a in _acronyms(claimed) if len(whole) <= 3):
            return "match"
        if any(_spells(a, whole) for a in _acronyms(name) if len(_words(name)) <= 3):
            return "match"
    if "proceedings" not in paper.type and "conference" not in paper.type:
        if paper.type not in {"book-chapter", "other"}:
            return "differs"
    mine_set = {w for w in whole if w not in VENUE_FILLER and not re.match(r"\d", w)}
    their_set = {
        w for n in names for w in _words(n) if w not in VENUE_FILLER and not re.match(r"\d", w)
    }
    if len(mine_set) < 2 or not their_set:
        return "unknown"
    return "match" if len(mine_set & their_set) * 2 >= len(mine_set) else "differs"


def _number(claimed: str, source: str, paper: Paper) -> State:
    """Volume or issue numbers. Supplements are written in too many ways to tell apart."""

    def plain(value: str) -> str:
        value = re.sub(r"(?<=\d)[\s(]*(?:suppl|pt)\b.*", "", value.casefold())
        return re.sub(r"^(?:volume|vol|number|no|issue)?0*(?=.)", "", fold(value))

    a, b = plain(claimed), plain(source)
    if a == b:
        return "match"
    # "Chapter 13", or a journal that numbers its volumes by year.
    return "unknown" if re.search(r"[a-z]{4}", a) or b == str(paper.year) else "differs"


def _pages(claimed: str, source: str) -> State:
    def split(value: str) -> tuple[str, str]:
        value = re.sub(r"\s*[-–—]+\s*", "-", re.split(r"[,;]", value)[0])
        first, _, last = (fold(p).lstrip("0") for p in value.partition("-"))
        if last and len(last) < len(first):
            last = first[: len(first) - len(last)] + last  # 436-44, S10-8
        return first, "" if last == first else last

    (a, a_end), (b, b_end) = split(claimed), split(source)
    if a == b:
        return "differs" if a_end and b_end and a_end != b_end else "match"
    if not all(part.isdigit() for part in (a, b, a_end or "0", b_end or "0")):
        return "unknown"
    # An article number on one side and pages counted from 1 on the other are both in use.
    if bool(a_end) != bool(b_end):
        return "unknown" if (a if a_end else b) == "1" else "differs"
    return "differs"


def means(ref: Reference, paper: Paper, fields: dict[str, State]) -> bool:
    """Whether a record found by title is the work the reference means, errors included."""
    if fields.get("title") != "match" or not ref.text and not (ref.authors or ref.year):
        return False
    if fields.get("authors", "unknown") == "unknown":
        return fields.get("year") == "match"
    if fields["authors"] == "match":
        return True
    source = paper.authors or paper.editors
    if ref.text:
        return any(
            w in _name(ref.text)
            for w in map(_name, _words(source[0].family or source[0].name))
            if len(w) > 3
        )
    return any(_same_person(a, b) for a in ref.authors for b in source)


def years(paper: Paper) -> set[int]:
    """Print and online years are both in use for one work."""
    dates = (paper.publication_date, paper.online_date)
    return {y for y in (paper.year, *(_year(d) for d in dates)) if y}


def compare(ref: Reference, paper: Paper) -> tuple[dict[str, State], list[Difference]]:
    if ref.text is not None:
        return _within(ref.text, paper)
    fields: dict[str, State] = {}
    differences: list[Difference] = []

    def note(name: str, state: State, claimed: Any, source: Any) -> None:
        fields[name] = state
        if state == "differs":
            differences.append(
                Difference(field=name, claimed=str(claimed), source=str(source) if source else None)
            )

    if ref.title:
        # PubMed puts its own translation of a foreign title in brackets.
        unclear = ref.title.startswith("[") and ref.title.rstrip(".").endswith("]")
        # Some deposits lost their accented letters.
        unclear = unclear or DAMAGED in paper.title
        same = same_title(ref.title, paper.title)
        note(
            "title",
            "match" if same else "unknown" if unclear else "differs",
            ref.title,
            paper.title,
        )
    if ref.authors:
        fields["authors"], difference = _authors(ref, paper)
        if difference:
            differences.append(difference)
    if ref.year:
        known = years(paper)
        state: State = "unknown" if not known else "match" if ref.year in known else "differs"
        note("year", state, ref.year, " or ".join(map(str, sorted(known))))
    if ref.venue:
        note("venue", _venue(ref.venue, paper), ref.venue, paper.venue)
    for name in ("volume", "issue"):
        claimed, source = getattr(ref, name), getattr(paper, name)
        if claimed:
            state = _number(claimed, source, paper) if source else "unknown"
            note(name, state, claimed, source)
    if ref.pages:
        note(
            "pages",
            _pages(ref.pages, paper.pages) if paper.pages else "unknown",
            ref.pages,
            paper.pages,
        )
    return fields, differences


def _around(text: str, title: str) -> tuple[str, str]:
    """The text before the title, which is the authors in every common style, and after it."""
    # Its two ends are enough: what lies between may carry markup, such as a superscript.
    words = [re.escape(w) for w in re.findall(r"\w+", title)]
    start, end = (r"\b" + r"\W+".join(part) + r"\b" for part in (words[:3], words[-3:]))
    found = re.search(rf"(?={start}).*?{end}", text, re.I | re.S)
    if not found:
        return "", ""
    # A section label may stand between them: "Structural biology.", "Graphene:".
    before = re.sub(
        r"(?<=[.\]] )(?:[^.,;]*\b(?!and\b)[a-z]{3,}[^.,;]*[.:]|[^.,;]*:)\s*$",
        "",
        text[: found.start()],
    )
    return before, text[found.end() :]


def _journal(after: str, paper: Paper) -> State:
    """Judge the journal's name, which stands between the title and the first number."""
    stated = re.match(r"\W*(?:in\b\W*)?([^\d(\[]*?)\W*(?:\bvol\w*\W*)?[\d(]", after, re.I)
    if not stated or not _words(stated[1]) or re.search(r"rxiv|preprint|press", stated[1], re.I):
        return "unknown"
    states = {_venue(part, paper) for part in (stated[1], stated[1].split(",")[0])}
    return "differs" if states == {"differs"} else "match" if "match" in states else "unknown"


def _within(text: str, paper: Paper) -> tuple[dict[str, State], list[Difference]]:
    """Look for the record's fields inside a formatted reference.

    Only what the text clearly labels can differ; a field that cannot be told apart is left out.
    """
    fields: dict[str, State] = {}
    differences: list[Difference] = []

    def note(name: str, state: State, claimed: str, source: str | None) -> None:
        fields[name] = state
        if state == "differs":
            differences.append(Difference(field=name, claimed=claimed, source=source))

    plain = re.sub(r"https?://\S+|\b(?:doi:\s*)?10\.\d{4,9}/\S+", " ", text)
    body = fold(plain)
    words = {_name(w) for w in _words(plain)}

    def shows(part: str) -> bool:
        # A title without its subtitle is fine; one whose other half is there but altered is not.
        rest = {_name(w) for w in _words(paper.title)} - {_name(w) for w in _words(part)}
        return fold(part) in body and len(rest & words) * 2 < max(1, len(rest))

    shown = next((t for t in _segments(paper.title) if shows(t)), None)
    title = paper.title if fold(paper.title) in body else shown
    translated = re.search(r"\[[^\]\d][^\]]{8,}\]", plain)
    missing: State = "unknown" if translated or DAMAGED in paper.title else "differs"
    note("title", "match" if title else missing, text[:300], paper.title)

    before, after = _around(plain, title) if title else ("", "")
    people = [a for a in paper.authors or paper.editors if _words(a.name)]
    if people:

        def named(person: Author) -> bool:
            # An undivided name counts when its first or last word is there.
            parts = [_name(w) for w in _words(person.family or person.name)]
            return bool(({parts[0], parts[-1]} if not person.family else set(parts)) & words)

        shortened = re.search(r"\bet\s+al\b|\bothers\b|…|\.\.\.", plain)
        absent = [a for a in (people[:1] if shortened else people) if not named(a)]
        # What stands before the title is the author list; every name there must be an author's.
        theirs = {_name(w) for a in people for w in _words(a.name)}
        extra = [
            w
            for w in re.findall(r"[^\W\d_][\w'’-]{2,}", before)
            if w[0].isupper() and w.upper() != w and not {_name(x) for x in _words(w)} & theirs
        ]
        # Patents are cited by number and title, often without the inventors.
        silent = paper.type == "patent" and not any(map(named, people))
        state: State = "unknown" if silent else "differs" if absent or extra else "match"
        detail = [f"missing: {_listed(absent)}"] if absent else []
        detail += [f"not in the source: {', '.join(extra)}"] if extra else []
        note("authors", state, ", ".join(detail), _listed(people))
    if known := years(paper):
        stated = {int(y) for y in re.findall(r"\b(?:1[4-9]|20)\d\d\b", plain)}
        state = "match" if stated & known else "differs" if stated else "unknown"
        note(
            "year", state, ", ".join(map(str, sorted(stated))), " or ".join(map(str, sorted(known)))
        )
    if paper.venue and paper.type not in PREPRINTS:
        names = [name for name in (paper.venue, *paper.venue_aliases) if name]
        there = any(fold(name) in body or _acronyms(name) & _acronyms(plain) for name in names)
        # Only a journal has a fixed place in the text; another venue's absence proves nothing.
        state = _journal(after, paper) if paper.type == "journal-article" else "unknown"
        note("venue", "match" if there else state, after[:120].strip(" .,"), paper.venue)
    # vol. 33 / 521(7553) / 131:1-7 / 521, 436-444
    number = re.search(
        r"\bvol(?:ume|\.)?\s*(\d+)"
        r"|(?<!suppl )(?<!chapter )(?<!no\. )(?<!p\. )(?<!p\.)\b(\d{1,3})(?:\s?\(\d+\)|:\s?[a-z]?\d|,\s?\d+\s?[-–—]\s?\d)",
        plain,
        re.I,
    )
    if number and paper.volume:
        claimed = number[1] or number[2]
        note("volume", _number(claimed, paper.volume, paper), claimed, paper.volume)
    span = r"([a-z]?\d+(?:\s?[-–—]+\s?[a-z]?\d+)?)\b"
    labelled = re.findall(r"(?:\bpp?\.?\s*|\)\s?:\s?|\d:\s?)" + span, plain, re.I)
    ranges = [s for s in re.findall(r"\b" + span, plain, re.I) if re.search(r"[-–—]", s)]
    if paper.pages and (stated_pages := labelled or ranges):
        states = [_pages(pages, paper.pages) for pages in stated_pages]
        state = "match" if "match" in states else "unknown" if not labelled else states[0]
        note("pages", state, "; ".join(stated_pages), paper.pages)
    return fields, differences
