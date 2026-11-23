"""Unit tests for the prefecture figures (app/services/regions.py).

A toy grid of five cells and two prefectures checks the arithmetic; the last
class reads the shipped prefecture file and, in a repository checkout, the
collector's grid it was built for.
"""

import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services import regions  # noqa: E402

NAN = float("nan")

#: Row 0 at lat 38.0-38.1, row 1 at 38.1-38.2; cell (1, 1) is not sampled.
GRID = {
    "_id": "test_grid",
    "cell_size_deg": 0.1,
    "lat_min": 38.0,
    "lon_min": 23.0,
    "n_lat": 2,
    "n_lon": 3,
    "cells": [[0, 0, 1], [0, 1, 1], [0, 2, 0], [1, 0, 1], [1, 2, 1]],
}

#: "West" holds all of cells 0 and 3 and half of cell 1; "East" the other half
#: of cell 1, all of cell 4 and a sliver (5 %) of cell 2.
MEMBERSHIP = {
    "grid_id": "test_grid",
    "n_cells": 5,
    "source": "test boundaries",
    "attribution": "Administrative boundaries: © EuroGeographics",
    "regions": [
        {"code": "EL241", "name": "West", "name_el": "Δύση", "region": "R1", "region_el": "Π1",
         "label": [23.05, 38.1], "area_km2": 250.0, "cells": [[0, 1.0], [1, 0.5], [3, 1.0]]},
        {"code": "EL300", "name": "East", "name_el": "Ανατολή", "region": "R2", "region_el": "Π2",
         "label": [23.25, 38.1], "area_km2": 160.0, "cells": [[1, 0.5], [2, 0.05], [4, 1.0]]},
    ],
    "cell_region": [0, 0, 1, 0, 1],
}

COS_ROW0 = math.cos(math.radians(38.05))
COS_ROW1 = math.cos(math.radians(38.15))

#: The collector's committed grid: present in a repository checkout, absent in
#: the backend Docker image (backend/ and frontend/ only).
REAL_GRID_PATH = Path(__file__).resolve().parents[2] / "data_collection" / "greece_grid.json"


def write_membership(document) -> Path:
    handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
    json.dump(document, handle)
    handle.close()
    return Path(handle.name)


