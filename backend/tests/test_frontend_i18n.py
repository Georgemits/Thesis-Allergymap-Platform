"""Tests for the two languages of the frontend (frontend/js/i18n.js).

The pages and their scripts are written in English, and the Greek of a text
is looked up by the English text itself. Nothing fails in the browser when a
text has no Greek: it just stays English. These tests are what notices. They
read the pages, the scripts and the Greek tables as text, without a browser,
and check that

- every text a translated page shows, and every text its scripts write, has
  Greek, with the same `{values}` and the same markup as the English;
- a translated page has no text left unmarked;
- the messages the backend writes about accounts have Greek;
- the cities, the factors and the map engine's texts have Greek;
- no Greek entry is left over from a text that changed;
- every page loads the language module before the scripts that use it.

How the languages work is described at the top of frontend/js/i18n.js. The
tests are skipped where the frontend is not beside the backend.
"""

import ast
import json
import re
import sys
import unittest
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.models.allergy_profile import ALLERGENS, SEVERITY_LEVELS  # noqa: E402
from app.routes.site import frontend_dir  # noqa: E402
from app.services import correlation, crowd_map, grid_frames, health_status, regions  # noqa: E402
from app.utils.geo import GREEK_CITIES  # noqa: E402

BACKEND = Path(__file__).resolve().parent.parent
FRONTEND = frontend_dir()

#: Where the backend writes the messages a participant can meet on the pages
#: translated so far (signing in, creating an account, a session that ended).
MESSAGE_SOURCES = (
    "app/routes/auth.py",
    "app/models/user.py",
    "app/utils/auth.py",
    "app/__init__.py",
)

#: What stands in for the values of a message when a sample of it is made.
SAMPLE_VALUES = {"minutes": "5", "unit": "minutes"}
SAMPLE_DEFAULT = "8"

#: The messages js/api.js writes itself, as a participant would meet them.
API_MESSAGES = (
    "Could not reach the server. Check your connection and try again.",
    "Request failed (HTTP 502).",
)

#: Texts that read the same in Greek (a name, or a unit as their only word).
SAME_IN_GREEK = {"myHealth", "AllergyMap — myHealth", "Email", "{name}, {km} km", "PM10", "PM2.5"}

#: Attributes whose value is read by a person.
SPOKEN_ATTRIBUTES = ("aria-label", "placeholder", "title", "alt", "label")

VOID_ELEMENTS = {"area", "base", "br", "col", "embed", "hr", "img", "input",
                 "link", "meta", "source", "track", "wbr"}

LETTER = re.compile(r"[A-Za-zͰ-Ͽἀ-῿]")
GREEK_LETTER = re.compile(r"[Ͱ-Ͽἀ-῿]")
PLACE = re.compile(r"\{(\w+)\}")
TAG = re.compile(r"<[^>]+>")


def collapse(text: str) -> str:
    """Runs of white space as one space, as js/i18n.js reads a page's text."""
    return re.sub(r"\s+", " ", text).strip()


# ── Reading the Greek tables ───────────────────────────────────────────────

def _no_repeats(pairs):
    keys = [key for key, _ in pairs]
    repeated = sorted({key for key in keys if keys.count(key) > 1})
    if repeated:
        raise ValueError(f"entries written twice: {repeated}")
    return dict(pairs)


def read_tables(path: Path):
    """The tables of one js/lang file.

    Returns:
        `(texts, messages)`: what `I18n.add("el", {...})` and
        `I18n.addMessages("el", {...})` register. Each table is strict JSON.
    """
    texts, messages = {}, {}
    source = path.read_text(encoding="utf-8")
    for call, body in re.findall(r'I18n\.(add|addMessages)\("el", (\{.*?\n\})\);', source, re.S):
        table = json.loads(body, object_pairs_hook=_no_repeats)
        target = texts if call == "add" else messages
        repeated = sorted(set(table) & (set(texts) | set(messages)))
        if repeated:
            raise ValueError(f"{path.name}: entries written twice: {repeated}")
        target.update(table)
    return texts, messages


def message_pattern(text: str):
    """A message with `{values}` as an expression, as `I18n.addMessages` builds it."""
    source = re.sub(r"\\\{\w+\\\}", "(.+?)", re.escape(text))
    return re.compile(f"^{source}$")


