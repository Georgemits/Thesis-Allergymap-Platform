"""One value per prefecture (νομός), computed from a grid frame.

The map can colour Greece cell by cell or prefecture by prefecture. A frame
holds one value per cell (`app.services.grid_frames`); this module reduces it
to one value per prefecture, for the 51 prefectures and Mount Athos.

Which cells belong to which prefecture is not worked out here. It is read
from ``app/data/greece_regions.json``, written once by
``data_collection/make_regions.py`` from the Eurostat/GISCO boundaries: for
every prefecture, the cells it reaches into and the share of each cell that
is that prefecture's land. That file is built for one grid; when the grid in
the database is another one, there are no prefecture values and the map
falls back to the cells (`index_for_grid` returns None).

The two figures
---------------
``mean``
    The average over the prefecture's land: every cell counts by the area of
    it that lies in the prefecture, which is its share of the cell times the
    cell's own area (cells are equal in degrees, so narrower towards the
    north: the cosine of the latitude). A cell without a value is left out of
    both the sum and the weights, exactly as on the map, so missing data
    never reads as zero. This is the figure the prefecture is coloured by.
``max``
    The highest cell value among the cells that lie in the prefecture by at
    least `PEAK_MIN_SHARE` of their area, so that a cell which only brushes
    the border does not speak for the neighbour's peak. A prefecture with no
    such cell (an islet-sized one) uses every cell it touches.

A regional mean hides what the cells show, which is why both are served and
why the page offers the cell view next to this one.

Like the rest of `app.services`, nothing here touches Flask or MongoDB.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

#: Written by data_collection/make_regions.py.
DEFAULT_MEMBERSHIP_PATH = Path(__file__).resolve().parent.parent / "data" / "greece_regions.json"

#: A cell counts towards a prefecture's ``max`` when at least this share of
#: the cell lies in the prefecture.
PEAK_MIN_SHARE = 0.1

#: Decimals of the served figures, as for the cell values of a frame.
VALUE_DECIMALS = 1

#: What the page is told about the figures.
NOTE = (
    "A prefecture's value is the average of the grid cells over its land, each cell "
    "counted by the area of it that lies in the prefecture; the highest cell is given "
    "beside it. The units are the 51 prefectures as they stood until 2010 (NUTS 2010 "
    "level 3) and Mount Athos."
)

_membership_cache: dict = {}
_index_cache: dict = {}


def clear_cache() -> None:
    """Forget the loaded membership files and the indexes built from them."""
    _membership_cache.clear()
    _index_cache.clear()


def load_membership(path: Path | None = None) -> dict | None:
    """Read the membership file, once per path.

    Args:
        path: The file; `DEFAULT_MEMBERSHIP_PATH` when None.

    Returns:
        The parsed document, or None when the file is missing or unreadable:
        the map then works without the prefecture view instead of failing.
    """
    target = Path(path) if path is not None else DEFAULT_MEMBERSHIP_PATH
    key = str(target)
    if key not in _membership_cache:
        try:
            _membership_cache[key] = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _membership_cache[key] = None
    return _membership_cache[key]


class RegionIndex:
    """The prefectures of one grid, ready to reduce frames.

    Attributes:
        grid_id: The grid the index was built for.
        n_cells: That grid's cell count.
        regions: The prefecture records of the membership file, in order;
            position in this list is the prefecture's index everywhere
            (the frame arrays, the page's polygon ids).
        attribution: The notice that must accompany the boundaries.
        source: Where the boundaries come from.
    """

    def __init__(self, membership: dict, grid: dict):
        """Build the index.

        Args:
            membership: A document from `load_membership`.
            grid: The grid definition (``env_grids`` document or the
                collector's file): needs ``cells``, ``lat_min`` and
                ``cell_size_deg``.

        Raises:
            ValueError: If the membership was built for another grid, or
                names a cell the grid does not have.
        """
        grid_id = grid.get("_id") or grid.get("grid_id")
        n_cells = len(grid["cells"])
        if membership.get("grid_id") != grid_id or membership.get("n_cells") != n_cells:
            raise ValueError(
                f"the prefecture file is for grid {membership.get('grid_id')!r} "
                f"({membership.get('n_cells')} cells), the stored grid is {grid_id!r} ({n_cells})")
        self.grid_id = grid_id
        self.n_cells = n_cells
        self.regions = membership["regions"]
        self.attribution = membership.get("attribution")
        self.source = membership.get("source")
        size = grid["cell_size_deg"]
        self._cells, self._weights, self._peaks = [], [], []
        for region in self.regions:
            indexes = np.array([entry[0] for entry in region["cells"]], dtype=np.int64)
            shares = np.array([entry[1] for entry in region["cells"]], dtype=np.float64)
            if indexes.size and (indexes.min() < 0 or indexes.max() >= n_cells):
                raise ValueError(f"prefecture {region.get('code')} names a cell outside the grid")
            rows = np.array([grid["cells"][int(index)][0] for index in indexes], dtype=np.float64)
            latitudes = np.radians(grid["lat_min"] + (rows + 0.5) * size)
            self._cells.append(indexes)
            self._weights.append(shares * np.cos(latitudes))
            peaks = shares >= PEAK_MIN_SHARE
            self._peaks.append(peaks if peaks.any() else np.ones_like(peaks, dtype=bool))
        cell_region = membership.get("cell_region") or []
        self._cell_region = cell_region if len(cell_region) == n_cells else [None] * n_cells
        self._by_code = {region["code"]: position for position, region in enumerate(self.regions)}

    def __len__(self) -> int:
        return len(self.regions)

    def position(self, key) -> int | None:
        """The index of a prefecture given its code or its index as text.

        Examples:
            ``position("EL300")`` and ``position("41")`` name the same
            prefecture when Attica is the 42nd in the list.
        """
        text = str(key).strip()
        if text in self._by_code:
            return self._by_code[text]
        if text.isdigit() and int(text) < len(self.regions):
            return int(text)
        return None

    def region_of_cell(self, cell_index: int) -> int | None:
        """The prefecture holding most of a cell, or None (open sea, an islet)."""
        if cell_index is None or not 0 <= cell_index < self.n_cells:
            return None
        return self._cell_region[cell_index]

    def summary(self, position: int) -> dict:
        """Name and place of one prefecture, without its cell list."""
        region = self.regions[position]
        return {
            "index": position,
            "code": region["code"],
            "name": region["name"],
            "name_el": region["name_el"],
            "region": region.get("region"),
            "region_el": region.get("region_el"),
        }

    def catalogue(self) -> list:
        """Every prefecture, in index order, as the page lists them."""
        return [
            {**self.summary(position),
             "label": region.get("label"),
             "area_km2": region.get("area_km2"),
             "cells": len(region["cells"])}
            for position, region in enumerate(self.regions)
        ]

    def reduce_one(self, values, position: int) -> dict:
        """Mean and maximum of one frame over one prefecture.

        Args:
            values: The frame, one value per cell (NaN where missing).
            position: The prefecture's index.

        Returns:
            ``{"mean", "max", "cells"}``: the figures rounded to one decimal
            (None when no cell of the prefecture has a value) and the number
            of its cells that had one.
        """
        cells = self._cells[position]
        if cells.size == 0:
            return {"mean": None, "max": None, "cells": 0}
        picked = np.asarray(values, dtype=np.float64)[cells]
        valid = ~np.isnan(picked)
        count = int(valid.sum())
        if not count:
            return {"mean": None, "max": None, "cells": 0}
        weights = self._weights[position][valid]
        total = float(weights.sum())
        mean = float((picked[valid] * weights).sum() / total) if total > 0 else float(picked[valid].mean())
        peaks = valid & self._peaks[position]
        peak = float(picked[peaks].max()) if peaks.any() else float(picked[valid].max())
        return {"mean": _rounded(mean), "max": _rounded(peak), "cells": count}

    def reduce(self, values) -> dict:
        """Mean and maximum of one frame over every prefecture.

        Args:
            values: The frame, one value per cell (NaN where missing).

        Returns:
            ``{"mean": [...], "max": [...]}``, each in prefecture order, None
            where a prefecture has no value.

        Raises:
            ValueError: If the frame is not this grid's length.
        """
        array = np.asarray(values, dtype=np.float64)
        if array.shape[0] != self.n_cells:
            raise ValueError(f"frame holds {array.shape[0]} values, grid has {self.n_cells} cells")
        means, peaks = [], []
        for position in range(len(self.regions)):
            figures = self.reduce_one(array, position)
            means.append(figures["mean"])
            peaks.append(figures["max"])
        return {"mean": means, "max": peaks}


def _rounded(value: float):
    """One decimal, or None for a value that is not a number."""
    if value is None or math.isnan(value):
        return None
    return round(value, VALUE_DECIMALS)


def index_for_grid(grid: dict, path: Path | None = None) -> RegionIndex | None:
    """The prefecture index of a grid, or None when there is none for it.

    Args:
        grid: The grid definition.
        path: The membership file; the shipped one when None.

    Returns:
        A `RegionIndex`, built once per grid and file; None when the file is
        missing or was built for another grid.
    """
    target = Path(path) if path is not None else DEFAULT_MEMBERSHIP_PATH
    key = (str(target), grid.get("_id") or grid.get("grid_id"), len(grid["cells"]))
    if key not in _index_cache:
        membership = load_membership(target)
        try:
            _index_cache[key] = RegionIndex(membership, grid) if membership else None
        except (KeyError, TypeError, ValueError):
            _index_cache[key] = None
    return _index_cache[key]


def definition_block(index: RegionIndex | None) -> dict | None:
    """What the grid definition says about the prefectures.

    Returns:
        ``{"items": [...], "attribution", "source", "note", "peak_min_share"}``,
        or None when the grid has no prefecture index.
    """
    if index is None:
        return None
    return {
        "items": index.catalogue(),
        "attribution": index.attribution,
        "source": index.source,
        "note": NOTE,
        "peak_min_share": PEAK_MIN_SHARE,
    }
