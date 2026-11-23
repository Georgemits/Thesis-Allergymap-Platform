"""
Build the prefecture (νομός) layer of the allergen map.

The map can colour Greece prefecture by prefecture: one value per νομός, the
average of the grid cells that cover it. This script prepares everything
that view needs, once, from two published boundary files and the sampling
grid (``greece_grid.json``, see ``make_grid.py``):

* ``frontend/data/regions.geojson``: the polygons the page fills, one per
  prefecture, each grown a few kilometres into the sea (never into another
  prefecture or another country). The boundary files are generalised, so
  their coastline runs up to a kilometre or so inside or outside the real
  one; the page draws the sea on top of the fills, and the growth makes sure
  that no strip of real land is left uncoloured under it.
* ``frontend/data/region-borders.geojson``: the borders between prefectures
  as lines, each drawn once, with the level of the border (between two
  prefectures of one region, or between two regions).
* ``frontend/data/greece-outline.geojson``: the union of the grown polygons.
  The page uses its inverse to hide the parts of the square grid cells that
  hang over a neighbouring country.
* ``frontend/data/land.geojson``: the land of Greece and its neighbours
  around the map's extent, dissolved. Only used when the basemap's tiles
  cannot be loaded: the page then draws land and sea from this file.
* ``backend/app/data/greece_regions.json``: which grid cells make up each
  prefecture and what share of each cell lies in it. The backend averages a
  frame over these shares (``app/services/regions.py``).

Which units, and where the boundaries come from
-----------------------------------------------
The units are the 51 prefectures (νομοί) as they stood until 2010, which is
what people still mean by "νομός", plus Mount Athos, which belonged to no
prefecture. They are level 3 of the NUTS 2010 classification (codes EL111 to
EL434); later NUTS versions merge some prefectures and split Attica, so the
2010 version is the one that matches. Mount Athos is not a NUTS region: its
polygon is what the country outline has and the 51 regions do not.

Source: Eurostat/GISCO, NUTS 2010 and Countries 2010, generalised to
1:3 million, as published in the ``eurostat/Nuts2json`` repository
(``NUTS_SOURCE_URL``, ``COUNTRIES_SOURCE_URL``, pinned to one commit).
Conditions of use (https://ec.europa.eu/eurostat/web/gisco/geodata): the
data may be used for non-commercial purposes with the source acknowledged;
the notice "© EuroGeographics for the administrative boundaries" must be
visible wherever the boundaries are shown. The page shows it in the map's
attribution and every file written here carries it.

Usage (CLI):
    # Download the two source files (pinned commit) and write all outputs:
    python make_regions.py --download

    # From files already on disk:
    python make_regions.py --regions nutsrg_3.json --countries cntrg.json

Requires shapely (``pip install -r requirements-dev.txt``); like
``make_grid.py`` it is a development-time tool. Nothing at run time imports
it: the backend and the page only read the files it writes.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

try:
    import shapely
    from shapely.geometry import MultiLineString, MultiPolygon, Polygon, box, mapping, shape
    from shapely.ops import linemerge, polylabel, unary_union
except ImportError:  # pragma: no cover - reported to the user below
    shapely = None

MODULE_DIR = Path(__file__).resolve().parent

DEFAULT_GRID_PATH = MODULE_DIR / "greece_grid.json"
DEFAULT_FRONTEND_DIR = MODULE_DIR.parent / "frontend" / "data"
DEFAULT_BACKEND_PATH = MODULE_DIR.parent / "backend" / "app" / "data" / "greece_regions.json"

#: The commit of github.com/eurostat/Nuts2json the source files are read from.
NUTS2JSON_COMMIT = "8186be451525164ea24b43560cb943fda7c5520c"
_NUTS2JSON = f"https://raw.githubusercontent.com/eurostat/Nuts2json/{NUTS2JSON_COMMIT}/pub/v2/2010/4326/03M"
#: NUTS 2010, level 3, regions as polygons (properties ``id`` and ``na``).
NUTS_SOURCE_URL = f"{_NUTS2JSON}/nutsrg_3.json"
#: Countries 2010 as polygons (property ``id``, e.g. "EL", "TR").
COUNTRIES_SOURCE_URL = f"{_NUTS2JSON}/cntrg.json"

SOURCE = ("Eurostat/GISCO: NUTS 2010 level 3 (the 51 prefectures) and Countries 2010, "
          "generalised to 1:3 million, via github.com/eurostat/Nuts2json")
ATTRIBUTION = "Administrative boundaries: © EuroGeographics. Source: European Commission, Eurostat/GISCO"
LICENCE_NOTE = ("Non-commercial use with the source acknowledged "
                "(https://ec.europa.eu/eurostat/web/gisco/geodata).")

#: NUTS country prefix of Greece.
COUNTRY_PREFIX = "EL"
#: Code given to Mount Athos, which is not a NUTS region.
ATHOS_CODE = "EL-ATHOS"
#: Where Mount Athos lies (lon_min, lat_min, lon_max, lat_max); the part of
#: the country outline inside this box that no NUTS region covers is Athos.
ATHOS_BOX = (23.9, 40.05, 24.45, 40.5)
#: Smallest piece of "country minus regions" taken for Athos, in square
#: degrees. Everything smaller is a sliver between two generalisations.
ATHOS_MIN_AREA_DEG2 = 0.005

#: Land kept around Greece for the fallback basemap (lon_min, lat_min,
#: lon_max, lat_max): wide enough for the map's national view on any screen.
CONTEXT_BOX = (17.0, 32.5, 32.0, 44.0)

#: How far a prefecture is grown into the sea, in degrees (about 3 km), and
#: in how many rounds. Several small rounds share a strait between the two
#: prefectures facing each other instead of giving it to whichever is
#: processed first.
SEAWARD_GROWTH_DEG = 0.03
SEAWARD_GROWTH_STEPS = 3

#: Holes of at most this area (square degrees, about 20 km²) that the growth
#: leaves inside a unit are closed.
MAX_FILLED_HOLE_DEG2 = 0.002

#: Coordinate grid of the written geometry, in degrees (about 10 m).
PRECISION_DEG = 0.0001
COORDINATE_DECIMALS = 4

#: A cell belongs to a prefecture's list when at least this share of the
#: cell lies in it.
MIN_CELL_SHARE = 0.002
SHARE_DECIMALS = 3

#: English name, Greek name, and the NUTS 2 region of each prefecture.
#: The English names are the ones in common use (Attica, Euboea, ...), as the
#: rest of the interface uses "Athens" and "Patras"; ``name_latin`` in the
#: output keeps Eurostat's transliteration.
PREFECTURES = {
    "EL111": ("Evros", "Έβρος"),
    "EL112": ("Xanthi", "Ξάνθη"),
    "EL113": ("Rhodope", "Ροδόπη"),
    "EL114": ("Drama", "Δράμα"),
    "EL115": ("Kavala", "Καβάλα"),
    "EL121": ("Imathia", "Ημαθία"),
    "EL122": ("Thessaloniki", "Θεσσαλονίκη"),
    "EL123": ("Kilkis", "Κιλκίς"),
    "EL124": ("Pella", "Πέλλα"),
    "EL125": ("Pieria", "Πιερία"),
    "EL126": ("Serres", "Σέρρες"),
    "EL127": ("Chalkidiki", "Χαλκιδική"),
    "EL131": ("Grevena", "Γρεβενά"),
    "EL132": ("Kastoria", "Καστοριά"),
    "EL133": ("Kozani", "Κοζάνη"),
    "EL134": ("Florina", "Φλώρινα"),
    "EL141": ("Karditsa", "Καρδίτσα"),
    "EL142": ("Larissa", "Λάρισα"),
    "EL143": ("Magnesia", "Μαγνησία"),
    "EL144": ("Trikala", "Τρίκαλα"),
    "EL211": ("Arta", "Άρτα"),
    "EL212": ("Thesprotia", "Θεσπρωτία"),
    "EL213": ("Ioannina", "Ιωάννινα"),
    "EL214": ("Preveza", "Πρέβεζα"),
    "EL221": ("Zakynthos", "Ζάκυνθος"),
    "EL222": ("Corfu", "Κέρκυρα"),
    "EL223": ("Kefalonia", "Κεφαλληνία"),
    "EL224": ("Lefkada", "Λευκάδα"),
    "EL231": ("Aetolia-Acarnania", "Αιτωλοακαρνανία"),
    "EL232": ("Achaea", "Αχαΐα"),
    "EL233": ("Elis", "Ηλεία"),
    "EL241": ("Boeotia", "Βοιωτία"),
    "EL242": ("Euboea", "Εύβοια"),
    "EL243": ("Evrytania", "Ευρυτανία"),
    "EL244": ("Phthiotis", "Φθιώτιδα"),
    "EL245": ("Phocis", "Φωκίδα"),
    "EL251": ("Argolis", "Αργολίδα"),
    "EL252": ("Arcadia", "Αρκαδία"),
    "EL253": ("Corinthia", "Κορινθία"),
    "EL254": ("Laconia", "Λακωνία"),
    "EL255": ("Messenia", "Μεσσηνία"),
    "EL300": ("Attica", "Αττική"),
    "EL411": ("Lesbos", "Λέσβος"),
    "EL412": ("Samos", "Σάμος"),
    "EL413": ("Chios", "Χίος"),
    "EL421": ("Dodecanese", "Δωδεκάνησος"),
    "EL422": ("Cyclades", "Κυκλάδες"),
    "EL431": ("Heraklion", "Ηράκλειο"),
    "EL432": ("Lasithi", "Λασίθι"),
    "EL433": ("Rethymno", "Ρέθυμνο"),
    "EL434": ("Chania", "Χανιά"),
    ATHOS_CODE: ("Mount Athos", "Άγιον Όρος"),
}

#: NUTS 2 code -> (English, Greek) name of the region (περιφέρεια).
REGIONS = {
    "EL11": ("Eastern Macedonia and Thrace", "Ανατολική Μακεδονία και Θράκη"),
    "EL12": ("Central Macedonia", "Κεντρική Μακεδονία"),
    "EL13": ("Western Macedonia", "Δυτική Μακεδονία"),
    "EL14": ("Thessaly", "Θεσσαλία"),
    "EL21": ("Epirus", "Ήπειρος"),
    "EL22": ("Ionian Islands", "Ιόνια Νησιά"),
    "EL23": ("Western Greece", "Δυτική Ελλάδα"),
    "EL24": ("Central Greece", "Στερεά Ελλάδα"),
    "EL25": ("Peloponnese", "Πελοπόννησος"),
    "EL30": ("Attica", "Αττική"),
    "EL41": ("North Aegean", "Βόρειο Αιγαίο"),
    "EL42": ("South Aegean", "Νότιο Αιγαίο"),
    "EL43": ("Crete", "Κρήτη"),
    ATHOS_CODE: ("Mount Athos", "Άγιον Όρος"),
}


def _require_shapely() -> None:
    """Exit with a clear message when shapely is not installed."""
    if shapely is None:
        print("make_regions.py needs shapely: pip install -r requirements-dev.txt", file=sys.stderr)
        sys.exit(1)


def region_code(code: str) -> str:
    """The NUTS 2 region a prefecture belongs to.

    Examples:
        >>> region_code("EL232"), region_code("EL-ATHOS")
        ('EL23', 'EL-ATHOS')
    """
    return code if code == ATHOS_CODE else code[:4]


# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------

def polygons_of(geometry, min_area: float = 0.0):
    """The polygonal part of a geometry, repaired, as one MultiPolygon.

    The published files carry a few self-intersecting rings (a by-product of
    generalisation). ``make_valid`` repairs them but may hand back stray
    lines and points alongside the polygons; those are dropped here.

    Args:
        geometry: Any shapely geometry.
        min_area: Polygons at or below this area (square degrees) are left out.

    Returns:
        A MultiPolygon, empty when nothing polygonal is left.
    """
    found = []

    def collect(part):
        if part.geom_type == "Polygon":
            if not part.is_empty and part.area > min_area:
                found.append(part)
        elif part.geom_type in ("MultiPolygon", "GeometryCollection"):
            for child in part.geoms:
                collect(child)

    collect(shapely.make_valid(geometry))
    return MultiPolygon(found)


def _round_ring(ring) -> list:
    return [[round(x, COORDINATE_DECIMALS), round(y, COORDINATE_DECIMALS)] for x, y in ring.coords]


def geometry_json(geometry) -> dict:
    """GeoJSON geometry with coordinates rounded to `COORDINATE_DECIMALS`."""
    data = mapping(geometry)

    def rounded(value):
        if isinstance(value, (list, tuple)):
            if value and isinstance(value[0], (int, float)):
                return [round(value[0], COORDINATE_DECIMALS), round(value[1], COORDINATE_DECIMALS)]
            return [rounded(item) for item in value]
        return value

    return {"type": data["type"], "coordinates": rounded(data["coordinates"])}


def snap(geometry):
    """Put a polygonal geometry on the output coordinate grid, still valid."""
    return polygons_of(shapely.set_precision(geometry, PRECISION_DEG), min_area=PRECISION_DEG ** 2)


# ---------------------------------------------------------------------------
# Reading the sources
# ---------------------------------------------------------------------------

def load_prefectures(regions_path: Path, prefix: str = COUNTRY_PREFIX) -> dict:
    """Read the level-3 regions of one country from a Nuts2json GeoJSON file.

    Args:
        regions_path: ``nutsrg_3.json`` (properties ``id``, ``na``).
        prefix: Country prefix of the NUTS codes to keep.

    Returns:
        ``{code: {"geometry": MultiPolygon, "name_latin": str}}``.

    Raises:
        ValueError: If the file holds no region of that country, or a region
            that `PREFECTURES` does not name.
    """
    data = json.loads(Path(regions_path).read_text(encoding="utf-8"))
    found = {}
    for feature in data.get("features", []):
        properties = feature.get("properties") or {}
        code = properties.get("id") or ""
        if not code.startswith(prefix):
            continue
        found[code] = {
            "geometry": polygons_of(shape(feature["geometry"])),
            "name_latin": properties.get("na") or code,
        }
    if not found:
        raise ValueError(f"{regions_path}: no region with a code starting with {prefix!r}")
    unnamed = sorted(set(found) - set(PREFECTURES))
    if unnamed:
        raise ValueError(f"{regions_path}: regions without a name in PREFECTURES: {unnamed} "
                         "(is this the NUTS 2010 file?)")
    return found


def load_countries(countries_path: Path, context=CONTEXT_BOX) -> dict:
    """Read the country polygons that reach into the context box.

    Args:
        countries_path: ``cntrg.json`` (property ``id``).
        context: ``(lon_min, lat_min, lon_max, lat_max)``.

    Returns:
        ``{country code: MultiPolygon}``, each clipped to the box.
    """
    data = json.loads(Path(countries_path).read_text(encoding="utf-8"))
    frame = box(*context)
    found = {}
    for feature in data.get("features", []):
        code = (feature.get("properties") or {}).get("id")
        geometry = shape(feature["geometry"])
        if code and geometry.intersects(frame):
            clipped = polygons_of(polygons_of(geometry).intersection(frame))
            if not clipped.is_empty:
                found[code] = clipped
    return found


def mount_athos(country, prefectures: dict):
    """The polygon of Mount Athos: country outline minus the NUTS regions.

    Args:
        country: The country polygon of Greece.
        prefectures: From `load_prefectures`.

    Returns:
        A MultiPolygon, empty when the outline holds nothing more than the
        regions there (a test geometry, or a source that includes Athos).
    """
    covered = unary_union([entry["geometry"] for entry in prefectures.values()])
    left_over = polygons_of(country.difference(covered).intersection(box(*ATHOS_BOX)),
                            min_area=ATHOS_MIN_AREA_DEG2)
    if left_over.is_empty:
        return left_over
    # Shave off the slivers that cling to it where two coastlines disagree.
    return polygons_of(left_over.buffer(-0.002).buffer(0.002), min_area=ATHOS_MIN_AREA_DEG2)


# ---------------------------------------------------------------------------
# Growing into the sea
# ---------------------------------------------------------------------------

def fill_small_holes(geometry, max_area: float, keep_clear_of=None):
    """Close the small holes of a polygonal geometry.

    Growing a coastline outwards leaves pinholes where two arms of the
    growth meet around a patch of sea. They carry no meaning and cost
    vertices, so they are filled. A hole is left alone when it is large, or
    when `keep_clear_of` (the other units) reaches into it: that hole is
    where another unit's island lies.

    Args:
        geometry: A MultiPolygon.
        max_area: Holes of at most this area (square degrees) are filled.
        keep_clear_of: Geometry no filled hole may touch, or None.

    Returns:
        A MultiPolygon.
    """
    parts = []
    for part in geometry.geoms:
        holes = []
        for ring in part.interiors:
            hole = Polygon(ring)
            if hole.area > max_area or (keep_clear_of is not None and hole.intersects(keep_clear_of)):
                holes.append(ring)
        parts.append(Polygon(part.exterior, holes))
    return MultiPolygon(parts)


def grow_seaward(units: dict, land, distance: float = SEAWARD_GROWTH_DEG,
                 steps: int = SEAWARD_GROWTH_STEPS) -> dict:
    """Grow every unit into the sea next to it, and nowhere else.

    Args:
        units: ``{code: MultiPolygon}``, the units as published.
        land: Everything that is land (these units and the neighbouring
            countries); growth never enters it.
        distance: How far to grow, in degrees.
        steps: Rounds the growth is done in. In each round every unit takes
            the sea within ``distance / steps`` of itself that no other unit
            has taken yet, so two units facing each other across a strait
            meet roughly in the middle.

    Returns:
        ``{code: MultiPolygon}``: each unit with its strip of sea, snapped to
        the output coordinate grid. The units still do not overlap.
    """
    codes = sorted(units)
    territory = unary_union([units[code] for code in codes])
    # Mitre joins throughout: the outer edge lies in the sea and is never
    # seen, so it does not need the vertices a round join would add. The
    # sea is taken wider than the growth so that its own edge is not what
    # bounds the result.
    sea = polygons_of(
        territory.buffer(distance * 3, join_style="mitre", mitre_limit=2.0).difference(land))
    grown = {code: units[code] for code in codes}
    delta = distance / steps
    for _ in range(steps):
        taken = unary_union(list(grown.values()))
        for code in codes:
            reach = grown[code].buffer(delta, join_style="mitre", mitre_limit=2.0).intersection(sea)
            fresh = reach.difference(taken)
            if fresh.is_empty:
                continue
            grown[code] = polygons_of(unary_union([grown[code], fresh]))
            taken = unary_union([taken, fresh])

    result = {}
    for code in codes:
        others = unary_union([grown[other] for other in codes if other != code])
        closed = fill_small_holes(grown[code], MAX_FILLED_HOLE_DEG2, keep_clear_of=others)
        result[code] = snap(closed)
    return result


def outline_of(grown: dict):
    """The union of the grown units, without holes."""
    merged = polygons_of(unary_union(list(grown.values())))
    return MultiPolygon([Polygon(part.exterior) for part in merged.geoms])


# ---------------------------------------------------------------------------
# Borders and label points
# ---------------------------------------------------------------------------

def shared_borders(units: dict) -> list:
    """The border between every two adjacent units, as lines.

    Args:
        units: ``{code: MultiPolygon}``, the units as published (their
            shared edges coincide vertex for vertex).

    Returns:
        ``[{"a": code, "b": code, "kind": "prefecture" | "region",
        "geometry": LineString or MultiLineString}, ...]``, each pair once,
        `a` before `b`. ``kind`` is "region" when the two units belong to
        different NUTS 2 regions.
    """
    codes = sorted(units)
    geometries = [units[code] for code in codes]
    tree = shapely.STRtree(geometries)
    borders = []
    for index, code in enumerate(codes):
        for other in sorted(tree.query(geometries[index], predicate="intersects")):
            if other <= index:
                continue
            common = geometries[index].boundary.intersection(geometries[other].boundary)
            lines = [part for part in getattr(common, "geoms", [common])
                     if part.geom_type in ("LineString", "MultiLineString") and part.length > 0]
            if not lines:
                continue
            flat = []
            for part in lines:
                flat.extend(part.geoms if part.geom_type == "MultiLineString" else [part])
            merged = linemerge(MultiLineString(flat)) if len(flat) > 1 else flat[0]
            borders.append({
                "a": code,
                "b": codes[other],
                "kind": "prefecture" if region_code(code) == region_code(codes[other]) else "region",
                "geometry": merged,
            })
    return borders


def label_point(geometry) -> list:
    """Where a unit's name is best placed: well inside its largest part.

    Returns:
        ``[lon, lat]``, rounded.
    """
    largest = max(geometry.geoms, key=lambda part: part.area)
    try:
        point = polylabel(largest, tolerance=0.01)
    except Exception:  # noqa: BLE001 - polylabel can fail on degenerate shapes
        point = largest.representative_point()
    return [round(point.x, COORDINATE_DECIMALS), round(point.y, COORDINATE_DECIMALS)]


# ---------------------------------------------------------------------------
# Grid cells per unit
# ---------------------------------------------------------------------------

def cell_shares(grid: dict, units: dict) -> tuple[dict, list]:
    """What share of each grid cell lies in each unit.

    Args:
        grid: The grid definition (``greece_grid.json``).
        units: ``{code: MultiPolygon}``, the units as published (land only,
            so the share is the share of the cell that is this unit's land).

    Returns:
        ``(shares, dominant)``: `shares` is ``{code: [[cell index, share],
        ...]}`` with shares of at least `MIN_CELL_SHARE`, cell indexes
        ascending; `dominant` lists, for every cell in grid order, the code
        of the unit holding most of it, or None for a cell no unit reaches
        (an islet too small for the boundary file).
    """
    size = grid["cell_size_deg"]
    codes = sorted(units)
    geometries = [units[code] for code in codes]
    tree = shapely.STRtree(geometries)
    shares = {code: [] for code in codes}
    dominant = []
    cell_area = size * size
    for index, cell in enumerate(grid["cells"]):
        south = grid["lat_min"] + cell[0] * size
        west = grid["lon_min"] + cell[1] * size
        square = box(west, south, west + size, south + size)
        best_code, best_share = None, 0.0
        for position in tree.query(square, predicate="intersects"):
            share = geometries[position].intersection(square).area / cell_area
            if share < MIN_CELL_SHARE:
                continue
            share = round(min(1.0, share), SHARE_DECIMALS)
            shares[codes[position]].append([index, share])
            if share > best_share:
                best_code, best_share = codes[position], share
        dominant.append(best_code)
    return shares, dominant


def area_km2(grid: dict, cells: list) -> float:
    """Land area a unit's cell shares add up to, in square kilometres."""
    size = grid["cell_size_deg"]
    km_per_degree = 111.195
    total = 0.0
    for index, share in cells:
        latitude = grid["lat_min"] + (grid["cells"][index][0] + 0.5) * size
        total += share * (size * km_per_degree) ** 2 * math.cos(math.radians(latitude))
    return round(total, 1)


# ---------------------------------------------------------------------------
# Outputs
# ---------------------------------------------------------------------------

def build(regions_path: Path, countries_path: Path, grid_path: Path = DEFAULT_GRID_PATH) -> dict:
    """Compute every output from the source files.

    Args:
        regions_path: ``nutsrg_3.json`` of NUTS 2010.
        countries_path: ``cntrg.json`` of the same release.
        grid_path: The sampling grid.

    Returns:
        ``{"regions", "borders", "outline", "land", "membership"}``: the four
        GeoJSON documents for the frontend and the membership document for
        the backend, ready for `json.dump`.
    """
    _require_shapely()
    grid = json.loads(Path(grid_path).read_text(encoding="utf-8"))
    prefectures = load_prefectures(regions_path)
    countries = load_countries(countries_path)
    if COUNTRY_PREFIX not in countries:
        raise ValueError(f"{countries_path}: no country {COUNTRY_PREFIX!r} in the context box")

    units = {code: entry["geometry"] for code, entry in prefectures.items()}
    latin = {code: entry["name_latin"] for code, entry in prefectures.items()}
    athos = mount_athos(countries[COUNTRY_PREFIX], prefectures)
    if not athos.is_empty:
        units[ATHOS_CODE] = athos
        latin[ATHOS_CODE] = "Agion Oros"

    codes = sorted(units)
    land = polygons_of(unary_union(list(units.values()) + list(countries.values())))
    grown = grow_seaward(units, land)
    shares, dominant = cell_shares(grid, units)
    generated = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    header = {"source": SOURCE, "attribution": ATTRIBUTION, "licence": LICENCE_NOTE,
              "generated_at": generated}

    def properties(code: str) -> dict:
        name, name_el = PREFECTURES[code]
        region, region_el = REGIONS[region_code(code)]
        return {"code": code, "name": name, "name_el": name_el, "name_latin": latin[code],
                "region_code": region_code(code), "region": region, "region_el": region_el,
                "label": label_point(units[code])}

    regions_doc = {
        "type": "FeatureCollection", "name": "greece_prefectures", **header,
        "note": "Polygons are grown about 3 km into the sea so that the real coastline, "
                "drawn on top by the map, never leaves land uncoloured. Feature ids are "
                "positions in the backend's region list.",
        "features": [
            {"type": "Feature", "id": position, "properties": properties(code),
             "geometry": geometry_json(grown[code])}
            for position, code in enumerate(codes)
        ],
    }
    borders_doc = {
        "type": "FeatureCollection", "name": "greece_prefecture_borders", **header,
        "features": [
            {"type": "Feature",
             "properties": {"a": border["a"], "b": border["b"], "kind": border["kind"]},
             "geometry": geometry_json(border["geometry"])}
            for border in shared_borders(units)
        ],
    }
    outline_doc = {
        "type": "FeatureCollection", "name": "greece_outline", **header,
        "features": [{"type": "Feature", "properties": {"name": "Greece, grown 3 km into the sea"},
                      "geometry": geometry_json(outline_of(grown))}],
    }
    land_doc = {
        "type": "FeatureCollection", "name": "land_around_greece", **header,
        "features": [{"type": "Feature", "properties": {"name": "Land"},
                      "geometry": geometry_json(snap(land))}],
    }
    membership_doc = {
        "grid_id": grid["grid_id"],
        "n_cells": len(grid["cells"]),
        **header,
        "units": "The 51 prefectures (NUTS 2010 level 3) and Mount Athos",
        "cells_format": "[cell index in the grid's cell order, share of the cell that is "
                        "this prefecture's land]",
        "regions": [
            {**{key: value for key, value in properties(code).items()},
             "area_km2": area_km2(grid, shares[code]),
             "cells": shares[code]}
            for code in codes
        ],
        "cell_region": [None if code is None else codes.index(code) for code in dominant],
    }
    return {"regions": regions_doc, "borders": borders_doc, "outline": outline_doc,
            "land": land_doc, "membership": membership_doc}


def write_outputs(outputs: dict, frontend_dir: Path = DEFAULT_FRONTEND_DIR,
                  backend_path: Path = DEFAULT_BACKEND_PATH) -> dict:
    """Write the five files; returns ``{path: bytes written}``."""
    frontend_dir = Path(frontend_dir)
    backend_path = Path(backend_path)
    frontend_dir.mkdir(parents=True, exist_ok=True)
    backend_path.parent.mkdir(parents=True, exist_ok=True)
    targets = {
        frontend_dir / "regions.geojson": outputs["regions"],
        frontend_dir / "region-borders.geojson": outputs["borders"],
        frontend_dir / "greece-outline.geojson": outputs["outline"],
        frontend_dir / "land.geojson": outputs["land"],
        backend_path: outputs["membership"],
    }
    written = {}
    for path, document in targets.items():
        text = json.dumps(document, ensure_ascii=False, separators=(",", ":"))
        path.write_text(text + "\n", encoding="utf-8")
        written[str(path)] = len(text.encode("utf-8")) + 1
    return written


def download(url: str, target: Path) -> Path:
    """Fetch one source file (development-time; needs `requests`)."""
    import requests

    response = requests.get(url, timeout=120)
    response.raise_for_status()
    target.write_bytes(response.content)
    return target


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build the prefecture layer of the allergen map from Eurostat/GISCO "
                    "NUTS 2010 boundaries and the sampling grid.")
    parser.add_argument("--regions", type=Path, help="nutsrg_3.json (NUTS 2010, level 3, EPSG:4326)")
    parser.add_argument("--countries", type=Path, help="cntrg.json of the same release")
    parser.add_argument("--download", action="store_true",
                        help="Download both files from the pinned Nuts2json commit")
    parser.add_argument("--grid", type=Path, default=DEFAULT_GRID_PATH,
                        help="The sampling grid (default: greece_grid.json)")
    parser.add_argument("--frontend-out", type=Path, default=DEFAULT_FRONTEND_DIR,
                        help="Directory for the four GeoJSON files (default: ../frontend/data)")
    parser.add_argument("--backend-out", type=Path, default=DEFAULT_BACKEND_PATH,
                        help="Path of the membership file "
                             "(default: ../backend/app/data/greece_regions.json)")
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    _require_shapely()
    if args.download:
        folder = Path(tempfile.mkdtemp(prefix="nuts2010_"))
        print(f"Downloading the boundary files into {folder} ...")
        regions_path = download(NUTS_SOURCE_URL, folder / "nutsrg_3.json")
        countries_path = download(COUNTRIES_SOURCE_URL, folder / "cntrg.json")
    elif args.regions and args.countries:
        regions_path, countries_path = args.regions, args.countries
    else:
        print("Give --download, or both --regions and --countries.", file=sys.stderr)
        sys.exit(1)

    outputs = build(regions_path, countries_path, args.grid)
    written = write_outputs(outputs, args.frontend_out, args.backend_out)
    membership = outputs["membership"]
    unplaced = sum(1 for value in membership["cell_region"] if value is None)
    print(f"{len(membership['regions'])} units, {len(outputs['borders']['features'])} borders; "
          f"{membership['n_cells'] - unplaced} of {membership['n_cells']} cells lie in a unit "
          f"({unplaced} hold only sea or islets the boundary file leaves out).")
    for path, size in written.items():
        print(f"  {size / 1024:7.1f} KB  {path}")


if __name__ == "__main__":
    main()
