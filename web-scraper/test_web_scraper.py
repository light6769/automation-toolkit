import csv
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import web_scraper
from web_scraper import (
    Heading,
    Image,
    Link,
    PageData,
    clean_text,
    dedupe_links,
    limit_page,
    pages_to_csv,
    pages_to_json,
    parse_html,
    robots_allows,
    scrape_file,
    scrape_url,
)

SAMPLE = """<!DOCTYPE html>
<html>
<head>
  <title>  Example   Page </title>
  <meta name="description" content="A page used in tests.">
  <style>h1 { color: red; }</style>
  <script>var title = "not a heading";</script>
</head>
<body>
  <h1>Main heading</h1>
  <h2>Section <span>one</span></h2>
  <p>First   paragraph.</p>
  <ul><li>Item one</li><li>Item two</li></ul>
  <a href="/about">About us</a>
  <a href="https://other.example/x">External</a>
  <a href="/about">About again</a>
  <a href="#top">Back to top</a>
  <a href="mailto:hi@example.com">Mail</a>
  <a href="javascript:void(0)">Click</a>
  <img src="logo.png" alt="Site logo">
  <img src="/logo.png" alt="Duplicate logo">
  <img alt="No source">
</body>
</html>
"""


class ParseHtmlTests(unittest.TestCase):
    def setUp(self):
        self.page = parse_html(SAMPLE, base_url="https://example.com/index.html")

    def test_title_is_cleaned(self):
        self.assertEqual(self.page.title, "Example Page")

    def test_meta_description(self):
        self.assertEqual(self.page.description, "A page used in tests.")

    def test_headings_with_levels(self):
        self.assertEqual(
            self.page.headings,
            [Heading(1, "Main heading"), Heading(2, "Section one")],
        )

    def test_relative_links_resolved_and_deduped(self):
        self.assertEqual(
            self.page.links,
            [
                Link("About us", "https://example.com/about"),
                Link("External", "https://other.example/x"),
            ],
        )

    def test_anchor_mailto_and_javascript_links_skipped(self):
        urls = [link.url for link in self.page.links]
        self.assertFalse(any(url.startswith(("#", "mailto:", "javascript:")) for url in urls))

    def test_images_resolved_and_deduped(self):
        self.assertEqual(
            self.page.images,
            [Image("Site logo", "https://example.com/logo.png")],
        )

    def test_paragraphs_and_list_items(self):
        self.assertEqual(
            self.page.paragraphs,
            ["First paragraph.", "Item one", "Item two"],
        )

    def test_script_and_style_text_ignored(self):
        all_text = " ".join(self.page.paragraphs + [h.text for h in self.page.headings])
        self.assertNotIn("not a heading", all_text)
        self.assertNotIn("color", all_text)

    def test_base_tag_changes_resolution(self):
        page = parse_html(
            '<base href="https://cdn.example.com/docs/"><a href="a.html">A</a>',
            base_url="https://example.com/",
        )
        self.assertEqual(page.links[0].url, "https://cdn.example.com/docs/a.html")

    def test_unclosed_tags_are_flushed(self):
        page = parse_html("<h1>Open heading<p>Open paragraph")
        self.assertEqual(page.headings, [Heading(1, "Open heading")])
        self.assertEqual(page.paragraphs, ["Open paragraph"])

    def test_empty_html(self):
        page = parse_html("", base_url="https://example.com/")
        self.assertEqual(page.title, "")
        self.assertEqual(page.links, [])

    def test_entities_decoded(self):
        page = parse_html("<p>Fish &amp; chips &lt;3</p>")
        self.assertEqual(page.paragraphs, ["Fish & chips <3"])


