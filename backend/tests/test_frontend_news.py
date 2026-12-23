"""The News page shows other people's posts without trusting them (frontend/news.html, frontend/js/news.js).

The page shows what two organisations post on Bluesky. The visitor's browser
reads the posts from Bluesky's public service and js/news.js writes them into
the page. A post is somebody else's writing, so nothing of it may become
markup, a link must be a web address, and a picture must come from Bluesky's
own servers. These tests keep the parts of that which the files themselves
can show; how the page deals with real and with hostile posts can be seen
only in a browser.

The frontend is found the way the app finds it (`frontend_dir`): beside the
backend in the repository, inside it in the Docker image. The tests are
skipped where there is no frontend.
"""

import re
import sys
import unittest
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.routes.site import frontend_dir  # noqa: E402

FRONTEND = frontend_dir()

#: Hosts of X and of Bluesky: their sites, widgets, services and media.
OUTSIDE_HOSTS = re.compile(r"(?:^|[/.])(?:x\.com|twitter\.com|twimg\.com|bsky\.app|bsky\.social)(?:[/:]|$)")
#: Attributes with which markup makes a browser fetch something without a click.
LOADING = {"script": "src", "iframe": "src", "img": "src", "link": "href", "source": "src",
           "video": "src", "audio": "src", "embed": "src", "object": "data"}
#: Ways in which a script turns a string into markup or into code.
MARKUP_MAKERS = ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "srcdoc",
                 "eval(", "new Function", "setAttribute(\"on", "DOMParser", "createContextualFragment")


