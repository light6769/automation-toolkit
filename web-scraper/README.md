# Web Scraper

A command-line tool that reads a web page and writes out its title,
meta description, headings, links, images and paragraphs as JSON or
CSV. It uses only the Python standard library, so there is nothing to
install.

## What it does

- Scrapes one or more URLs, or a local HTML file with `--file`
- Checks `robots.txt` before fetching a URL and stops if the site
  disallows the page (`--ignore-robots` skips the check, for sites
  you own)
- Waits between requests when several URLs are given (`--delay`,
  default 1 second)
- Resolves relative links and image paths against the page URL,
  including a `<base href>` tag when the page has one
- Drops duplicate links and images, and skips anchor, `mailto:`,
  `tel:` and `javascript:` links
- Refuses non-HTML responses and pages over a size limit
  (`--max-bytes`, default 2,000,000)
- Writes JSON to stdout or a file, or CSV rows for one kind of item:
  `links`, `headings`, `images` or `paragraphs`

## Usage

```bash
# Scrape a page and print JSON
python3 web_scraper.py https://example.com/

# Save the links of two pages as CSV
python3 web_scraper.py https://example.com/ https://example.org/ \
    --format csv --kind links --output links.csv

# Try it offline with the included sample page
python3 web_scraper.py --file sample.html --base-url https://example.com/

# Keep at most 10 items per list
python3 web_scraper.py https://example.com/ --limit 10
```

Example output for the sample page:

```json
{
  "url": "https://example.com/",
  "title": "Sample Page",
  "description": "A small page for trying the scraper offline.",
  "headings": [
    {"level": 1, "text": "Sample Page"},
    {"level": 2, "text": "Links"}
  ],
  "links": [
    {"text": "Example domain", "url": "https://example.com/"},
    {"text": "About", "url": "https://example.com/about"}
  ],
  "images": [
    {"alt": "Sample logo", "src": "https://example.com/logo.png"}
  ],
  "paragraphs": [
    "This page exists so the scraper can be tried without a network."
  ]
}
```

Run `python3 web_scraper.py --help` for every option.

## Limits

- It reads the HTML the server sends. Content added later by
  JavaScript in a browser is not included.
- It does not log in, submit forms, or follow links to other pages.
- A missing or unreadable `robots.txt` is treated as allowing the
  fetch, matching how the robots exclusion protocol treats a 404.
- Paragraphs include list items, and link text inside a paragraph
  is part of that paragraph's text.

## Tests

29 unit tests cover parsing, link resolution, deduplication, CSV and
JSON output, the robots check and the command line. They run offline.

```bash
python3 -m unittest -v
```

## Requirements

- Python 3.10 or newer
- No external packages

## Author

**light6769** - GitHub: [@light6769](https://github.com/light6769)

## License

This project is licensed under the MIT License. See the
[LICENSE](../LICENSE) file for details.