class HelperTests(unittest.TestCase):
    def test_clean_text(self):
        self.assertEqual(clean_text("  a\n\t b   c "), "a b c")

    def test_dedupe_links_keeps_first_text(self):
        links = [Link("One", "https://x.example"), Link("Two", "https://x.example")]
        self.assertEqual(dedupe_links(links), [Link("One", "https://x.example")])

    def test_limit_page(self):
        page = PageData(
            url="https://example.com",
            headings=[Heading(1, "a"), Heading(2, "b")],
            links=[Link("a", "https://a.example"), Link("b", "https://b.example")],
            paragraphs=["a", "b", "c"],
        )
        limit_page(page, 1)
        self.assertEqual(len(page.headings), 1)
        self.assertEqual(len(page.links), 1)
        self.assertEqual(page.paragraphs, ["a"])

    def test_limit_none_keeps_everything(self):
        page = PageData(url="u", paragraphs=["a", "b"])
        limit_page(page, None)
        self.assertEqual(page.paragraphs, ["a", "b"])


class OutputTests(unittest.TestCase):
    def setUp(self):
        self.page = parse_html(SAMPLE, base_url="https://example.com/")

    def test_json_single_page_is_object(self):
        data = json.loads(pages_to_json([self.page]))
        self.assertEqual(data["title"], "Example Page")
        self.assertEqual(data["links"][0]["url"], "https://example.com/about")

    def test_json_multiple_pages_is_list(self):
        data = json.loads(pages_to_json([self.page, self.page]))
        self.assertEqual(len(data), 2)

    def test_csv_links(self):
        rows = list(csv.reader(io.StringIO(pages_to_csv([self.page], "links"))))
        self.assertEqual(rows[0], ["page", "text", "url"])
        self.assertEqual(rows[1], ["https://example.com/", "About us", "https://example.com/about"])

    def test_csv_headings(self):
        rows = list(csv.reader(io.StringIO(pages_to_csv([self.page], "headings"))))
        self.assertEqual(rows[1], ["https://example.com/", "1", "Main heading"])

    def test_csv_images_and_paragraphs(self):
        image_rows = list(csv.reader(io.StringIO(pages_to_csv([self.page], "images"))))
        self.assertEqual(image_rows[1][2], "https://example.com/logo.png")
        paragraph_rows = list(csv.reader(io.StringIO(pages_to_csv([self.page], "paragraphs"))))
        self.assertEqual(paragraph_rows[1][1], "First paragraph.")

    def test_csv_unknown_kind_raises(self):
        with self.assertRaises(ValueError):
            pages_to_csv([self.page], "prices")


class RobotsAndFetchTests(unittest.TestCase):
    def test_robots_disallow(self):
        robots = "User-agent: *\nDisallow: /private/\n"
        with patch.object(web_scraper, "urlopen") as fake_open:
            fake_open.return_value.__enter__.return_value.read.return_value = robots.encode()
            self.assertFalse(robots_allows("https://example.com/private/page"))
            self.assertTrue(robots_allows("https://example.com/public/page"))

    def test_missing_robots_allows(self):
        with patch.object(web_scraper, "urlopen", side_effect=OSError("no route")):
            self.assertTrue(robots_allows("https://example.com/page"))

    def test_scrape_url_blocked_by_robots(self):
        with patch.object(web_scraper, "robots_allows", return_value=False):
            with self.assertRaises(PermissionError):
                scrape_url("https://example.com/private")

    def test_scrape_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "page.html"
            path.write_text(SAMPLE, encoding="utf-8")
            page = scrape_file(path, base_url="https://example.com/")
        self.assertEqual(page.title, "Example Page")
        self.assertEqual(len(page.links), 2)


class CliTests(unittest.TestCase):
    def test_cli_file_to_csv_file(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "page.html"
            output = Path(folder) / "links.csv"
            source.write_text(SAMPLE, encoding="utf-8")
            code = web_scraper.main(
                ["--file", str(source), "--base-url", "https://example.com/",
                 "--format", "csv", "--output", str(output)]
            )
            self.assertEqual(code, 0)
            self.assertIn("https://example.com/about", output.read_text(encoding="utf-8"))

    def test_cli_requires_url_or_file(self):
        self.assertEqual(web_scraper.main([]), 2)

    def test_cli_rejects_url_and_file_together(self):
        self.assertEqual(web_scraper.main(["https://example.com", "--file", "x.html"]), 2)


if __name__ == "__main__":
    unittest.main()