class Markup(HTMLParser):
    """What a page loads by itself, its links, and the accounts of the News page."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.loaded = []        # (tag, address) of everything fetched without a click
        self.links = []         # the attributes of every <a>
        self.cards = []         # the attributes of every element that names an account
        self.ids = []           # the id of every element that has one
        self.fields = 0         # <form> and <input>: the page must have neither

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in LOADING and attrs.get(LOADING[tag]):
            self.loaded.append((tag, attrs[LOADING[tag]]))
        if tag == "a":
            self.links.append(attrs)
        if "data-account" in attrs:
            self.cards.append(attrs)
        if attrs.get("id"):
            self.ids.append(attrs["id"])
        if tag in ("form", "input"):
            self.fields += 1


def read(path: Path) -> Markup:
    reader = Markup()
    reader.feed(path.read_text(encoding="utf-8"))
    reader.close()
    return reader


@unittest.skipIf(FRONTEND is None, "the frontend is not beside the backend here")
class TestNewsPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.page = read(FRONTEND / "news.html")
        cls.script = (FRONTEND / "js" / "news.js").read_text(encoding="utf-8")

    def test_no_page_brings_in_anything_from_x_or_bluesky_by_itself(self):
        # Whatever comes from outside is asked for by js/news.js, which checks it first.
        for path in sorted(FRONTEND.glob("*.html")):
            for tag, address in read(path).loaded:
                self.assertIsNone(OUTSIDE_HOSTS.search(address), f"{path.name}: <{tag}> loads {address}")

    def test_bluesky_is_asked_in_one_place_and_x_in_none(self):
        scripts = [path for path in sorted(FRONTEND.rglob("*.js")) if "vendor" not in path.parts]
        asking = [path.relative_to(FRONTEND).as_posix() for path in scripts
                  if "public.api.bsky.app" in path.read_text(encoding="utf-8")]
        self.assertEqual(asking, ["js/news.js"])
        for path in scripts:
            self.assertNotIn("platform.twitter.com", path.read_text(encoding="utf-8"), path.name)

    def test_nothing_of_a_post_can_become_markup_or_code(self):
        for maker in MARKUP_MAKERS:
            self.assertNotIn(maker, self.script, maker)

    def test_an_address_is_checked_where_it_is_used(self):
        # One place gives a link its address and one gives a picture its address; what reaches
        # them went through webAddress, facetAddress or postAddress, and through mediaAddress.
        self.assertEqual(self.script.count(".href = "), 1)
        self.assertIn("link.href = href;", self.script)
        self.assertEqual(self.script.count(".src = "), 1)
        self.assertIn("image.src = picture.src;", self.script)
        self.assertIn('return url.protocol === "https:" || url.protocol === "http:" ? url.href : null;', self.script)
        self.assertIn('return url.protocol === "https:" && MEDIA_HOSTS.includes(url.hostname) ? url.href : null;', self.script)
        self.assertIn('const MEDIA_HOSTS = ["cdn.bsky.app", "video.bsky.app"];', self.script)
        self.assertIn("return found.filter((picture) => picture.src);", self.script)
        # The account's own picture and that of the page a post points to are checked too.
        self.assertIn("mediaAddress((post.author || {}).avatar)", self.script)
        self.assertIn("picture: mediaAddress(embed.external.thumb)", self.script)
        # The three kinds of link the script writes, each with an address that was checked.
        calls = re.findall(r"outsideLink\(([^)]*)\)", self.script)
        self.assertEqual(calls, ["text, href, className", "part.text, part.href",
                                 '"", page.href, "news-post-link"', 'I18n.t("Open the post on Bluesky"'])

    def test_a_link_out_of_a_post_opens_beside_the_page_and_tells_the_other_site_nothing(self):
        self.assertIn('link.target = "_blank";', self.script)
        self.assertIn('link.rel = "noopener noreferrer";', self.script)

    def test_bluesky_is_sent_no_cookie_and_no_referrer(self):
        self.assertIn('credentials: "omit"', self.script)
        self.assertIn('referrerPolicy: "no-referrer"', self.script)
        self.assertIn('image.referrerPolicy = "no-referrer";', self.script)

    def test_the_page_names_its_accounts_and_keeps_a_plain_link_to_each(self):
        self.assertEqual([card["data-account"] for card in self.page.cards],
                         ["copernicusecmwf.bsky.social", "allergy-eaaci.bsky.social"])
        for card in self.page.cards:
            links = [link for link in self.page.links
                     if link.get("href") == f"https://bsky.app/profile/{card['data-account']}"]
            self.assertEqual(len(links), 1, card["data-account"])
            # The language the account writes in, for the `lang` of its posts.
            self.assertRegex(card.get("data-language", ""), r"^[a-z]{2}$")
            self.assertIn("news-source", card["class"].split())

    def test_the_page_has_one_feed_with_its_status_line_and_a_button_for_older_posts(self):
        # The button is there for whoever does not scroll (a keyboard, a screen reader).
        for name in ("newsFeed", "newsStatus", "newsOlder"):
            self.assertEqual(self.page.ids.count(name), 1, name)
            self.assertIn(f'document.getElementById("{name}")', self.script)

    def test_every_link_that_leaves_the_site_opens_beside_it(self):
        outside = [link for link in self.page.links if (link.get("href") or "").startswith("http")]
        self.assertEqual(len(outside), 3)        # the two accounts on Bluesky, meteo.gr on X
        for link in outside:
            self.assertTrue(link["href"].startswith("https://"), link["href"])
            self.assertEqual(link.get("target"), "_blank", link["href"])
            self.assertEqual(set((link.get("rel") or "").split()), {"noopener", "noreferrer"}, link["href"])

    def test_the_page_asks_the_visitor_for_nothing(self):
        # Reading public posts needs no account: no field to type into, and nothing kept in the browser.
        self.assertEqual(self.page.fields, 0)
        for store in ("localStorage", "sessionStorage", "document.cookie"):
            self.assertNotIn(store, self.script, store)

    def test_the_menu_leads_to_pages_that_exist_and_to_the_news(self):
        navbar = (FRONTEND / "js" / "navbar.js").read_text(encoding="utf-8")
        block = navbar[navbar.index("const NAV_PAGES = ["):]
        block = block[:block.index("];")]
        files = re.findall(r'\["(\w+)", "([\w.-]+)", I18n\.key\("([^"]+)"\)\]', block)
        self.assertEqual([name for name, _, _ in files], ["map", "myhealth", "news"])
        for _, file, _ in files:
            self.assertTrue((FRONTEND / file).is_file(), file)


if __name__ == "__main__":
    unittest.main()
