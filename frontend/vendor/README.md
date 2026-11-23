# frontend/vendor

Third-party browser libraries and font files, copied into the repository
instead of being loaded from a CDN. The map is the first thing a visitor (and
the thesis committee, during the demo) sees; a CDN outage or a blocked domain
on a university network should not blank it. Nothing here is built or
bundled: the pages load these files as they are.

| Library | Version | Files | Licence | Source |
|---|---|---|---|---|
| [MapLibre GL JS](https://maplibre.org/maplibre-gl-js/docs/) | 6.19.0 | `maplibre-gl/maplibre-gl.esm.js`, `maplibre-gl/maplibre-gl-worker.esm.js`, `maplibre-gl/maplibre-gl.css` | BSD-3-Clause (`maplibre-gl/LICENSE.txt`) | `npm pack maplibre-gl@6.19.0` → `package/dist/maplibre-gl.mjs`, `maplibre-gl-worker.mjs`, `maplibre-gl.css` |
| [d3-array](https://d3js.org/d3-array) | 3.2.5 | `d3/d3-array.min.js` | ISC (`d3/LICENSE`) | `npm pack d3-array@3.2.5` → `package/dist/` |
| [d3-contour](https://d3js.org/d3-contour) | 4.0.3 | `d3/d3-contour.min.js` | ISC (`d3/LICENSE`) | `npm pack d3-contour@4.0.3` → `package/dist/` |
| [Montserrat](https://fontsource.org/fonts/montserrat) | Fontsource 5.3.0 | `fonts/montserrat-latin-*.woff2`, `fonts/montserrat-latin-ext-*.woff2` (500, 600, 500 italic) | SIL OFL 1.1 (`fonts/LICENSE-Montserrat.txt`) | `npm pack @fontsource/montserrat@5.3.0` → `package/files/` |
| [Manrope](https://fontsource.org/fonts/manrope) | Fontsource 5.3.0 | `fonts/manrope-greek-*.woff2` (500, 600) | SIL OFL 1.1 (`fonts/LICENSE-Manrope.txt`) | `npm pack @fontsource/manrope@5.3.0` → `package/files/` |

What each is for:

- **MapLibre GL JS** draws the map (`js/map.js`, `js/mapstyle.js`,
  `js/maplayers.js`). Version 6 is published only as ES modules and needs
  WebGL 2; it runs part of its work in a web worker, which is the second
  file.
- **d3-contour** (with **d3-array**, which it needs) computes the filled
  contours of the map's "Smooth" view from the grid's values. Classic
  scripts: together they define the global `d3`.
- **The fonts** are what the map's labels are drawn with (the style's
  `font-faces`, `js/mapstyle.js`): Montserrat for Latin letters, Manrope for
  Greek ones, the same pair the rest of the site takes from Google Fonts.
  With the files here the labels need no glyph server and look the same with
  or without the background tiles.

## Two changes to the MapLibre files

The d3 files, the stylesheet and the font files are byte-for-byte copies of
the published packages. The two MapLibre scripts differ from the package in
two ways, both needed to serve them from a plain static folder:

1. **Renamed** from `.mjs` to `.esm.js`. Browsers refuse a module script
   that is not served with a JavaScript MIME type, and not every static
   server knows `.mjs` (the backend sends `X-Content-Type-Options: nosniff`,
   so there is no second guess). `.js` is served correctly everywhere.
2. **The last line removed** (`//# sourceMappingURL=…`), because the source
   maps (6 MB and 3 MB) are not copied and the browser's developer tools
   would ask for them on every load.

Because of the rename, MapLibre cannot find its worker by itself (it looks
for `maplibre-gl-worker.mjs` beside the main file), so `js/map.js` names it:
`maplibregl.setWorkerUrl(new URL("../vendor/maplibre-gl/maplibre-gl-worker.esm.js", import.meta.url).href)`.

SHA-256 of the files as they are here:

```
c3255d4ab4d0e1e182d3db89554d5b07108ca63931126beeeb8fa13c5559f81e  maplibre-gl/maplibre-gl.esm.js
806927955082e0d5b5c970ccef2b7c059f7f955397ab782128d6333490c34caa  maplibre-gl/maplibre-gl-worker.esm.js
a90798a1953017790e590f7e1bd35ff103a8a4263972cb47290b78adf86f8c20  maplibre-gl/maplibre-gl.css
468f7b9ed38d6322083da4d5ae9fa57d47784f964f16dcff96e413d16cc8f9d9  d3/d3-array.min.js
f4304e926df90167962cd9c0725956546c1a5f54222b6786a0cefbec221a8d62  d3/d3-contour.min.js
2b53300fb9471520df2f4905847fb7a209879b2029ae893c05c6ee346b1320cd  fonts/montserrat-latin-500-normal.woff2
d857325c360f7128b347ca924c1974967aaa886ba47dad22e4042d6c38b26a83  fonts/montserrat-latin-600-normal.woff2
c61f4442447c203e0562cc8023a3765fcb322a693498b1ea2f643385b60571b9  fonts/montserrat-latin-500-italic.woff2
e28f60d292d6574d2cb5c0b63fd3e893ae6d9a17d698afc9d037643dcfde4228  fonts/montserrat-latin-ext-500-normal.woff2
1d8a4af6a50cc4f7561e8484d5bff39acda90016b8e8cbb5cee69c253bb02750  fonts/montserrat-latin-ext-600-normal.woff2
3d0d8ee644cbe5476b6a044b76c3ba7dd15072a8001cb6cd2d4c351f72d53d5f  fonts/montserrat-latin-ext-500-italic.woff2
68c1619731941dd395b6b2c1ac05d2588815758eabcd5785cf579b10e9a94d27  fonts/manrope-greek-500-normal.woff2
18d69aa241a76095c4c5f8c224abe6519ff60db3b4085e843d59fb4965a4eebd  fonts/manrope-greek-600-normal.woff2
```

To check the two MapLibre scripts against the package, drop the package
file's last line first:

```
npm pack maplibre-gl@6.19.0 && tar -xzf maplibre-gl-6.19.0.tgz
sed '$d' package/dist/maplibre-gl.mjs | sha256sum
sed '$d' package/dist/maplibre-gl-worker.mjs | sha256sum
```

To upgrade, replace the files from the new package the same way and update
the table and the checksums. Before a new major version of MapLibre read its
changelog: the style properties `js/mapstyle.js` relies on (`font-faces`)
and the worker set-up are the parts most likely to move.

## What still comes from the network

- The **background map**: vector tiles of OpenStreetMap data from OpenFreeMap
  (`../README.md`, "Map engine and basemap"). When they cannot be reached the
  map falls back to the coastlines in `../data/land.geojson`, so the data is
  shown either way.
- The **page fonts** (Google Fonts) and **Chart.js** on the dashboard (jsDelivr).
  Without them the pages use system fonts and the dashboard's charts are
  missing; the map and the health status page do not depend on either.

## History

- Leaflet 1.9.4 drew the map until 21 November 2026, when MapLibre GL JS
  replaced it; its folder (`leaflet/`) was removed with the project's own
  `js/heatlayer.js`, which painted the grid on a canvas above it.
- Leaflet.heat (0.2.0) was vendored here until November 2026, when the
  city-blob map was replaced by the Greece-wide grid.