class RegionIndexTests(unittest.TestCase):
    def setUp(self):
        self.index = regions.RegionIndex(MEMBERSHIP, GRID)

    def test_the_mean_weighs_each_cell_by_the_area_of_it_in_the_prefecture(self):
        figures = self.index.reduce([10.0, 20.0, 99.0, 40.0, 0.0])
        west_weights = [1.0 * COS_ROW0, 0.5 * COS_ROW0, 1.0 * COS_ROW1]
        west = (10.0 * west_weights[0] + 20.0 * west_weights[1] + 40.0 * west_weights[2]) / sum(west_weights)
        east_weights = [0.5 * COS_ROW0, 0.05 * COS_ROW0, 1.0 * COS_ROW1]
        east = (20.0 * east_weights[0] + 99.0 * east_weights[1] + 0.0 * east_weights[2]) / sum(east_weights)
        self.assertEqual(figures["mean"], [round(west, 1), round(east, 1)])

    def test_a_cell_without_a_value_leaves_the_sum_and_the_weights(self):
        figures = self.index.reduce([10.0, NAN, 99.0, 40.0, 0.0])
        west = (10.0 * COS_ROW0 + 40.0 * COS_ROW1) / (COS_ROW0 + COS_ROW1)
        self.assertEqual(figures["mean"][0], round(west, 1))
        self.assertEqual(self.index.reduce_one([10.0, NAN, 99.0, 40.0, 0.0], 0)["cells"], 2)

    def test_a_prefecture_without_any_value_is_none_not_zero(self):
        figures = self.index.reduce([NAN, NAN, 5.0, NAN, 7.0])
        self.assertEqual(figures["mean"][0], None)
        self.assertEqual(figures["max"][0], None)
        self.assertIsNotNone(figures["mean"][1])
        self.assertEqual(self.index.reduce_one([NAN] * 5, 0), {"mean": None, "max": None, "cells": 0})

    def test_the_maximum_ignores_a_cell_that_only_brushes_the_border(self):
        # Cell 2 is the highest by far, but only 5 % of it lies in "East".
        figures = self.index.reduce([10.0, 20.0, 99.0, 40.0, 30.0])
        self.assertEqual(figures["max"], [40.0, 30.0])

    def test_the_maximum_falls_back_to_the_brushing_cells_when_no_other_has_a_value(self):
        figures = self.index.reduce([NAN, NAN, 99.0, NAN, NAN])
        self.assertEqual(figures["max"][1], 99.0)
        self.assertEqual(figures["mean"][1], 99.0)

    def test_a_prefecture_made_only_of_slivers_uses_all_its_cells(self):
        membership = json.loads(json.dumps(MEMBERSHIP))
        membership["regions"][1]["cells"] = [[1, 0.04], [2, 0.05]]
        index = regions.RegionIndex(membership, GRID)
        self.assertEqual(index.reduce([0.0, 12.0, 30.0, 0.0, 0.0])["max"][1], 30.0)

    def test_a_constant_frame_gives_that_constant_everywhere(self):
        figures = self.index.reduce(np.full(5, 7.3, dtype="<f4"))
        self.assertEqual(figures, {"mean": [7.3, 7.3], "max": [7.3, 7.3]})

    def test_figures_are_plain_floats_rounded_to_one_decimal(self):
        figures = self.index.reduce(np.array([1.26, 1.26, 1.26, 1.26, 1.26], dtype="<f4"))
        self.assertEqual(figures["mean"], [1.3, 1.3])
        self.assertIs(type(figures["mean"][0]), float)
        self.assertIs(type(figures["max"][0]), float)

    def test_a_frame_of_another_length_is_refused(self):
        with self.assertRaises(ValueError):
            self.index.reduce([1.0, 2.0])

    def test_a_prefecture_is_found_by_code_or_by_index(self):
        self.assertEqual(self.index.position("EL300"), 1)
        self.assertEqual(self.index.position(" EL241 "), 0)
        self.assertEqual(self.index.position("1"), 1)
        self.assertIsNone(self.index.position("2"))
        self.assertIsNone(self.index.position("EL999"))
        self.assertIsNone(self.index.position(""))

    def test_the_cell_of_a_point_names_its_prefecture(self):
        self.assertEqual(self.index.region_of_cell(3), 0)
        self.assertEqual(self.index.region_of_cell(4), 1)
        self.assertIsNone(self.index.region_of_cell(None))
        self.assertIsNone(self.index.region_of_cell(99))

    def test_the_catalogue_lists_every_prefecture_without_its_cells(self):
        catalogue = self.index.catalogue()
        self.assertEqual([entry["index"] for entry in catalogue], [0, 1])
        self.assertEqual(catalogue[0], {
            "index": 0, "code": "EL241", "name": "West", "name_el": "Δύση", "region": "R1",
            "region_el": "Π1", "label": [23.05, 38.1], "area_km2": 250.0, "cells": 3})
        self.assertEqual(len(self.index), 2)

    def test_a_membership_for_another_grid_is_refused(self):
        with self.assertRaises(ValueError):
            regions.RegionIndex(dict(MEMBERSHIP, grid_id="other_grid"), GRID)
        with self.assertRaises(ValueError):
            regions.RegionIndex(dict(MEMBERSHIP, n_cells=6), GRID)

    def test_a_cell_outside_the_grid_is_refused(self):
        membership = json.loads(json.dumps(MEMBERSHIP))
        membership["regions"][0]["cells"].append([5, 1.0])
        with self.assertRaises(ValueError):
            regions.RegionIndex(membership, GRID)

    def test_the_grid_may_be_the_collectors_file_or_the_stored_document(self):
        as_file = {key: value for key, value in GRID.items() if key != "_id"}
        as_file["grid_id"] = "test_grid"
        self.assertEqual(len(regions.RegionIndex(MEMBERSHIP, as_file)), 2)


