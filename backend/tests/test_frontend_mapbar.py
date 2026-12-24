"""The bar over the map and the arrow that hides the panel (frontend/index.html, js/mapbar.js, js/mapfold.js).

The bar itself can be seen only in a browser. These tests keep what the files
can show: its three fields open panels that exist, and the map of several
allergens rests on something true of the backend, that every variable it may
combine has the same five published levels.
"""

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.routes.site import frontend_dir  # noqa: E402
from app.services import grid_frames as gf  # noqa: E402

FRONTEND = frontend_dir()


@unittest.skipIf(FRONTEND is None, "the frontend is not beside the backend here")
class TestMapBar(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.page = (FRONTEND / "index.html").read_text(encoding="utf-8")
        cls.map_script = (FRONTEND / "js" / "map.js").read_text(encoding="utf-8")

    def test_the_fields_are_where_what_when_and_each_opens_its_panel(self):
        fields = re.findall(r'data-field="(\w+)" aria-expanded="false" aria-controls="(\w+)"', self.page)
        self.assertEqual([name for name, _ in fields], ["where", "what", "when"])
        for _, panel in fields:
            self.assertRegex(self.page, rf'<div class="bar-panel" id="{panel}"[^>]* hidden>')

    def test_every_element_the_map_asks_for_by_its_id_exists(self):
        ids = set(re.findall(r'\sid="([\w-]+)"', self.page))
        for script in ("map.js", "mapbar.js", "mapfold.js", "crowdmap.js"):
            source = (FRONTEND / "js" / script).read_text(encoding="utf-8")
            for name in re.findall(r'(?:\$|getElementById)\("([\w-]+)"\)', source):
                self.assertIn(name, ids, f"{script}: {name}")

    def test_the_arrow_names_the_panel_it_hides_and_moves_at_the_speed_of_the_styles(self):
        self.assertRegex(self.page, r'id="panelFold" aria-controls="mapPanel" aria-expanded="true"')
        script = (FRONTEND / "js" / "mapfold.js").read_text(encoding="utf-8")
        styles = (FRONTEND / "css" / "style.css").read_text(encoding="utf-8")
        milliseconds = int(re.search(r"const DURATION_MS = (\d+);", script).group(1))
        times = re.findall(r"transition: translate ([\d.]+)s", styles)
        self.assertEqual({round(float(time) * 1000) for time in times}, {milliseconds})

    def test_variables_that_can_be_combined_share_the_same_levels(self):
        names = re.search(r"const LEVEL_NAMES = \[(.*?)\];", self.map_script).group(1)
        names = re.findall(r'"([^"]+)"', names)
        scales = [gf.scale_for(variable) for variable in gf.VARIABLES]
        combined = [scale for scale in scales if scale["kind"] == "levels"]
        self.assertGreater(len(combined), 1)
        for scale in combined:
            self.assertEqual(scale["levels"], names)
            self.assertEqual(len(scale["edges"]), len(names) - 1)
            self.assertGreater(scale["edges"][0], 0)       # positions divide by the first edge
            self.assertEqual(scale["edges"], sorted(set(scale["edges"])))


if __name__ == "__main__":
    unittest.main()
