# frontend/vendor

Third-party browser libraries, copied into the repository instead of being
loaded from a CDN. The map is the first thing a visitor (and the thesis
committee, during the demo) sees; a CDN outage or a blocked domain on a
university network should not blank it. The files are unmodified copies of
the published npm packages.

| Library | Version | Files | Licence | Source |
|---|---|---|---|---|
| [Leaflet](https://leafletjs.com) | 1.9.4 | `leaflet/leaflet.js`, `leaflet/leaflet.css`, `leaflet/images/` | BSD-2-Clause (`leaflet/LICENSE`) | `npm pack leaflet@1.9.4` → `package/dist/` |
| [Leaflet.heat](https://github.com/Leaflet/Leaflet.heat) (includes simpleheat) | 0.2.0 | `leaflet-heat/leaflet-heat.js` | BSD-2-Clause (`leaflet-heat/LICENSE`) | `npm pack leaflet.heat@0.2.0` → `package/dist/` |

SHA-256 of the copied files, to check they are untouched:

```
db49d009c841f5ca34a888c96511ae936fd9f5533e90d8b2c4d57596f4e5641a  leaflet/leaflet.js
a7837102824184820dfa198d1ebcd109ff6d0ff9a2672a074b9a1b4d147d04c6  leaflet/leaflet.css
eb952aae5806a1102729f291bab887dde783ace859819a354827a776e73e486a  leaflet-heat/leaflet-heat.js
```

To upgrade, replace the files from the new package and update this table.
The map tiles themselves still come from OpenStreetMap's tile servers
(see `../README.md`), so the map needs an internet connection either way.