class IndexForGridTests(unittest.TestCase):
    def setUp(self):
        regions.clear_cache()
        self.addCleanup(regions.clear_cache)

    def test_the_index_is_built_once_per_grid_and_file(self):
        path = write_membership(MEMBERSHIP)
        self.addCleanup(path.unlink)
        first = regions.index_for_grid(GRID, path)
        self.assertIsInstance(first, regions.RegionIndex)
        self.assertIs(regions.index_for_grid(GRID, path), first)

    def test_a_missing_or_broken_file_means_no_prefecture_layer(self):
        self.assertIsNone(regions.index_for_grid(GRID, Path("/nowhere/regions.json")))
        broken = write_membership({"not": "a membership"})
        self.addCleanup(broken.unlink)
        self.assertIsNone(regions.index_for_grid(GRID, broken))
        path = Path(tempfile.mkstemp(suffix=".json")[1])
        self.addCleanup(path.unlink)
        path.write_text("{ not json", encoding="utf-8")
        self.assertIsNone(regions.index_for_grid(GRID, path))

    def test_a_file_for_another_grid_means_no_prefecture_layer(self):
        path = write_membership(dict(MEMBERSHIP, grid_id="greece_0.1deg_v1"))
        self.addCleanup(path.unlink)
        self.assertIsNone(regions.index_for_grid(GRID, path))

    def test_the_definition_block_carries_the_notice(self):
        self.assertIsNone(regions.definition_block(None))
        block = regions.definition_block(regions.RegionIndex(MEMBERSHIP, GRID))
        self.assertEqual(len(block["items"]), 2)
        self.assertIn("EuroGeographics", block["attribution"])
        self.assertEqual(block["peak_min_share"], regions.PEAK_MIN_SHARE)
        self.assertIn("51 prefectures", block["note"])


class ShippedFileTests(unittest.TestCase):
    """app/data/greece_regions.json, as make_regions.py wrote it."""

    @classmethod
    def setUpClass(cls):
        regions.clear_cache()
        cls.membership = regions.load_membership()

    def test_it_ships_with_the_backend(self):
        self.assertTrue(regions.DEFAULT_MEMBERSHIP_PATH.is_file())
        self.assertIsNotNone(self.membership)

    def test_it_holds_the_51_prefectures_and_mount_athos(self):
        codes = [region["code"] for region in self.membership["regions"]]
        self.assertEqual(len(codes), 52)
        self.assertEqual(len(set(codes)), 52)
        names = {region["name"] for region in self.membership["regions"]}
        for expected in ("Attica", "Thessaloniki", "Achaea", "Heraklion", "Cyclades", "Mount Athos"):
            self.assertIn(expected, names)
        for region in self.membership["regions"]:
            self.assertTrue(region["name_el"], region["code"])
            self.assertEqual(len(region["label"]), 2, region["code"])

    def test_it_carries_the_boundary_notice(self):
        self.assertIn("© EuroGeographics", self.membership["attribution"])
        self.assertIn("Eurostat/GISCO", self.membership["source"])

    @unittest.skipUnless(REAL_GRID_PATH.is_file(),
                         f"{REAL_GRID_PATH} is not available (run from a repository checkout)")
    def test_it_was_built_for_the_collectors_grid(self):
        grid = json.loads(REAL_GRID_PATH.read_text(encoding="utf-8"))
        index = regions.RegionIndex(self.membership, grid)
        self.assertEqual(len(index), 52)
        figures = index.reduce(np.full(len(grid["cells"]), 12.5, dtype="<f4"))
        self.assertEqual(set(figures["mean"]), {12.5})
        self.assertEqual(set(figures["max"]), {12.5})
        # Athens' cell (37.98 N, 23.73 E) lies in Attica.
        size = grid["cell_size_deg"]
        row = math.floor((37.98 - grid["lat_min"]) / size)
        col = math.floor((23.73 - grid["lon_min"]) / size)
        cell = next(i for i, c in enumerate(grid["cells"]) if c[0] == row and c[1] == col)
        self.assertEqual(index.regions[index.region_of_cell(cell)]["name"], "Attica")


if __name__ == "__main__":
    unittest.main()
