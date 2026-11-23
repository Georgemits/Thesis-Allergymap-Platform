"""Unit tests for the prefecture layer builder (make_regions.py).

They need shapely (a development dependency, see requirements-dev.txt) and
are skipped without it. The geometry tests use small squares; the last class
reads the files the script wrote into the repository and checks that they
still agree with the grid and with each other.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    from shapely.geometry import GeometryCollection, LineString, MultiPolygon, Point, Polygon, box, shape
except ImportError:  # pragma: no cover - optional test dependency
    box = None

if box is not None:
    import make_regions as mr

REPO = Path(__file__).resolve().parent.parent.parent
GRID_FILE = REPO / "data_collection" / "greece_grid.json"
MEMBERSHIP_FILE = REPO / "backend" / "app" / "data" / "greece_regions.json"
FRONTEND_DATA = REPO / "frontend" / "data"

needs_shapely = unittest.skipUnless(
    box is not None, "shapely is not installed (pip install -r requirements-dev.txt)")


def multi(*boxes):
    """A MultiPolygon of axis-aligned boxes given as (west, south, east, north)."""
    return MultiPolygon([box(*bounds) for bounds in boxes])


@needs_shapely
class PolygonsOfTests(unittest.TestCase):
    def test_lines_and_points_are_dropped(self):
        mixed = GeometryCollection([box(0, 0, 1, 1), LineString([(2, 2), (3, 3)]), Point(5, 5)])
        result = mr.polygons_of(mixed)
        self.assertEqual(result.geom_type, "MultiPolygon")
        self.assertEqual(len(result.geoms), 1)
        self.assertAlmostEqual(result.area, 1.0)

    def test_a_self_intersecting_ring_is_repaired(self):
        bow_tie = Polygon([(0, 0), (2, 2), (2, 0), (0, 2)])
        self.assertFalse(bow_tie.is_valid)
        result = mr.polygons_of(bow_tie)
        self.assertTrue(result.is_valid)
        self.assertAlmostEqual(result.area, 2.0)

    def test_small_parts_can_be_left_out(self):
        result = mr.polygons_of(multi((0, 0, 1, 1), (5, 5, 5.01, 5.01)), min_area=0.001)
        self.assertEqual(len(result.geoms), 1)

    def test_nothing_polygonal_gives_an_empty_multipolygon(self):
        self.assertTrue(mr.polygons_of(LineString([(0, 0), (1, 1)])).is_empty)


@needs_shapely
class RegionCodeTests(unittest.TestCase):
    def test_a_prefecture_belongs_to_the_region_of_its_first_four_characters(self):
        self.assertEqual(mr.region_code("EL232"), "EL23")
        self.assertEqual(mr.region_code(mr.ATHOS_CODE), mr.ATHOS_CODE)

    def test_every_prefecture_and_its_region_are_named(self):
        self.assertEqual(len(mr.PREFECTURES), 52)   # 51 prefectures and Mount Athos
        for code, (name, name_el) in mr.PREFECTURES.items():
            self.assertTrue(name and name_el, code)
            self.assertIn(mr.region_code(code), mr.REGIONS, code)
        self.assertEqual(len({name for name, _ in mr.PREFECTURES.values()}), 52)
        self.assertEqual(len({name_el for _, name_el in mr.PREFECTURES.values()}), 52)


@needs_shapely
class GrowSeawardTests(unittest.TestCase):
    """Two units side by side on an 'island', a foreign coast to the east."""

    def setUp(self):
        self.units = {"EL300": multi((0.0, 0.0, 1.0, 1.0)), "EL241": multi((1.0, 0.0, 2.0, 1.0))}
        self.foreign = multi((2.02, -1.0, 3.0, 2.0))     # 0.02 degrees across a strait
        self.land = mr.polygons_of(
            self.units["EL300"].union(self.units["EL241"]).union(self.foreign))
        self.grown = mr.grow_seaward(self.units, self.land, distance=0.03, steps=3)

    def test_every_unit_keeps_its_land_and_gains_sea(self):
        for code, unit in self.units.items():
            self.assertTrue(self.grown[code].buffer(1e-6).contains(unit), code)
            self.assertGreater(self.grown[code].area, unit.area, code)

    def test_the_open_coast_is_grown_by_the_full_distance(self):
        west, south, east, north = self.grown["EL300"].bounds
        self.assertAlmostEqual(west, -0.03, places=3)
        self.assertAlmostEqual(south, -0.03, places=3)
        self.assertAlmostEqual(north, 1.03, places=3)

    def test_units_do_not_grow_into_each_other(self):
        self.assertLess(self.grown["EL300"].intersection(self.grown["EL241"]).area, 1e-6)
        # The shared border stays where it was.
        self.assertFalse(self.grown["EL300"].intersects(Point(1.5, 0.5)))

    def test_growth_never_enters_another_country(self):
        for code, geometry in self.grown.items():
            self.assertLess(geometry.intersection(self.foreign).area, 1e-6, code)
        # It fills the strait up to the foreign coast and stops there.
        self.assertLessEqual(self.grown["EL241"].bounds[2], 2.02 + 1e-3)

    def test_two_units_facing_each_other_share_the_strait(self):
        units = {"EL300": multi((0.0, 0.0, 1.0, 1.0)), "EL241": multi((1.03, 0.0, 2.0, 1.0))}
        land = mr.polygons_of(units["EL300"].union(units["EL241"]))
        grown = mr.grow_seaward(units, land, distance=0.03, steps=3)
        self.assertLess(grown["EL300"].intersection(grown["EL241"]).area, 1e-6)
        middle_west = box(1.0, 0.2, 1.015, 0.8)
        middle_east = box(1.015, 0.2, 1.03, 0.8)
        self.assertGreater(grown["EL300"].intersection(middle_west).area, 0.5 * middle_west.area)
        self.assertGreater(grown["EL241"].intersection(middle_east).area, 0.5 * middle_east.area)

    def test_the_result_is_on_the_coordinate_grid_and_valid(self):
        for geometry in self.grown.values():
            self.assertTrue(geometry.is_valid)
            for part in geometry.geoms:
                for x, y in part.exterior.coords:
                    self.assertAlmostEqual(x, round(x, 4), places=9)
                    self.assertAlmostEqual(y, round(y, 4), places=9)

    def test_the_outline_is_the_union_without_holes(self):
        outline = mr.outline_of(self.grown)
        self.assertEqual(len(outline.geoms), 1)
        self.assertEqual(len(outline.geoms[0].interiors), 0)
        self.assertTrue(outline.buffer(1e-6).contains(self.grown["EL300"]))


@needs_shapely
class FillSmallHolesTests(unittest.TestCase):
    def setUp(self):
        self.ring = MultiPolygon([Polygon(box(0, 0, 1, 1).exterior.coords,
                                          [box(0.4, 0.4, 0.42, 0.42).exterior.coords,
                                           box(0.6, 0.6, 0.9, 0.9).exterior.coords])])

    def test_only_holes_up_to_the_limit_are_closed(self):
        filled = mr.fill_small_holes(self.ring, max_area=0.001)
        self.assertEqual(len(filled.geoms[0].interiors), 1)
        self.assertAlmostEqual(filled.area, 1 - 0.09)

    def test_a_small_hole_holding_another_unit_stays_open(self):
        island = box(0.405, 0.405, 0.415, 0.415)
        filled = mr.fill_small_holes(self.ring, max_area=0.001, keep_clear_of=island)
        self.assertEqual(len(filled.geoms[0].interiors), 2)


@needs_shapely
class SharedBordersTests(unittest.TestCase):
    def test_each_pair_of_neighbours_gets_one_border_with_its_level(self):
        units = {
            "EL231": multi((0, 0, 1, 1)),
            "EL232": multi((1, 0, 2, 1)),      # same region (EL23)
            "EL241": multi((0, 1, 2, 2)),      # another region, above both
            "EL434": multi((5, 5, 6, 6)),      # an island: no border at all
        }
        borders = mr.shared_borders(units)
        pairs = {(b["a"], b["b"]): b for b in borders}
        self.assertEqual(set(pairs), {("EL231", "EL232"), ("EL231", "EL241"), ("EL232", "EL241")})
        self.assertEqual(pairs[("EL231", "EL232")]["kind"], "prefecture")
        self.assertEqual(pairs[("EL231", "EL241")]["kind"], "region")
        self.assertAlmostEqual(pairs[("EL231", "EL232")]["geometry"].length, 1.0)
        self.assertAlmostEqual(pairs[("EL232", "EL241")]["geometry"].length, 1.0)

    def test_units_touching_at_a_corner_have_no_border(self):
        units = {"EL231": multi((0, 0, 1, 1)), "EL232": multi((1, 1, 2, 2))}
        self.assertEqual(mr.shared_borders(units), [])


@needs_shapely
class LabelPointTests(unittest.TestCase):
    def test_the_label_sits_inside_the_largest_part(self):
        unit = multi((0, 0, 0.1, 0.1), (5, 5, 7, 6))
        lon, lat = mr.label_point(unit)
        self.assertTrue(box(5, 5, 7, 6).contains(Point(lon, lat)))

    def test_a_ring_shaped_unit_is_not_labelled_in_its_hole(self):
        ring = MultiPolygon([Polygon(box(0, 0, 3, 3).exterior.coords, [box(1, 1, 2, 2).exterior.coords])])
        lon, lat = mr.label_point(ring)
        self.assertTrue(ring.contains(Point(lon, lat)))


@needs_shapely
class CellSharesTests(unittest.TestCase):
    """A 1 x 3 grid of 0.1-degree cells; two units cover the first two."""

    GRID = {"cell_size_deg": 0.1, "lat_min": 38.0, "lon_min": 23.0, "n_lat": 1, "n_lon": 3,
            "cells": [[0, 0, 1], [0, 1, 1], [0, 2, 0]]}

    def test_shares_are_the_part_of_the_cell_that_is_the_units_land(self):
        units = {
            "EL300": multi((23.0, 38.0, 23.15, 38.1)),     # all of cell 0, half of cell 1
            "EL241": multi((23.15, 38.0, 23.2, 38.05)),    # a quarter of cell 1
        }
        shares, dominant = mr.cell_shares(self.GRID, units)
        self.assertEqual(shares["EL300"], [[0, 1.0], [1, 0.5]])
        self.assertEqual(shares["EL241"], [[1, 0.25]])
        self.assertEqual(dominant, ["EL300", "EL300", None])

    def test_a_sliver_below_the_threshold_is_not_listed(self):
        units = {"EL300": multi((23.0, 38.0, 23.1001, 38.1))}
        shares, dominant = mr.cell_shares(self.GRID, units)
        self.assertEqual(shares["EL300"], [[0, 1.0]])
        self.assertIsNone(dominant[1])

    def test_area_follows_the_shares_and_the_latitude(self):
        full = mr.area_km2(self.GRID, [[0, 1.0]])
        self.assertAlmostEqual(full, 11.1195 ** 2 * 0.7875, delta=0.5)   # cos(38.05°) = 0.7875
        self.assertAlmostEqual(mr.area_km2(self.GRID, [[0, 0.5]]), full / 2, delta=0.1)


@needs_shapely
class MountAthosTests(unittest.TestCase):
    def test_it_is_what_the_country_has_and_the_regions_do_not(self):
        chalkidiki = multi((23.0, 40.0, 23.95, 40.6))
        athos = box(24.0, 40.1, 24.4, 40.4)
        country = mr.polygons_of(chalkidiki.union(athos))
        prefectures = {"EL127": {"geometry": chalkidiki, "name_latin": "Chalkidiki"}}
        found = mr.mount_athos(country, prefectures)
        self.assertFalse(found.is_empty)
        self.assertAlmostEqual(found.area, athos.area, delta=athos.area * 0.02)

    def test_slivers_between_two_coastlines_are_not_taken_for_it(self):
        chalkidiki = multi((23.0, 40.0, 24.4, 40.6))
        country = mr.polygons_of(chalkidiki.buffer(0.001))
        prefectures = {"EL127": {"geometry": chalkidiki, "name_latin": "Chalkidiki"}}
        self.assertTrue(mr.mount_athos(country, prefectures).is_empty)


def _feature(properties, geometry):
    return {"type": "Feature", "properties": properties, "geometry": geometry.__geo_interface__}


@needs_shapely
class BuildTests(unittest.TestCase):
    """End to end on two prefectures and a neighbouring country."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        attica = box(23.0, 38.0, 23.2, 38.1)
        boeotia = box(23.0, 38.1, 23.2, 38.2)
        turkey = box(23.25, 37.9, 23.6, 38.3)
        (self.folder / "nutsrg_3.json").write_text(json.dumps({"type": "FeatureCollection", "features": [
            _feature({"id": "EL300", "na": "Attiki"}, attica),
            _feature({"id": "EL241", "na": "Voiotia"}, boeotia),
            _feature({"id": "DE111", "na": "Stuttgart"}, box(9, 48, 10, 49)),
        ]}), encoding="utf-8")
        (self.folder / "cntrg.json").write_text(json.dumps({"type": "FeatureCollection", "features": [
            _feature({"id": "EL"}, attica.union(boeotia)),
            _feature({"id": "TR"}, turkey),
            _feature({"id": "PT"}, box(-9, 37, -7, 42)),      # outside the context box
        ]}), encoding="utf-8")
        grid = {"grid_id": "toy", "cell_size_deg": 0.1, "lat_min": 38.0, "lon_min": 23.0,
                "n_lat": 2, "n_lon": 3,
                "cells": [[0, 0, 1], [0, 1, 1], [0, 2, 0], [1, 0, 1], [1, 1, 1], [1, 2, 0]]}
        (self.folder / "grid.json").write_text(json.dumps(grid), encoding="utf-8")
        self.outputs = mr.build(self.folder / "nutsrg_3.json", self.folder / "cntrg.json",
                                self.folder / "grid.json")

    def test_only_the_countrys_regions_are_kept_in_code_order(self):
        codes = [f["properties"]["code"] for f in self.outputs["regions"]["features"]]
        self.assertEqual(codes, ["EL241", "EL300"])
        self.assertEqual([f["id"] for f in self.outputs["regions"]["features"]], [0, 1])
        first = self.outputs["regions"]["features"][0]["properties"]
        self.assertEqual((first["name"], first["name_el"], first["name_latin"]),
                         ("Boeotia", "Βοιωτία", "Voiotia"))
        self.assertEqual((first["region_code"], first["region"]), ("EL24", "Central Greece"))

    def test_the_membership_follows_the_grid(self):
        membership = self.outputs["membership"]
        self.assertEqual((membership["grid_id"], membership["n_cells"]), ("toy", 6))
        by_code = {region["code"]: region for region in membership["regions"]}
        self.assertEqual(by_code["EL300"]["cells"], [[0, 1.0], [1, 1.0]])
        self.assertEqual(by_code["EL241"]["cells"], [[3, 1.0], [4, 1.0]])
        self.assertEqual(membership["cell_region"], [1, 1, None, 0, 0, None])
        self.assertGreater(by_code["EL300"]["area_km2"], 150)

    def test_one_border_between_two_regions(self):
        borders = self.outputs["borders"]["features"]
        self.assertEqual(len(borders), 1)
        self.assertEqual(borders[0]["properties"], {"a": "EL241", "b": "EL300", "kind": "region"})

    def test_the_land_holds_the_neighbour_but_the_outline_does_not(self):
        land = shape(self.outputs["land"]["features"][0]["geometry"])
        outline = shape(self.outputs["outline"]["features"][0]["geometry"])
        inside_turkey = Point(23.4, 38.1)
        self.assertTrue(land.contains(inside_turkey))
        self.assertFalse(outline.contains(inside_turkey))
        self.assertTrue(outline.contains(Point(23.1, 38.1)))
        self.assertFalse(land.contains(Point(-8, 40)))

    def test_every_document_names_its_source_and_the_notice(self):
        for name in ("regions", "borders", "outline", "land", "membership"):
            document = self.outputs[name]
            self.assertIn("EuroGeographics", document["attribution"], name)
            self.assertIn("Eurostat/GISCO", document["source"], name)

    def test_the_files_are_written_where_asked(self):
        written = mr.write_outputs(self.outputs, self.folder / "frontend", self.folder / "backend" / "r.json")
        self.assertEqual(len(written), 5)
        for path in written:
            json.loads(Path(path).read_text(encoding="utf-8"))
        self.assertTrue((self.folder / "frontend" / "regions.geojson").is_file())

    def test_an_unnamed_region_is_refused(self):
        (self.folder / "nutsrg_3.json").write_text(json.dumps({"type": "FeatureCollection", "features": [
            _feature({"id": "EL999", "na": "Nowhere"}, box(23.0, 38.0, 23.2, 38.1)),
        ]}), encoding="utf-8")
        with self.assertRaises(ValueError):
            mr.build(self.folder / "nutsrg_3.json", self.folder / "cntrg.json", self.folder / "grid.json")


