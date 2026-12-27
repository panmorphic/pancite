"""Patents by publication number, from the public Google Patents page of that number."""

from html.parser import HTMLParser

from ..http import ProviderError
from ..identifiers import Identifier, parse_patent
from ..models import Author, Paper
from .base import Provider


class _Meta(HTMLParser):
    """The citation metadata of a page: (name, scheme, content) of each meta tag, and its number."""

    def __init__(self) -> None:
        super().__init__()
        self.found: list[tuple[str, str, str]] = []
        self.number = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key: value or "" for key, value in attrs}
        if tag == "meta" and "name" in values:
            self.found.append(
                (
                    values["name"],
                    values.get("scheme", ""),
                    " ".join(values.get("content", "").split()),
                )
            )
        elif tag == "link" and values.get("rel") == "canonical":
            self.number = values.get("href", "").partition("/patent/")[2].split("/")[0]

    def all(self, name: str, scheme: str = "") -> list[str]:
        return [content for n, s, content in self.found if (n, s) == (name, scheme) and content]


class GooglePatents(Provider):
    id = "google_patents"
    name = "Google Patents"
    description = "Patents and published applications of the main offices, by number only (patent:US10452538B2). Offers no search: its site does not allow automated queries."
    documentation = "https://patents.google.com/"
    kinds = ("patent",)
    capabilities = ("resolve",)
    root = "https://patents.google.com/patent"

    def parse(self, page: str) -> Paper:
        meta = _Meta()
        meta.feed(page.partition("</head>")[0])
        number = parse_patent(meta.number)
        if number is None or not meta.all("DC.title"):
            raise ProviderError(self.id, "invalid_response", "The page carries no patent metadata.")
        dates = meta.all("DC.date", "issue") or meta.all("DC.date")
        url = f"{self.root}/{number.value}/en"
        return self.paper(
            number.value,
            url,
            identifiers={"patent": number.value},
            title=meta.all("DC.title")[0],
            authors=[Author(name=name) for name in meta.all("DC.contributor", "inventor")],
            # The page names the original assignee, who may have sold the patent since.
            publisher="; ".join(meta.all("DC.contributor", "assignee")) or None,
            publication_date=dates[0] if dates else None,
            year=int(dates[0][:4]) if dates else None,
            type="patent",
            url=url,
            warnings=["Legal status and current owner are not checked; see the patent office."],
        )

    async def resolve(self, identifier: Identifier) -> Paper:
        page = await self.http.get(self.id, f"{self.root}/{identifier.value}/en")
        return self.parse(page.decode("utf-8", "replace"))