def translate_message(text: str, greek: dict, messages: dict):
    """What `I18n.message` answers for a backend message.

    Returns:
        `(translation, entry)`, both None when the tables do not know it.
    """
    for table in (greek, messages):
        if text in table:
            return table[text], text
    for entry, translation in messages.items():
        names = PLACE.findall(entry)
        if not names:
            continue
        match = message_pattern(entry).match(text)
        if match:
            values = dict(zip(names, match.groups()))
            return PLACE.sub(lambda place: values.get(place.group(1), place.group(0)), translation), entry
    return None, None


# ── Reading a page ─────────────────────────────────────────────────────────

class PageReader(HTMLParser):
    """Collect what a page says and how it loads its scripts."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.step = 0
        self.texts = []         # (text, context) of elements marked data-i18n
        self.attributes = []    # values of the attributes named in data-i18n-attr
        self.fragments = {}     # data-i18n-html name -> the markup inside it
        self.unmarked = []      # text and attributes a person reads, left without a mark
        self.mixed = []         # data-i18n elements that have elements inside
        self.scripts = []       # (step, src or None, text)
        self.last_marked = 0

    def handle_starttag(self, tag, attrs):
        self.step += 1
        attrs = dict(attrs)
        for element in self.stack:
            element["inside"] += 1
            if "data-i18n-html" in element["attrs"]:
                element["markup"].append((tag, tuple(sorted(attrs.items()))))
        marked = (attrs.get("data-i18n-attr") or "").split()
        for name in marked:
            self.attributes.append(collapse(attrs.get(name) or ""))
        for name in SPOKEN_ATTRIBUTES:
            if name not in marked and LETTER.search(attrs.get(name) or "") and not self._translated_above():
                self.unmarked.append(f'<{tag} {name}="{attrs[name]}">')
        if marked or "data-i18n" in attrs or "data-i18n-html" in attrs:
            self.last_marked = self.step
        if tag not in VOID_ELEMENTS:
            self.stack.append({"tag": tag, "attrs": attrs, "text": [], "inside": 0,
                               "markup": [], "step": self.step})

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID_ELEMENTS:
            self.handle_endtag(tag)

    def _translated_above(self):
        """Whether the open elements include one whose whole content is translated or set aside."""
        return any("data-i18n-html" in element["attrs"] or "data-i18n-skip" in element["attrs"]
                   for element in self.stack)

    def handle_data(self, data):
        if not self.stack:
            return
        element = self.stack[-1]
        element["text"].append(data)
        if element["tag"] in ("script", "style") or not LETTER.search(data):
            return
        if "data-i18n" in element["attrs"] or self._translated_above():
            return
        self.unmarked.append(f'<{element["tag"]}> {collapse(data)}')

    def handle_endtag(self, tag):
        if not any(element["tag"] == tag for element in self.stack):
            return
        while self.stack:
            element = self.stack.pop()
            self._closed(element)
            if element["tag"] == tag:
                break

    def _closed(self, element):
        attrs, text = element["attrs"], collapse("".join(element["text"]))
        if "data-i18n" in attrs:
            if element["inside"]:
                self.mixed.append(f'<{element["tag"]}> {text}')
            elif text:
                self.texts.append((text, attrs["data-i18n"] or ""))
        if "data-i18n-html" in attrs:
            self.fragments[attrs["data-i18n-html"]] = element["markup"]
        if element["tag"] == "script":
            self.scripts.append((element["step"], attrs.get("src"), text))


def markup_of(html: str):
    """The elements of a piece of markup, in order, as PageReader records them."""
    reader = PageReader()
    reader.feed(f'<div data-i18n-html="x">{html}</div>')
    reader.close()
    return reader.fragments["x"]


def read_page(path: Path) -> PageReader:
    reader = PageReader()
    reader.feed(path.read_text(encoding="utf-8"))
    reader.close()
    return reader


# ── Reading a script ───────────────────────────────────────────────────────

def _literal(source: str, at: int):
    """Read one argument that is text only: literals joined with `+`.

    Returns:
        `(text, position after it)`, or `(None, at)` when the argument is
        anything else (a name, a call, a template with `${...}`).
    """
    parts = []
    while True:
        while at < len(source) and source[at].isspace():
            at += 1
        quote = source[at] if at < len(source) else ""
        if quote not in "\"'`" or not quote:
            return None, at
        end = at + 1
        while end < len(source) and source[end] != quote:
            end += 2 if source[end] == "\\" else 1
        body = source[at + 1:end]
        if quote == "`" and "${" in body:
            return None, at
        parts.append(re.sub(r"\\(.)", lambda m: {"n": "\n"}.get(m.group(1), m.group(1)), body))
        at = end + 1
        while at < len(source) and source[at].isspace():
            at += 1
        if at < len(source) and source[at] == "+":
            at += 1
            continue
        return "".join(parts), at


def script_texts(source: str):
    """The English texts a script hands to `I18n` as literals.

    Returns:
        A list of the entries each call needs: `[text]` for `t` and `key`,
        `[text|context, text]` for `tc` (either will do), and one list per
        form for `tn`. A call whose text is not a literal (a name, a table
        lookup) is not listed: the table it reads from is marked with
        `I18n.key`.
    """
    names = {name: kind for name, kind in re.findall(r"const (\w+) = I18n\.(?:site\.)?(t|tc|tn|key);", source)}
    alias = "|".join(sorted(names)) or "(?!)"
    found = []
    for match in re.finditer(rf"(?:\bI18n\.(?:site\.)?(t|tc|tn|key)|(?<![\w$.])({alias}))\(", source):
        kind = match.group(1) or names[match.group(2)]
        first, at = _literal(source, match.end())
        if first is None:
            continue
        if kind in ("t", "key"):
            found.append([first])
            continue
        if source[at:at + 1] != ",":
            continue
        second, _ = _literal(source, at + 1)
        if second is None:
            continue
        if kind == "tc":
            found.append([f"{second}|{first}", second])
        else:
            found.extend([[first], [second]])
    return found


def scripts_of(page: PageReader):
    """The project's scripts a page runs: those it names, and those they import."""
    waiting = [src for _, src, _ in page.scripts if src and src.startswith("js/")]
    seen = []
    while waiting:
        name = waiting.pop(0)
        path = FRONTEND / name
        if name in seen or not path.is_file():
            continue
        seen.append(name)
        source = path.read_text(encoding="utf-8")
        waiting += [f"js/{other}" for other in re.findall(r'from\s+"\./([\w./-]+\.js)"', source)]
        waiting += re.findall(r'new URL\("(js/[\w./-]+\.js)"', source)
    return seen