@unittest.skipUnless(
    MEMBERSHIP_FILE.exists() and (FRONTEND_DATA / "regions.geojson").exists()
    and (FRONTEND_DATA / "region-borders.geojson").exists(),
    "the backend's and the frontend's region files are not here (the collector image holds "
    "data_collection only): run from a checkout of the repository",
)
class CommittedFilesTests(unittest.TestCase):
    """The files in the repository agree with the grid and with each other."""

    @classmethod
    def setUpClass(cls):
        cls.grid = json.loads(GRID_FILE.read_text(encoding="utf-8"))
        cls.membership = json.loads(MEMBERSHIP_FILE.read_text(encoding="utf-8"))
        cls.regions = json.loads((FRONTEND_DATA / "regions.geojson").read_text(encoding="utf-8"))
        cls.borders = json.loads((FRONTEND_DATA / "region-borders.geojson").read_text(encoding="utf-8"))

    def test_the_membership_was_built_for_the_shipped_grid(self):
        self.assertEqual(self.membership["grid_id"], self.grid["grid_id"])
        self.assertEqual(self.membership["n_cells"], len(self.grid["cells"]))
        self.assertEqual(len(self.membership["cell_region"]), len(self.grid["cells"]))

    def test_there_are_51_prefectures_and_mount_athos(self):
        codes = [region["code"] for region in self.membership["regions"]]
        self.assertEqual(len(codes), 52)
        self.assertEqual(codes, sorted(codes))
        self.assertEqual(sum(1 for code in codes if code.startswith("EL") and code[2:].isdigit()), 51)
        self.assertIn("EL-ATHOS", codes)

    def test_the_page_and_the_backend_number_the_units_alike(self):
        features = self.regions["features"]
        self.assertEqual([f["id"] for f in features], list(range(52)))
        self.assertEqual([f["properties"]["code"] for f in features],
                         [region["code"] for region in self.membership["regions"]])
        for feature, region in zip(features, self.membership["regions"]):
            self.assertEqual(feature["properties"]["name"], region["name"])
            self.assertEqual(feature["properties"]["name_el"], region["name_el"])

    def test_cell_shares_are_valid_and_no_cell_is_counted_more_than_once_over(self):
        total = [0.0] * len(self.grid["cells"])
        for region in self.membership["regions"]:
            self.assertTrue(region["cells"], region["code"])
            indexes = [index for index, _ in region["cells"]]
            self.assertEqual(indexes, sorted(set(indexes)), region["code"])
            for index, share in region["cells"]:
                self.assertTrue(0 < share <= 1, (region["code"], index, share))
                total[index] += share
        self.assertLessEqual(max(total), 1.01)

    def test_the_cell_of_athens_is_in_attica_and_of_patras_in_achaea(self):
        size = self.grid["cell_size_deg"]
        lookup = {(cell[0], cell[1]): index for index, cell in enumerate(self.grid["cells"])}
        names = [region["name"] for region in self.membership["regions"]]
        for (lat, lon), expected in (((37.98, 23.73), "Attica"), ((38.20, 21.73), "Achaea"),
                                     ((40.64, 22.94), "Thessaloniki"), ((35.34, 25.14), "Heraklion")):
            row = int((lat - self.grid["lat_min"]) // size)
            col = int((lon - self.grid["lon_min"]) // size)
            unit = self.membership["cell_region"][lookup[(row, col)]]
            self.assertEqual(names[unit], expected)

    def test_the_areas_add_up_to_the_area_of_greece(self):
        total = sum(region["area_km2"] for region in self.membership["regions"])
        self.assertAlmostEqual(total, 131957, delta=1500)   # km², official figure

    def test_borders_refer_to_units_that_exist(self):
        codes = {region["code"] for region in self.membership["regions"]}
        self.assertGreater(len(self.borders["features"]), 60)
        for border in self.borders["features"]:
            properties = border["properties"]
            self.assertIn(properties["a"], codes)
            self.assertIn(properties["b"], codes)
            self.assertLess(properties["a"], properties["b"])
            self.assertIn(properties["kind"], ("prefecture", "region"))

    def test_every_file_carries_the_notice(self):
        for name in ("regions.geojson", "region-borders.geojson", "greece-outline.geojson",
                     "land.geojson"):
            document = json.loads((FRONTEND_DATA / name).read_text(encoding="utf-8"))
            self.assertIn("© EuroGeographics", document["attribution"], name)
        self.assertIn("© EuroGeographics", self.membership["attribution"])

    @needs_shapely
    def test_every_label_point_lies_inside_its_unit(self):
        for feature in self.regions["features"]:
            geometry = shape(feature["geometry"])
            self.assertTrue(geometry.is_valid, feature["properties"]["code"])
            lon, lat = feature["properties"]["label"]
            self.assertTrue(geometry.contains(Point(lon, lat)), feature["properties"]["code"])


if __name__ == "__main__":
    unittest.main()
