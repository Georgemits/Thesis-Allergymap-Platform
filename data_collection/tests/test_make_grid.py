"""Unit tests for the grid generator.

They need shapely (a development dependency, see requirements-dev.txt) and
are skipped without it. The last test regenerates the shipped grid from the
shipped boundary, which guards against the two files drifting apart.
"""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    from shapely.geometry import box
except ImportError:  # pragma: no cover - optional test dependency
    box = None

if box is not None:
    import make_grid

BOUNDARY_FILE = Path(__file__).resolve().parent.parent.parent / "frontend" / "data" / "greece.geojson"
GRID_FILE = Path(__file__).resolve().parent.parent / "greece_grid.json"


@unittest.skipUnless(box is not None, "shapely is not installed (pip install -r requirements-dev.txt)")
class GridAxesTests(unittest.TestCase):
    def test_greece_bbox_at_a_tenth_of_a_degree(self):
        self.assertEqual(make_grid.grid_axes(make_grid.GREECE_BBOX, 0.1), (72, 105))

    def test_cell_centres_fall_on_the_model_grid_points(self):
        # CAMS grid points lie on multiples of 0.1 degrees; the extent is
        # offset by half a cell so that every cell centre is one of them.
        lat_min, lon_min, _, _ = make_grid.GREECE_BBOX
        for origin in (lat_min, lon_min):
            centre = round((origin + 0.05) * 10, 6)
            self.assertEqual(centre, round(centre))

    def test_rounding_absorbs_floating_point_noise(self):
        self.assertEqual(make_grid.grid_axes((0.0, 0.0, 0.3, 0.7), 0.1), (3, 7))


@unittest.skipUnless(box is not None, "shapely is not installed (pip install -r requirements-dev.txt)")
class SelectCellsTests(unittest.TestCase):
    """A 0.4 x 0.4 degree grid with one square 'island' in its middle."""

    BBOX = (10.0, 20.0, 10.4, 20.4)

    def setUp(self):
        # Built here, not at class level: the module must import without shapely.
        self.island = box(20.15, 10.15, 20.25, 10.25)   # lon 20.15-20.25, lat 10.15-10.25

    def test_land_cells_are_those_touching_the_island(self):
        cells = make_grid.select_cells(self.island, self.BBOX, 0.1, buffer_deg=0)
        # The island straddles the middle four cells (rows 1-2, cols 1-2).
        self.assertEqual(cells, [[1, 1, 1], [1, 2, 1], [2, 1, 1], [2, 2, 1]])

    def test_the_buffer_adds_a_ring_of_sea_cells(self):
        cells = make_grid.select_cells(self.island, self.BBOX, 0.1, buffer_deg=0.1)
        self.assertEqual(len(cells), 16)
        self.assertEqual(sum(cell[2] for cell in cells), 4)
        self.assertEqual(cells[0], [0, 0, 0])
        self.assertEqual(cells[-1], [3, 3, 0])

    def test_cells_are_in_row_major_order(self):
        cells = make_grid.select_cells(self.island, self.BBOX, 0.1, buffer_deg=0.1)
        self.assertEqual(cells, sorted(cells))

    def test_build_grid_records_the_definition(self):
        grid = make_grid.build_grid(self.island, self.BBOX, 0.1, 0.1, grid_id="toy", source="test")
        self.assertEqual(grid["grid_id"], "toy")
        self.assertEqual((grid["n_lat"], grid["n_lon"]), (4, 4))
        self.assertEqual(grid["n_cells"], 16)
        self.assertEqual(grid["n_land_cells"], 4)
        self.assertEqual((grid["lat_min"], grid["lon_min"]), (10.0, 20.0))


@unittest.skipUnless(box is not None, "shapely is not installed (pip install -r requirements-dev.txt)")
class MinorIslandSelectionTests(unittest.TestCase):
    def test_islands_near_greece_are_kept_unless_they_hug_a_neighbour(self):
        greece = box(22.0, 37.0, 24.0, 40.0)
        turkey = box(26.0, 36.0, 30.0, 41.0)
        albania = box(19.0, 39.6, 20.5, 42.0)
        near_greece = box(24.2, 38.0, 24.3, 38.1)
        far_away = box(10.0, 30.0, 10.1, 30.1)
        hugging_turkey = box(25.95, 38.0, 25.99, 38.05)     # inside the 0.5 ring, 0.01 off Turkey
        hugging_albania = box(20.52, 39.7, 20.55, 39.75)
        kastellorizo = box(29.55, 36.12, 29.60, 36.17)      # far from Greece, 2 km off Turkey
        chosen = make_grid.select_greek_minor_islands(
            [near_greece, far_away, hugging_turkey, hugging_albania, kastellorizo],
            greece, {"Turkey": turkey, "Albania": albania})
        self.assertEqual(chosen, [near_greece, kastellorizo])


@unittest.skipUnless(box is not None, "shapely is not installed (pip install -r requirements-dev.txt)")
@unittest.skipUnless(BOUNDARY_FILE.exists() and GRID_FILE.exists(), "shipped files not present")
class ShippedFilesTests(unittest.TestCase):
    def test_the_shipped_grid_matches_the_shipped_boundary(self):
        boundary = make_grid.load_boundary(BOUNDARY_FILE)
        shipped = json.loads(GRID_FILE.read_text(encoding="utf-8"))
        rebuilt = make_grid.build_grid(
            boundary, (shipped["lat_min"], shipped["lon_min"],
                       shipped["lat_min"] + shipped["n_lat"] * shipped["cell_size_deg"],
                       shipped["lon_min"] + shipped["n_lon"] * shipped["cell_size_deg"]),
            shipped["cell_size_deg"], shipped["coastal_buffer_deg"], shipped["grid_id"])
        self.assertEqual(rebuilt["cells"], shipped["cells"])
        self.assertEqual(rebuilt["n_land_cells"], shipped["n_land_cells"])

    def test_the_boundary_includes_the_small_islands(self):
        boundary = make_grid.load_boundary(BOUNDARY_FILE)
        for name, lat, lon in (("Kastellorizo", 36.144, 29.581), ("Agathonisi", 37.462, 26.968),
                               ("Othonoi", 39.854, 19.402), ("Gavdos", 34.84, 24.08)):
            with self.subTest(island=name):
                self.assertTrue(boundary.intersects(box(lon - 0.02, lat - 0.02, lon + 0.02, lat + 0.02)))


if __name__ == "__main__":
    unittest.main()