# ── Reading the backend's messages ─────────────────────────────────────────

def _message_text(node, constants):
    """A message as text, with a sample value where the code puts a value in."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    if isinstance(node, ast.JoinedStr):
        parts = []
        for value in node.values:
            if isinstance(value, ast.Constant):
                parts.append(value.value)
            else:
                name = value.value.id if isinstance(value.value, ast.Name) else ""
                parts.append(SAMPLE_VALUES.get(name, SAMPLE_DEFAULT))
        return "".join(parts)
    return None


def backend_messages():
    """A sample of every message the account code can answer with."""
    found = set()
    for name in MESSAGE_SOURCES:
        tree = ast.parse((BACKEND / name).read_text(encoding="utf-8"))
        constants = {}
        for node in tree.body:
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                text = _message_text(node.value, {})
                if text is not None:
                    constants[node.targets[0].id] = text
        for node in ast.walk(tree):
            candidates = []
            if isinstance(node, ast.Dict):
                candidates = [value for key, value in zip(node.keys, node.values)
                              if isinstance(key, ast.Constant) and key.value == "error"]
            elif (isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call)
                  and getattr(node.exc.func, "id", "") == "ValueError" and node.exc.args):
                candidates = [node.exc.args[0]]
            for candidate in candidates:
                text = _message_text(candidate, constants)
                if text:
                    found.add(text)
    return found


def backend_texts_of_the_map():
    """The texts the backend sends with the grid and the reports, which the map page shows.

    The page puts them into Greek as they arrive (`translateDefinition` in
    js/map.js, `translateMeasures` in js/crowdmap.js), so no script names
    them: they are read here from where the backend keeps them.
    """
    texts = {grid_frames.ESTIMATE_NOTE, regions.NOTE, *grid_frames.SOURCES, *grid_frames.SCALE_SOURCES.values()}
    texts.update(scale["source"] for scale in grid_frames.CLASS_SCALES.values())
    for variable in grid_frames.VARIABLES.values():
        texts.add(variable["label"])
        if variable["group"] == "pollen":
            texts.add(re.sub(r" pollen.*$", "", variable["label"]))     # the name on its chip
        if LETTER.search(re.sub(r"[μµ]g|m³|°C", "", variable["unit"])):
            texts.add(variable["unit"])
    for category in grid_frames.CATEGORIES:
        texts.update((category["label"], category["description"]))
    texts.update(crowd_map.MEASURE_LABELS.values())
    membership = json.loads((BACKEND / "app" / "data" / "greece_regions.json").read_text(encoding="utf-8"))
    texts.add(membership["attribution"])
    return texts


def backend_texts_of_myhealth():
    """The texts the backend sends to the myHealth page, which shows them.

    The page puts them into Greek as they arrive (`translateStatus` in
    js/health.js, `named` in js/correlations.js, the catalogue in
    js/profile.js, the measures in js/symptoms.js and js/ownmap.js), so no
    script names them: they are read here from where the backend keeps them.
    A name that is written the same in Greek (PM10) needs no entry.
    """
    texts = {health_status.NOTE, *health_status.SOURCES, *crowd_map.MEASURE_LABELS.values()}
    for variable in correlation.ENV_VARIABLES.values():
        texts.add(variable["label"])
    for allergen in ALLERGENS.values():
        texts.update((allergen["label"], allergen["season"]))
    for meta in list(correlation.ENV_VARIABLES.values()) + list(ALLERGENS.values()):
        if LETTER.search(re.sub(r"[μµ]g|m³|°C", "", meta["unit"])):
            texts.add(meta["unit"])
    texts.update(f"{word}|severity" for word in SEVERITY_LEVELS.values())
    return texts - SAME_IN_GREEK


# ── The tests ──────────────────────────────────────────────────────────────

@unittest.skipIf(FRONTEND is None, "the frontend is not beside the backend here")
class FrontendLanguagesTest(unittest.TestCase):
    """The pages, the scripts and the Greek tables, read once for all tests."""

    @classmethod
    def setUpClass(cls):
        cls.tables = {}                      # js/lang/x.js -> (texts, messages)
        for path in sorted((FRONTEND / "js" / "lang").glob("el*.js")):
            cls.tables[f"js/lang/{path.name}"] = read_tables(path)
        cls.pages = {}                       # page -> PageReader, for the pages with the language module
        for path in sorted(FRONTEND.glob("*.html")):
            page = read_page(path)
            if any(src == "js/i18n.js" for _, src, _ in page.scripts):
                cls.pages[path.name] = page
        cls.translated = {name: page for name, page in cls.pages.items()
                          if any(text == "I18n.apply();" for _, _, text in page.scripts)}
        cls.messages = {}
        for _, messages in cls.tables.values():
            cls.messages.update(messages)

    def greek_of(self, page: PageReader):
        """The Greek a page has: the tables it loads, as one."""
        greek = {}
        for _, src, _ in page.scripts:
            if src in self.tables:
                greek.update(self.tables[src][0])
                greek.update(self.tables[src][1])
        return greek

    def all_greek(self):
        greek = {}
        for texts, messages in self.tables.values():
            greek.update(texts)
            greek.update(messages)
        return greek


class TablesTest(FrontendLanguagesTest):

    def test_there_are_tables_and_translated_pages(self):
        self.assertIn("js/lang/el.js", self.tables)
        for name in ("login.html", "report.html", "index.html", "myhealth.html", "news.html"):
            self.assertIn(name, self.translated)

    def test_an_entry_is_written_once(self):
        seen = {}
        for name, (texts, messages) in self.tables.items():
            for entry in list(texts) + list(messages):
                self.assertNotIn(entry, seen, f"{entry!r} is in {name} and in {seen.get(entry)}")
                seen[entry] = name

    def test_greek_keeps_the_values_of_the_english(self):
        for entry, greek in self.all_greek().items():
            if entry.startswith("@"):
                continue
            self.assertEqual(sorted(PLACE.findall(entry)), sorted(PLACE.findall(greek)), entry)

    def test_greek_keeps_the_markup_of_the_english(self):
        for entry, greek in self.all_greek().items():
            if not entry.startswith("@"):
                self.assertEqual(TAG.findall(entry), TAG.findall(greek), entry)

    def test_greek_is_greek(self):
        for entry, greek in self.all_greek().items():
            if entry in SAME_IN_GREEK:
                self.assertEqual(greek, entry)
            elif LETTER.search(PLACE.sub("", entry)):     # an entry of values only has no words to check
                self.assertRegex(greek, GREEK_LETTER, entry)

    def test_greek_has_no_raised_dot(self):
        # The raised dot (ano teleia) is not used to join clauses in this
        # project's Greek. Between two spaces the same sign is the pages'
        # separator ("Grid cell · centre 38.05°N"), as in English.
        for entry, greek in self.all_greek().items():
            self.assertNotRegex(greek, r"(?<! )[\u00b7\u0387]|[\u00b7\u0387](?! )", entry)


class PagesTest(FrontendLanguagesTest):

    def test_the_language_module_comes_before_the_scripts_that_use_it(self):
        for path in sorted(FRONTEND.glob("*.html")):
            page = self.pages.get(path.name) or read_page(path)
            sources = [src for _, src, _ in page.scripts if src]
            users = [src for src in sources if src in ("js/navbar.js", "js/api.js")]
            if not users:
                continue
            first = min(sources.index(src) for src in users)
            for needed in ("js/i18n.js", "js/lang/el.js"):
                self.assertIn(needed, sources[:first], f"{path.name} runs {users[0]} before {needed}")
            self.assertLess(sources.index("js/i18n.js"), sources.index("js/lang/el.js"), path.name)

    def test_a_translated_page_is_translated_before_its_scripts_read_it(self):
        for name, page in self.translated.items():
            applied = next(step for step, _, text in page.scripts if text == "I18n.apply();")
            self.assertGreater(applied, page.last_marked, f"{name}: text is marked after I18n.apply()")
            for step, src, _ in page.scripts:
                if src and src.startswith("js/") and "/lang/" not in src and src not in ("js/i18n.js", "js/navbar.js"):
                    self.assertGreater(step, applied, f"{name}: {src} runs before I18n.apply()")

    def test_a_translated_page_has_no_text_left_unmarked(self):
        for name, page in self.translated.items():
            self.assertEqual(page.unmarked, [], name)

    def test_a_marked_element_holds_text_only(self):
        for name, page in self.translated.items():
            self.assertEqual(page.mixed, [], f"{name}: use data-i18n-html for an element with markup inside")

    def test_every_marked_text_has_greek(self):
        for name, page in self.translated.items():
            greek = self.greek_of(page)
            for text, context in page.texts:
                self.assertTrue(text in greek or f"{text}|{context}" in greek, f"{name}: {text!r}")
            for value in page.attributes:
                self.assertIn(value, greek, name)

    def test_marked_markup_has_greek_with_the_same_elements(self):
        for name, page in self.translated.items():
            greek = self.greek_of(page)
            for fragment, markup in page.fragments.items():
                self.assertIn(f"@{fragment}", greek, name)
                self.assertEqual(markup_of(greek[f"@{fragment}"]), markup, f"{name}: @{fragment}")

    def test_every_text_a_script_writes_has_greek(self):
        for name, page in self.pages.items():
            greek = self.greek_of(page)
            for script in scripts_of(page):
                if script == "js/i18n.js" or "/lang/" in script:
                    continue
                source = (FRONTEND / script).read_text(encoding="utf-8")
                for forms in script_texts(source):
                    self.assertTrue(any(form in greek for form in forms), f"{name}, {script}: {forms[-1]!r}")


class SharedNamesTest(FrontendLanguagesTest):

    def test_every_city_has_its_name_and_its_place_phrase(self):
        greek = self.tables["js/lang/el.js"][0]
        for city in GREEK_CITIES:
            self.assertIn(city, greek)
            self.assertIn(f"in {city}", greek)

    def test_every_factor_has_greek(self):
        greek = self.tables["js/lang/el.js"][0]
        for allergen in ALLERGENS.values():
            self.assertIn(allergen["label"], greek)

    def test_what_the_backend_sends_to_the_map_has_greek(self):
        greek = self.greek_of(self.pages["index.html"])
        for text in sorted(backend_texts_of_the_map()):
            self.assertIn(text, greek)

    def test_what_the_backend_sends_to_myhealth_has_greek(self):
        greek = self.greek_of(self.pages["myhealth.html"])
        for text in sorted(backend_texts_of_myhealth()):
            self.assertIn(text, greek)

    def test_the_map_engine_texts_are_texts_of_the_engine(self):
        engine = (FRONTEND / "vendor" / "maplibre-gl" / "maplibre-gl.esm.js").read_text(encoding="utf-8")
        entries = [entry for entry in self.tables["js/lang/el.js"][0] if entry.startswith("MapLibre:")]
        self.assertTrue(entries)
        for entry in entries:
            self.assertIn(f'"{entry.split(":", 1)[1]}":', engine, entry)


class MessagesTest(FrontendLanguagesTest):

    def test_the_account_messages_of_the_backend_have_greek(self):
        samples = backend_messages()
        self.assertGreater(len(samples), 12)
        for sample in sorted(samples):
            translation, _ = translate_message(sample, {}, self.messages)
            self.assertIsNotNone(translation, sample)
            self.assertRegex(translation, GREEK_LETTER, sample)
            for number in re.findall(r"\d+", sample):
                self.assertIn(number, translation, sample)

    def test_one_minute_is_said_in_the_singular(self):
        translation, _ = translate_message("Too many attempts. Please try again in 1 minute.", {}, self.messages)
        self.assertEqual(translation, "Πάρα πολλές προσπάθειες. Δοκιμάστε ξανά σε 1 λεπτό.")
        translation, _ = translate_message("Too many attempts. Please try again in 12 minutes.", {}, self.messages)
        self.assertEqual(translation, "Πάρα πολλές προσπάθειες. Δοκιμάστε ξανά σε 12 λεπτά.")

    def test_the_messages_of_the_api_script_have_greek(self):
        source = (FRONTEND / "js" / "api.js").read_text(encoding="utf-8")
        self.assertIn('I18n.message("Could not reach the server. Check your connection and try again.")', source)
        self.assertIn("I18n.message(body.error || `Request failed (HTTP ${res.status}).`)", source)
        for sample in API_MESSAGES:
            translation, _ = translate_message(sample, {}, self.messages)
            self.assertIsNotNone(translation, sample)

    def test_every_request_names_the_language_for_the_emails(self):
        """The backend writes its emails in the language of the request (app/utils/language.py)."""
        source = (FRONTEND / "js" / "api.js").read_text(encoding="utf-8")
        self.assertIn('"Accept-Language": I18n.lang', source)

    def test_a_message_the_tables_do_not_know_stays_as_it_came(self):
        self.assertEqual(translate_message("lat and lon must be numbers.", {}, self.messages), (None, None))


class LeftOversTest(FrontendLanguagesTest):

    def test_no_entry_is_left_over(self):
        """Every Greek entry is the Greek of a text that is still there."""
        used = set()
        for page in self.pages.values():
            for text, context in page.texts:
                used.update((text, f"{text}|{context}"))
            used.update(page.attributes)
            used.update(f"@{fragment}" for fragment in page.fragments)
            for script in scripts_of(page):
                source = (FRONTEND / script).read_text(encoding="utf-8")
                for forms in script_texts(source):
                    used.update(forms)
        for city in GREEK_CITIES:
            used.update((city, f"in {city}"))
        used.update(allergen["label"] for allergen in ALLERGENS.values())
        used.update(backend_texts_of_the_map())
        used.update(backend_texts_of_myhealth())
        for sample in list(backend_messages()) + list(API_MESSAGES) + [
                "Too many attempts. Please try again in 1 minute."]:
            used.add(translate_message(sample, {}, self.messages)[1])

        left = sorted(entry for entry in self.all_greek()
                      if entry not in used and not entry.startswith("MapLibre:"))
        self.assertEqual(left, [])


if __name__ == "__main__":
    unittest.main()
