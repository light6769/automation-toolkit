#!/usr/bin/env python3
"""Extract titles, headings, links, images and paragraphs from web pages.

Standard library only. Pages can come from a URL or a local HTML file.
For URLs the tool checks robots.txt first and waits between requests
when more than one page is scraped.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import time
from dataclasses import asdict, dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib import robotparser
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

DEFAULT_USER_AGENT = "web-scraper/1.0 (+https://github.com/light6769)"
DEFAULT_TIMEOUT = 15
DEFAULT_MAX_BYTES = 2_000_000
HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
TEXT_TAGS = HEADING_TAGS | {"title", "a", "p", "li"}


def clean_text(text: str) -> str:
    """Collapse runs of whitespace into single spaces."""
    return " ".join(text.split())


@dataclass
class Link:
    text: str
    url: str


@dataclass
class Heading:
    level: int
    text: str


@dataclass
class Image:
    alt: str
    src: str


@dataclass
class PageData:
    url: str
    title: str = ""
    description: str = ""
    headings: list[Heading] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)
    images: list[Image] = field(default_factory=list)
    paragraphs: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


class PageParser(HTMLParser):
    """Collect the parts of a page that PageData holds."""

    def __init__(self, base_url: str = "") -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.page = PageData(url=base_url)
        # Stack of [tag, attrs, text parts] for tags whose text we keep.
        self._stack: list[list] = []
        self._skip_depth = 0  # inside <script> or <style>

    def _resolve(self, value: str) -> str:
        value = value.strip()
        if not value:
            return ""
        return urljoin(self.base_url, value) if self.base_url else value

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        if tag in ("script", "style"):
            self._skip_depth += 1
            return
        if tag == "meta":
            name = (attr.get("name") or "").lower()
            prop = (attr.get("property") or "").lower()
            if name == "description" or prop == "og:description":
                if not self.page.description:
                    self.page.description = clean_text(attr.get("content") or "")
            return
        if tag == "base" and attr.get("href"):
            self.base_url = self._resolve(attr["href"])
            return
        if tag == "img":
            src = self._resolve(attr.get("src") or "")
            if src:
                self.page.images.append(Image(alt=clean_text(attr.get("alt") or ""), src=src))
            return
        if tag in TEXT_TAGS:
            # A new block closes an unclosed block before it, as in
            # "<h1>Heading<p>Text" where the heading has no end tag.
            if tag != "a" and self._stack and self._stack[-1][0] != "a":
                open_tag, open_attr, parts = self._stack.pop()
                self._finish(open_tag, open_attr, clean_text(" ".join(parts)))
            self._stack.append([tag, attr, []])

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            if self._skip_depth:
                self._skip_depth -= 1
            return
        # Pop the nearest matching open tag; tolerate mis-nested HTML.
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index][0] == tag:
                _, attr, parts = self._stack.pop(index)
                self._finish(tag, attr, clean_text(" ".join(parts)))
                return

    def handle_data(self, data):
        if self._skip_depth:
            return
        for entry in self._stack:
            entry[2].append(data)

    def _finish(self, tag, attr, text):
        if tag == "title":
            if not self.page.title:
                self.page.title = text
        elif tag in HEADING_TAGS:
            if text:
                self.page.headings.append(Heading(level=int(tag[1]), text=text))
        elif tag == "a":
            href = (attr.get("href") or "").strip()
            if href and not href.startswith(("#", "javascript:", "mailto:", "tel:")):
                self.page.links.append(Link(text=text, url=self._resolve(href)))
        elif tag in ("p", "li"):
            if text:
                self.page.paragraphs.append(text)


def parse_html(html: str, base_url: str = "") -> PageData:
    """Parse an HTML string into PageData, resolving relative URLs."""
    parser = PageParser(base_url)
    parser.feed(html)
    parser.close()
    # Flush text tags that were never closed.
    while parser._stack:
        tag, attr, parts = parser._stack.pop(0)
        parser._finish(tag, attr, clean_text(" ".join(parts)))
    page = parser.page
    page.links = dedupe_links(page.links)
    page.images = dedupe_images(page.images)
    return page


def dedupe_links(links: list[Link]) -> list[Link]:
    """Drop repeated URLs, keeping the first link text seen."""
    seen: set[str] = set()
    result = []
    for link in links:
        if link.url not in seen:
            seen.add(link.url)
            result.append(link)
    return result


def dedupe_images(images: list[Image]) -> list[Image]:
    seen: set[str] = set()
    result = []
    for image in images:
        if image.src not in seen:
            seen.add(image.src)
            result.append(image)
    return result


def robots_allows(url: str, user_agent: str = DEFAULT_USER_AGENT, timeout: int = DEFAULT_TIMEOUT) -> bool:
    """Return True when robots.txt allows fetching url.

    A missing or unreadable robots.txt counts as allowed, which matches
    how the robots exclusion protocol treats a 404 response.
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return True
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    parser = robotparser.RobotFileParser()
    try:
        request = Request(robots_url, headers={"User-Agent": user_agent})
        with urlopen(request, timeout=timeout) as response:
            text = response.read(500_000).decode("utf-8", errors="replace")
    except (HTTPError, URLError, OSError, ValueError):
        return True
    parser.parse(text.splitlines())
    return parser.can_fetch(user_agent, url)


