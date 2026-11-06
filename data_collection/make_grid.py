"""
Build the Greece-wide sampling grid for the allergen heatmap.

The landing map colours the whole Greek territory by allergen concentration.
The underlying data is the CAMS European air-quality model served by
Open-Meteo, whose native resolution is 0.1 degrees (about 11 km x 9 km over
Greece). This script lays a regular 0.1-degree grid over the country and keeps
every cell that touches Greek land, plus a ring of neighbouring sea cells so
that the on-screen interpolation has a value on every side of a coastline.
The result, ``greece_grid.json``, is committed and read by
``grid_fetcher.py``; the grid never changes between runs, so the stored
frames of different days line up cell for cell.

The grid is aligned with the model's: the CAMS grid points lie on multiples
of 0.1 degrees (the first pass, with cell centres at x.x5, came back with
every model point 7 km from the centre it was asked for, the half diagonal
of a cell), so the extent starts at 34.65 N, 19.25 E and the cell centres
fall on 34.7, 34.8, ... and 19.3, 19.4, .... Each cell of this grid is then
one cell of the model, with no resampling in between.

Boundary source: Natural Earth 1:10m, public domain
(https://www.naturalearthdata.com/). Natural Earth's admin-0 polygon of
Greece leaves out the smallest islands (Kastellorizo, Agathonisi,
Farmakonisi, Othonoi, ...), which are drawn in its separate *minor islands*
layer without a country attribute. ``select_greek_minor_islands`` picks the
ones that belong to Greece: every minor island within 0.5 degrees of the
Greek polygon that is not hugging the Turkish or Albanian coast, plus the
Kastellorizo group, which lies 2 km off Turkey and would otherwise be lost.
The merged boundary is also written out for the frontend, which clips the
heatmap to it.

Usage (CLI):
    # From the two Natural Earth GeoJSON files (download from
    # https://github.com/nvkelso/natural-earth-vector/tree/master/geojson):
    python make_grid.py --countries ne_10m_admin_0_countries.geojson \\
        --minor-islands ne_10m_minor_islands.geojson \\
        --boundary-out ../frontend/data/greece.geojson --grid-out greece_grid.json

    # Regenerate the grid from the committed boundary file:
    python make_grid.py --boundary ../frontend/data/greece.geojson --grid-out greece_grid.json

Requires shapely (``pip install -r requirements-dev.txt``); it is a
development-time tool, the collector itself only reads the JSON it writes.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

try:
    from shapely.geometry import box, mapping, shape
    from shapely.ops import unary_union
    from shapely.prepared import prep
except ImportError:  # pragma: no cover - reported to the user below
    shape = None

MODULE_DIR = Path(__file__).resolve().parent

#: Default output: the grid the collector reads.
DEFAULT_GRID_PATH = MODULE_DIR / "greece_grid.json"
#: Default boundary output: what the frontend clips the heatmap to.
DEFAULT_BOUNDARY_PATH = MODULE_DIR.parent / "frontend" / "data" / "greece.geojson"

#: Identifier stored with every frame; bump it if the grid definition changes.
#: v1 had its centres at x.x5, half a cell off the model's points.
GRID_ID = "greece_0.1deg_v2"

#: CAMS European air-quality model resolution, in degrees.
CELL_SIZE_DEG = 0.1

#: Sea cells kept around the coast, as a distance from land in degrees. One
#: cell is enough for bilinear interpolation to reach every shoreline.
COASTAL_BUFFER_DEG = 0.1

#: Grid extent (lat_min, lon_min, lat_max, lon_max): mainland, the Ionian and
#: Aegean islands, Crete, Gavdos and the Kastellorizo group. The edges sit on
#: x.x5 so that the cell centres are the model's grid points (see above).
GREECE_BBOX = (34.65, 19.25, 41.85, 29.75)

#: Natural Earth attribute values used to pick the polygons.
COUNTRY_ATTRIBUTE = "ADMIN"
COUNTRY_NAME = "Greece"
NEIGHBOUR_NAMES = ("Turkey", "Albania")

#: A minor island counts as Greek when it is this close to the Greek polygon...
NEAR_GREECE_DEG = 0.5
#: ...unless it is this close to a neighbouring coast (Turkish islets along
#: the Aegean shore, Albania's Sazan), which marks it as theirs.
NEAR_NEIGHBOUR_DEG = {"Turkey": 0.08, "Albania": 0.05}
#: The Kastellorizo group (Megisti, Ro, Strongyli) sits 2 km off the Turkish
#: coast and is Greek; it is always kept.
KASTELLORIZO_BOX = (29.45, 36.10, 29.70, 36.20)  # lon_min, lat_min, lon_max, lat_max

#: Coordinate precision of the written boundary, in decimal degrees (~1 m).
BOUNDARY_DECIMALS = 5


def _require_shapely() -> None:
    """Exit with a clear message when shapely is not installed."""
    if shape is None:
        print("make_grid.py needs shapely: pip install -r requirements-dev.txt", file=sys.stderr)
        sys.exit(1)


# ---------------------------------------------------------------------------
# Boundary
# ---------------------------------------------------------------------------

def load_country_polygons(countries_path: Path, names: tuple) -> dict:
    """Read the named countries from a Natural Earth admin-0 GeoJSON file.

    Args:
        countries_path: Path to ``ne_10m_admin_0_countries.geojson``.
        names: Values of the ``ADMIN`` property to keep.

    Returns:
        ``{name: shapely geometry}`` for every name that was found.

    Raises:
        ValueError: If a requested country is not in the file.
    """
    data = json.loads(countries_path.read_text(encoding="utf-8"))
    found = {}
    for feature in data.get("features", []):
        name = (feature.get("properties") or {}).get(COUNTRY_ATTRIBUTE)
        if name in names:
            found[name] = shape(feature["geometry"])
    missing = set(names) - set(found)
    if missing:
        raise ValueError(f"Not found in {countries_path.name}: {sorted(missing)}")
    return found


def select_greek_minor_islands(islands, greece, neighbours: dict) -> list:
    """Pick the minor islands that belong to Greece.

    Args:
        islands: Geometries of the Natural Earth minor-islands layer.
        greece: The Greek admin-0 polygon.
        neighbours: ``{"Turkey": polygon, "Albania": polygon}``.

    Returns:
        The island geometries judged Greek, see the module docstring.
    """
    near_greece = prep(greece.buffer(NEAR_GREECE_DEG))
    kastellorizo = box(*KASTELLORIZO_BOX)
    chosen = []
    for island in islands:
        if island.intersects(kastellorizo):
            # 110 km east of Rhodes: outside the proximity ring and 2 km from
            # Turkey, so it must be kept by name.
            chosen.append(island)
            continue
        if not near_greece.intersects(island):
            continue
        if all(island.distance(neighbours[name]) >= limit
               for name, limit in NEAR_NEIGHBOUR_DEG.items() if name in neighbours):
            chosen.append(island)
    return chosen


def build_boundary(countries_path: Path, minor_islands_path: Path | None):
    """Merge the Greek admin polygon with the Greek minor islands.

    Args:
        countries_path: Natural Earth admin-0 countries GeoJSON.
        minor_islands_path: Natural Earth minor islands GeoJSON, or None to
            use the admin polygon alone.

    Returns:
        One (multi)polygon covering Greek land.
    """
    polygons = load_country_polygons(countries_path, (COUNTRY_NAME,) + NEIGHBOUR_NAMES)
    parts = [polygons[COUNTRY_NAME]]
    if minor_islands_path is not None:
        data = json.loads(minor_islands_path.read_text(encoding="utf-8"))
        islands = [shape(f["geometry"]) for f in data.get("features", [])]
        neighbours = {name: polygons[name] for name in NEIGHBOUR_NAMES}
        parts.extend(select_greek_minor_islands(islands, polygons[COUNTRY_NAME], neighbours))
    return unary_union(parts)


def _round_coordinates(value, decimals: int):
    """Round every coordinate of a GeoJSON geometry mapping, recursively."""
    if isinstance(value, (list, tuple)):
        return [_round_coordinates(item, decimals) for item in value]
    return round(value, decimals)


def write_boundary(geometry, path: Path, source: str) -> None:
    """Write the boundary as a one-feature GeoJSON FeatureCollection.

    Args:
        geometry: The merged land geometry.
        path: Output file.
        source: Attribution text stored in the feature properties.
    """
    geojson = mapping(geometry)
    geojson["coordinates"] = _round_coordinates(geojson["coordinates"], BOUNDARY_DECIMALS)
    collection = {
        "type": "FeatureCollection",
        "features": [{
            "type": "Feature",
            "properties": {
                "name": COUNTRY_NAME,
                "source": source,
                "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            },
            "geometry": geojson,
        }],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(collection, separators=(",", ":")), encoding="utf-8")


def load_boundary(path: Path):
    """Read a boundary written by `write_boundary` (or any GeoJSON) as one geometry.

    Args:
        path: GeoJSON file: a Feature, a FeatureCollection or a bare geometry.

    Returns:
        The union of every geometry in the file.
    """
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("type") == "FeatureCollection":
        geometries = [shape(f["geometry"]) for f in data["features"]]
    elif data.get("type") == "Feature":
        geometries = [shape(data["geometry"])]
    else:
        geometries = [shape(data)]
    return unary_union(geometries)


# ---------------------------------------------------------------------------
# Grid
# ---------------------------------------------------------------------------

def grid_axes(bbox: tuple, cell_size: float) -> tuple[int, int]:
    """Number of rows and columns a bbox holds at a cell size.

    Args:
        bbox: ``(lat_min, lon_min, lat_max, lon_max)``.
        cell_size: Cell edge in degrees.

    Returns:
        ``(n_lat, n_lon)``.

    Examples:
        >>> grid_axes((34.65, 19.25, 41.85, 29.75), 0.1)
        (72, 105)
    """
    lat_min, lon_min, lat_max, lon_max = bbox
    n_lat = int(round((lat_max - lat_min) / cell_size))
    n_lon = int(round((lon_max - lon_min) / cell_size))
    return n_lat, n_lon


def select_cells(boundary, bbox: tuple, cell_size: float, buffer_deg: float) -> list:
    """Choose the grid cells to sample.

    Args:
        boundary: Land geometry.
        bbox: ``(lat_min, lon_min, lat_max, lon_max)`` of the grid.
        cell_size: Cell edge in degrees.
        buffer_deg: Sea cells within this distance of land are kept too.

    Returns:
        ``[[row, col, land], ...]`` in row-major order, ``land`` being 1 when
        the cell touches land and 0 for a buffer (sea) cell. Row 0 is the
        southernmost row, column 0 the westernmost column.
    """
    lat_min, lon_min, _, _ = bbox
    n_lat, n_lon = grid_axes(bbox, cell_size)
    land = prep(boundary)
    near = prep(boundary.buffer(buffer_deg)) if buffer_deg > 0 else land
    cells = []
    for row in range(n_lat):
        south = lat_min + row * cell_size
        for col in range(n_lon):
            west = lon_min + col * cell_size
            cell = box(west, south, west + cell_size, south + cell_size)
            if land.intersects(cell):
                cells.append([row, col, 1])
            elif near.intersects(cell):
                cells.append([row, col, 0])
    return cells


def build_grid(boundary, bbox: tuple = GREECE_BBOX, cell_size: float = CELL_SIZE_DEG,
               buffer_deg: float = COASTAL_BUFFER_DEG, grid_id: str = GRID_ID,
               source: str = "") -> dict:
    """Assemble the grid document written to ``greece_grid.json``.

    Args:
        boundary: Land geometry.
        bbox: Grid extent ``(lat_min, lon_min, lat_max, lon_max)``.
        cell_size: Cell edge in degrees.
        buffer_deg: Coastal buffer in degrees.
        grid_id: Identifier stored with every frame in MongoDB.
        source: Attribution of the boundary.

    Returns:
        The grid as a JSON-ready dict. Cell centres are
        ``lat_min + (row + 0.5) * cell_size`` and likewise for longitude.
    """
    n_lat, n_lon = grid_axes(bbox, cell_size)
    cells = select_cells(boundary, bbox, cell_size, buffer_deg)
    return {
        "grid_id": grid_id,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": source,
        "crs": "EPSG:4326",
        "cell_size_deg": cell_size,
        "lat_min": bbox[0],
        "lon_min": bbox[1],
        "n_lat": n_lat,
        "n_lon": n_lon,
        "coastal_buffer_deg": buffer_deg,
        "n_cells": len(cells),
        "n_land_cells": sum(cell[2] for cell in cells),
        "cells_format": "[row, col, land] with row 0 at lat_min and col 0 at lon_min; "
                        "centre = origin + (index + 0.5) * cell_size_deg",
        "cells": cells,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _parse_args() -> argparse.Namespace:
    """Build and parse the command-line interface."""
    parser = argparse.ArgumentParser(
        description="Build the 0.1-degree sampling grid over Greece for the allergen heatmap.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("Usage (CLI):")[1],
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--countries", type=Path, metavar="GEOJSON",
                        help="Natural Earth ne_10m_admin_0_countries.geojson")
    source.add_argument("--boundary", type=Path, metavar="GEOJSON",
                        help="An already merged Greece boundary (what --boundary-out writes)")
    parser.add_argument("--minor-islands", type=Path, metavar="GEOJSON",
                        help="Natural Earth ne_10m_minor_islands.geojson (with --countries)")
    parser.add_argument("--boundary-out", type=Path, default=DEFAULT_BOUNDARY_PATH,
                        help="Where to write the merged boundary "
                             f"(default: {DEFAULT_BOUNDARY_PATH})")
    parser.add_argument("--grid-out", type=Path, default=DEFAULT_GRID_PATH,
                        help=f"Where to write the grid (default: {DEFAULT_GRID_PATH})")
    parser.add_argument("--cell-size", type=float, default=CELL_SIZE_DEG,
                        help=f"Cell edge in degrees (default: {CELL_SIZE_DEG})")
    parser.add_argument("--buffer", type=float, default=COASTAL_BUFFER_DEG,
                        help=f"Coastal buffer in degrees (default: {COASTAL_BUFFER_DEG})")
    parser.add_argument("--bbox", type=float, nargs=4, default=list(GREECE_BBOX),
                        metavar=("LAT_MIN", "LON_MIN", "LAT_MAX", "LON_MAX"),
                        help=f"Grid extent (default: {' '.join(str(v) for v in GREECE_BBOX)})")
    parser.add_argument("--grid-id", default=GRID_ID,
                        help=f"Identifier stored with every frame (default: {GRID_ID})")
    return parser.parse_args()


def main() -> None:
    """Entry point: build the boundary (if asked), then the grid."""
    _require_shapely()
    args = _parse_args()
    source = "Natural Earth 1:10m (public domain), admin-0 Greece plus Greek minor islands"

    if args.countries:
        boundary = build_boundary(args.countries, args.minor_islands)
        write_boundary(boundary, args.boundary_out, source)
        print(f"boundary -> {args.boundary_out}")
    else:
        boundary = load_boundary(args.boundary)

    grid = build_grid(boundary, tuple(args.bbox), args.cell_size, args.buffer, args.grid_id, source)
    args.grid_out.parent.mkdir(parents=True, exist_ok=True)
    args.grid_out.write_text(json.dumps(grid, separators=(",", ":")) + "\n", encoding="utf-8")
    print(f"grid     -> {args.grid_out}: {grid['n_cells']} cells "
          f"({grid['n_land_cells']} on land) of {grid['n_lat']} x {grid['n_lon']}")


if __name__ == "__main__":
    main()