def fetch_html(
    url: str,
    timeout: int = DEFAULT_TIMEOUT,
    max_bytes: int = DEFAULT_MAX_BYTES,
    user_agent: str = DEFAULT_USER_AGENT,
) -> str:
    """Download a page and decode it as text."""
    request = Request(url, headers={"User-Agent": user_agent, "Accept": "text/html"})
    with urlopen(request, timeout=timeout) as response:
        content_type = response.headers.get_content_type()
        if content_type not in ("text/html", "application/xhtml+xml", "text/plain"):
            raise ValueError(f"expected an HTML page, got {content_type} from {url}")
        raw = response.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise ValueError(f"page is larger than {max_bytes} bytes: {url}")
        charset = response.headers.get_content_charset() or "utf-8"
    try:
        return raw.decode(charset)
    except (LookupError, UnicodeDecodeError):
        return raw.decode("utf-8", errors="replace")


def scrape_url(
    url: str,
    timeout: int = DEFAULT_TIMEOUT,
    max_bytes: int = DEFAULT_MAX_BYTES,
    user_agent: str = DEFAULT_USER_AGENT,
    check_robots: bool = True,
) -> PageData:
    if check_robots and not robots_allows(url, user_agent, timeout):
        raise PermissionError(f"robots.txt does not allow scraping {url}")
    return parse_html(fetch_html(url, timeout, max_bytes, user_agent), base_url=url)


def scrape_file(path: str | Path, base_url: str = "") -> PageData:
    html = Path(path).read_text(encoding="utf-8", errors="replace")
    return parse_html(html, base_url=base_url or Path(path).resolve().as_uri())


def limit_page(page: PageData, limit: int | None) -> PageData:
    """Trim each list on the page to at most limit items."""
    if limit is None:
        return page
    page.headings = page.headings[:limit]
    page.links = page.links[:limit]
    page.images = page.images[:limit]
    page.paragraphs = page.paragraphs[:limit]
    return page


def pages_to_json(pages: list[PageData]) -> str:
    data = [page.to_dict() for page in pages]
    return json.dumps(data[0] if len(data) == 1 else data, indent=2, ensure_ascii=False)


CSV_KINDS = ("links", "headings", "images", "paragraphs")


def pages_to_csv(pages: list[PageData], kind: str = "links") -> str:
    """Flatten one kind of item from every page into CSV rows."""
    if kind not in CSV_KINDS:
        raise ValueError(f"kind must be one of {', '.join(CSV_KINDS)}")
    output = io.StringIO()
    writer = csv.writer(output)
    if kind == "links":
        writer.writerow(["page", "text", "url"])
        for page in pages:
            for link in page.links:
                writer.writerow([page.url, link.text, link.url])
    elif kind == "headings":
        writer.writerow(["page", "level", "text"])
        for page in pages:
            for heading in page.headings:
                writer.writerow([page.url, heading.level, heading.text])
    elif kind == "images":
        writer.writerow(["page", "alt", "src"])
        for page in pages:
            for image in page.images:
                writer.writerow([page.url, image.alt, image.src])
    else:
        writer.writerow(["page", "text"])
        for page in pages:
            for paragraph in page.paragraphs:
                writer.writerow([page.url, paragraph])
    return output.getvalue()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="web_scraper.py",
        description="Extract title, headings, links, images and paragraphs from web pages.",
    )
    parser.add_argument("urls", nargs="*", help="page URLs to scrape")
    parser.add_argument("--file", help="scrape a local HTML file instead of a URL")
    parser.add_argument("--base-url", default="", help="base URL for relative links in --file mode")
    parser.add_argument("--format", choices=("json", "csv"), default="json")
    parser.add_argument("--kind", choices=CSV_KINDS, default="links", help="rows to write in CSV mode")
    parser.add_argument("--output", "-o", help="write to this file instead of stdout")
    parser.add_argument("--limit", type=int, help="keep at most this many items per list")
    parser.add_argument("--delay", type=float, default=1.0, help="seconds to wait between URLs (default 1)")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    parser.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)
    parser.add_argument("--user-agent", default=DEFAULT_USER_AGENT)
    parser.add_argument(
        "--ignore-robots",
        action="store_true",
        help="skip the robots.txt check (only use this on sites you own)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if bool(args.urls) == bool(args.file):
        print("error: give one or more URLs, or --file PATH", file=sys.stderr)
        return 2
    if args.limit is not None and args.limit < 0:
        print("error: --limit cannot be negative", file=sys.stderr)
        return 2

    pages: list[PageData] = []
    try:
        if args.file:
            pages.append(scrape_file(args.file, base_url=args.base_url))
        else:
            for index, url in enumerate(args.urls):
                if index and args.delay > 0:
                    time.sleep(args.delay)
                pages.append(
                    scrape_url(
                        url,
                        timeout=args.timeout,
                        max_bytes=args.max_bytes,
                        user_agent=args.user_agent,
                        check_robots=not args.ignore_robots,
                    )
                )
    except (HTTPError, URLError, OSError, ValueError, PermissionError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    for page in pages:
        limit_page(page, args.limit)

    text = pages_to_json(pages) if args.format == "json" else pages_to_csv(pages, args.kind)
    if args.output:
        Path(args.output).write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
        print(f"Wrote {args.output} ({len(pages)} page(s), {args.format})")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
