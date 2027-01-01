![Base Maps — part of the Squadron Ready Room family](brand/banniere-readyroom-basemaps.png)

# dcs-readyroom-basemaps

A basemap factory for DCS World theatres. From an extent, OpenStreetMap extracts and the Copernicus DEM tiles it
produces a **servable folder**: vector tiles and shaded-relief tiles (PMTiles), two MapLibre GL styles (light and
dark) that draw a hand-drawn "paper map" look, a sprite, glyphs, the licence notices and a build manifest. A theatre
drawn from DCS World data can ask for a flying chart instead (see "The flying chart style").

> ☕ **This tool is free and open source, and will stay that way.** If it helps you, you can [support the project on Ko-fi](https://ko-fi.com/mirabellebenou). A big thank you for your support!

**What this repository is not:** it does not contain any tile, any OpenStreetMap extract or any elevation tile.
Everything is fetched or supplied when you run a build, and nothing but code, fonts and licences is committed
(see `.gitignore`). There is no `dist/` folder.

## Installation

Python 3.12 and Node 22 (Node is only needed for the test page).

```
python3.12 -m venv venv && . venv/bin/activate
pip install -r requirements.txt        # every version is pinned
npm ci                                 # maplibre-gl and pmtiles, served locally by the test page, never from a CDN
```

No compiled tool outside pip and npm is needed (no tippecanoe, no GDAL command line, no Java).

## The commands

```
python3.12 -m fabrique extraire-overpass --emprise zones/lattaquie.geojson --sortie lattaquie.osm.gz
python3.12 -m fabrique fabriquer --emprise zones/lattaquie.geojson --osm lattaquie.osm.gz \
        --cache-relief ../cache/ --sortie ../out/ [--bloc-zoom 8]
python3.12 -m fabrique theatre <name> --sortie <folder> --travail <folder> --cache <folder>
python3.12 -m fabrique verifier ../out/
```

* `extraire-overpass` fetches a small area (refused above 5 000 km2) into an `.osm.gz`. Overpass is queried over
  HTTP only, with a `User-Agent` naming this repository; 502 to 504 answers are retried after 30 to 45 s, five times
  at most. A build never calls Overpass: bigger areas are built from extracts such as Geofabrik's.
* `fabriquer` reads one or more `.osm`, `.osm.gz` or `.osm.pbf` files (sorted: nodes, ways, relations) and downloads
  the Copernicus tiles it needs into `--cache-relief`. An output folder that exists and is not empty is refused and
  nothing is written.
  Build outside the working tree (`../out/` above): the output folder is refused if it exists and is not empty,
  and a work folder `<sortie>.travail-*` (the on-disk spatial store, the node index, the elevation pyramid) is
  created next to it and erased at the end, even on error.
* `--bloc-zoom` (7 to 10, default 8) sets the size of the blocks the build is processed in: a block is one tile of
  that zoom and is processed whole in memory, everything else lives on disk. A smaller zoom means bigger blocks
  (more memory, faster); the output is byte-identical whatever the value. Peak memory depends on the block size,
  not on the extent; disk use (work folder) grows with the extent.
* `theatre` builds a whole theatre from its descriptor, unattended: see "Building a theatre" below.
* `verifier` replays the checks on a produced folder: no village anywhere, the licence notices, the colour
  syntax of both styles and, for the paper map, their colour saturation, that nothing lies outside the extent, that
  every glyph range the styles can ask for exists, and how many names were written or left silent per class. It also checks the layout of
  the folder: exactly `fond.pmtiles`, `relief.pmtiles`, `style-clair.json`, `style-sombre.json`, `sprite/`, `glyphs/`,
  `LICENCE.txt` and `manifeste.json` at the root, files in mode 644, folders in 755, no symbolic link, relative
  addresses only (`pmtiles://./...`, `./...`, no `..` segment) for the sources, the sprite and the glyphs of both styles, and a
  `fabrique.commit` in the manifest. It exits with 0 or 1.

The extent is a GeoJSON file holding a `Polygon` or a `MultiPolygon` in WGS84; nothing is written outside it.
`zones/lattaquie.geojson` is a 50 x 50 km test square.

## Building a theatre

`fabriquer` takes its inputs on the command line. `theatre` is the same build for a whole theatre, meant to be run by a
launcher in a locked-down container with nobody watching: everything it needs is named by a **descriptor**, and
everything it writes goes to three folders you give it.

```
python3.12 -B -m fabrique theatre essai-lattaquie --sortie /run/out/sortie --travail /run/out/travail --cache /var/cache/fonds
```

**The descriptor** is `theatres/<name>.json`, read from the code's own tree. The name matches
`^[a-z0-9][a-z0-9-]{0,31}$` and equals the file name without `.json`. Keys, and no others (an unknown or a missing key
is refused):

* `nom`: the name;
* `emprise`: a path relative to the repository root, under `zones/`, to a GeoJSON extent (as for `fabriquer`);
* `osm`: a non-empty list of `https://` addresses (nothing else is accepted, no credentials, no query string), each
  ending in `.osm.pbf`, `.osm.gz` or `.osm`;
* `bloc_zoom` (optional): 7 to 10, 8 by default.
* `exclusions` (optional): corrections of the present-day map for an earlier period, in up to three lists, none empty
  and no other key:
  * `autoroutes`: `{"ref": "<ref>"}` removes the motorways (and motorway links) whose `ref` (split on `;`, spaces
    ignored) is that one; an optional `zone` `[lon_min, lat_min, lon_max, lat_max]` (WGS84) restricts the rule to the
    ways whose midpoint, halfway along their length, falls in that box;
  * `frontieres_effacees`: `{"pays": ["XX", "YY"]}` no longer draws a national border (`admin_level=2`) that lies
    between two country relations (read from `ISO3166-1:alpha2`) that are all in the list;
  * `frontieres_ajoutees`: `{"a": [["<admin_level>", "<name>"]], "b": [["<admin_level>", "<name>"]], "zone": [...]}` draws, as a national
    border, the administrative boundary ways that belong to a relation of `a` and to a relation of `b` (each entry is
    `[admin_level, name]`, the name exact); `zone` as above, optional.

  Before the main read, each extract is read once for its relations only (which ways belong to which country or named
  area). A rule that matches nothing, or a named area that no relation carries, stops the build before any tile is
  written. The build log gives one `exclusion :` line per rule (number of ways, ground length in km; for
  `frontieres_effacees`, also the km per pair of countries), then a line `frontières tracées par paire :` with the km of
  every national border drawn, per pair of countries (`?` when a way belongs to fewer than two coded relations). A
  descriptor without `exclusions` is read, and builds, exactly as before.

`theatres/essai-lattaquie.json` is a small test theatre (the 50 x 50 km test square, read from a whole-country extract).

`theatres/syria.json`, `theatres/germanycw.json` and `theatres/caucasus.json` are the three DCS World theatres. The Syria extent, `zones/syria.geojson`, is the real edge of the game's F10 map: a rectangle of the game's grid (x from −496,027 to 474,598 m, z from −696,977 to 726,477 m), drawn in longitude and latitude. The GermanyCW and Caucasus extents, `zones/<name>.geojson`, are the union of the theatre's map tiles at zoom 10 (as served by DCS Olympus) widened by 20 km and of the convex hull of its airfields (pydcs 1.0.0) widened by 50 km, holes filled. Each descriptor lists, main country first, every Geofabrik extract whose country reaches into that extent; an object found in two extracts is kept once. These are big builds: about 2 GB (Syria), 12 GB (GermanyCW) and 2.3 GB (Caucasus) of extracts to download, and 20 to 30 GB of work folder each, more for Syria.

`theatres/kola.json`, `theatres/afghanistan.json`, `theatres/sinai.json`, `theatres/marianaislands.json`, `theatres/persiangulf.json` and `theatres/nevada.json` are six more DCS World theatres. Their extent, `zones/<name>.geojson`, is the convex hull of the theatre's airfields (pydcs 1.0.0) widened by 50 km; it can be replaced by the real edge of the game's F10 map once that edge is measured. Each descriptor lists, main country first, every Geofabrik extract whose country reaches into that extent.

`theatres/normandy.json` and `theatres/thechannel.json` are two more, built the same way. France is listed by Geofabrik's regional extracts, as in `theatres/germanycw.json`, and the United Kingdom by its England extract.

Run it with `python -B` (or `PYTHONDONTWRITEBYTECODE=1`): Python would otherwise try to write `__pycache__` folders into
the code tree, which a locked-down container keeps read-only.

**The three folders.** Before anything is written the command checks, and refuses with a non-zero exit code and a plain
message: the descriptor; that `--sortie` does not exist and its parent does; that `--travail` exists and is empty (and
is on the same file system as the parent of `--sortie`); that `--cache` exists; that the three folders do not overlap
(by real path: `--sortie` is not under `--travail` or `--cache`, and neither of those two is under the other, or the same);
and the commit (see `FABRIQUE_COMMIT` below).

* `--sortie`: appears at the end, by a single `os.replace` from the work folder, complete and verified. Files are in
  mode 644 and folders in 755, whatever the umask; there is no symbolic link.
* `--travail`: everything temporary lives there (the spatial store, the node index, the elevation pyramid, SQLite and
  GDAL temporary files, the folder being built). It is empty when the command ends, on success and on error; the folder
  itself stays.
* `--cache`: kept from one build to the next, and the only thing that is. `relief/` holds the Copernicus tiles (as for
  `fabriquer`); `osm/` holds each extract under `<first 16 hex digits of the sha256 of its address>-<file name of the
  address>`. An extract that is in the cache is used **without touching the network**; one that is not is downloaded
  over HTTPS into a `.part` file of the same folder: status 200, size equal to
  `Content-Length` when the header is there, a header pyosmium can read, then `os.replace`. Any error removes the
  `.part` file and fails the build. **To refresh an extract, remove it from the cache.**

Nothing is written outside these three folders and `/tmp`; the network is used for HTTPS only, towards the addresses of
the descriptor and the Copernicus buckets, never Overpass. **The extracts** follow a redirection to a mirror on another
host, provided it stays on HTTPS, on port 443 and without credentials in the address; any other redirection is refused. A redirection to a mirror over plain HTTP is retried over HTTPS at the same host and path; if the mirror does not answer over HTTPS, the build stops with a message that names it. An
extract served by a mirror on another host is kept like one served by the host of its address: status 200, size equal to
`Content-Length`, a readable header; no checksum is requested. When it happens, the log says
`progression : extraits OpenStreetMap : <name> servi par <host>`. **The
elevation tiles** follow no redirection to another host (or port), nor out of HTTPS; a redirection to the same host over
HTTPS is followed.

**`FABRIQUE_COMMIT`.** When the environment variable is set it must be 40 lowercase hexadecimal digits (otherwise the
build is refused before anything is written); the manifest then carries `fabrique: {"commit": <value>, "modifie":
false}` and Git is never called, so a container needs neither Git nor a `.git` folder. When it is absent the manifest
asks Git, as `fabriquer` does, and `theatre` refuses before writing anything if Git does not give a 40-digit commit
either; the final check requires the manifest to carry such a `fabrique.commit`. (`verifier` alone still accepts
`"inconnu"`, which a local `fabriquer` writes from an archive without `.git`, and logs a warning.)

**Progress.** Lines `progression : <step> <n>/<total>` go to the standard output at every change of step, at every
block (and every row band of the elevation and sea steps), and, whatever happens, at most 20 s after the previous one:
a heartbeat repeats the step and the elapsed time. They carry no address and no secret. The rest of the log (`[ 12.3 s]
step`) is unchanged.

**Exit code.** 0 if and only if the output folder is complete, passes the checks of `verifier` and is in place. A work folder that is not empty
after the clean-up is a failure too, even after a successful placement. Any
other case: non-zero (2 for a refusal or a failure, with `erreur : <message>` on the standard error; 143 when the
process is terminated, the work folder being emptied first) and `--sortie` absent.

**Dependencies.** `requirements-fabrique.txt` is the closed list of runtime dependencies (every transitive one, each
pinned with `==` at the version of `requirements.txt`; no browser, no test tool). It installs in a fresh Python 3.12
virtual environment, x86_64, without any system package:

```
python3.12 -m venv /opt/fabrique && /opt/fabrique/bin/pip install --no-deps --only-binary :all: -r requirements-fabrique.txt
```

`requirements.txt` stays the development environment.

**Resources.** The work folder holds the elevation pyramid and the on-disk spatial store: about 3.1 GB for a 90 000 km2
extent (3 x 3 degrees at 35 N), growing linearly with the area (plan for roughly 26 GB for 750 000 km2); that build
takes about 17 minutes on two cores and peaks at about 600 MB. GDAL's block cache is capped at 64 MB for the run
(set `GDAL_CACHEMAX` to choose another value), so that memory does not depend on the machine's.

**Memory.** The step whose memory grew with the area, the sea (which pixels of the zoom 10 grid are sea: low
pixels connected to the border of the extent and holding a seed), runs in row bands: the grids are packed one bit per
pixel and the labelling is done band by band, so the output is byte-identical to the previous whole-grid computation.

A theatre can be drawn from DCS World data instead: its descriptor then has a `dcs` key naming an edition of map layers taken from the game (a `.zip` with its sha256) and the sha256 of the game's relief tiles, given with `--relief-dcs <folder>`. Borders still come from OpenStreetMap; nothing comes from Copernicus. A basemap built this way is for non-commercial use only. Its optional `noms` key says which place names are written: `villes` lists the cities, `bourgs` is `"capitales"` (the names the game writes in capitals, then one name per remaining built-up area) or `"tous"` (every name), and `exclus` lists the names to leave out; without it, each built-up area gets its shortest name.

## The produced folder

| file | content |
|---|---|
| `fond.pmtiles` | vector tiles (MVT), zooms 5 to 14 |
| `relief.pmtiles` | shaded relief, WebP 512 px tiles with alpha (ink on transparent), zooms 5 to 12 |
| `style-clair.json`, `style-sombre.json` | the two themes; **the same tiles** (the flying chart has one drawing, in both files) |
| `sprite/` | `papier.json`, `papier.png`, `papier@2x.json`, `papier@2x.png` |
| `glyphs/<fontstack>/<start>-<end>.pbf` | paper map, three stacks: `Special Elite,JetBrains Mono` (names; a glyph comes from Special Elite when it has it, else from JetBrains Mono), `JetBrains Mono` (grid) and `Special Elite`; ranges 0-255 to 1024-1279 plus the blocks that hold glyphs |
| `LICENCE.txt` | the notices (one paragraph per source present in the manifest) |
| `manifeste.json` | the inputs (path or address, size, sha256), tool versions, settings |

Vector layers: `mer`, `rivage`, `eau`, `cours_eau`, `courbes`, `forets` (tree points, never fills), `localites`,
`lieux` (cities and towns only), `routes`, `rail`, `pistes`, `frontieres`, `grille` (the MGRS grid, cut at UTM zone
boundaries). The hand-drawn wobble of lines and outlines is baked into the geometry, per zoom band
(5-6, 7-8, 9-10, 11-12, 13-14); runways and the grid stay straight. Villages, hamlets, isolated dwellings and
localities are never drawn, at any zoom, and have no name.

Names: the first of `name:en`, `int_name`, `name`. A name with a character that neither font holds is not written
(the OSM id goes to the build log) rather than drawn with missing letters; `verifier` counts the names written and
left silent per class.

Builds are reproducible: the same inputs and the same tool versions give byte-identical tiles, styles, sprite and
glyphs. The manifest carries the only date, in `fabrique_le`, outside the part used to compare two builds.

## The flying chart style

A theatre drawn from DCS World data can be drawn as a military low-level flying chart, in the manner of the 1:500,000
Tactical Pilotage Charts: its descriptor adds `"habit": "tpc"` (the only value; it needs the `dcs` key). The produced
folder holds the same files and the manifest says `habit`. What differs:

* The edition of map layers may be in the `couches-dcs-v1.5` format, with two optional files,
  `lignes_electriques.geojson.gz` (power lines) and `batiments.geojson.gz` (building footprints). The build log and the
  manifest say which one is absent, and the chart is drawn without it; without buildings, town shapes come from the
  built-up areas of the edition.
* `style-clair.json` and `style-sombre.json` hold the same drawing (`tpc`, `tpc-sombre`): there is no night version yet.
* `glyphs/` holds four stacks, `Archivo SemiBold`, `Archivo Medium`, `Archivo Medium Italic` and `Jost SemiBold`.
* `relief.pmtiles` has a shading of its own, with no ink on flat ground.
* Nothing is wobbled: lines are only simplified.

Vector layers of `fond.pmtiles`, with their properties:

| layer | content and properties |
|---|---|
| `teintes` | elevation tints; `a`: lower bound in feet (500, 1000, 2000, 5000, 9000) |
| `courbes` | contours every 500 ft, and 250 ft; `ft`, and `r`: 2 for a multiple of 2000, 1 of 1000, else 0 |
| `bois` | woods below 1000 ft |
| `eau` | sea and lakes; `t`: `mer` or `lac` |
| `cours_eau`, `routes`, `rail` | rivers, roads, railways |
| `elec` | power lines |
| `villes` | town shapes; `km2` |
| `batiments` | building footprints, zooms 11 and up |
| `pistes`, `disques` | runways, and an 8,000 ft disc around each airfield |
| `ad` | one point per airfield; `n` name, `l` longest runway in hundreds of feet, `e` elevation in feet, `cap` runway heading |
| `lieux` | cities and towns; `place`, `nom`, `rang` |
| `cotes` | spot heights; `ft` |
| `mef` | safety altitude of each 30' square; `g` thousands and `p` hundreds of feet |
| `grat`, `ticks`, `gratl` | parallels and meridians every 30', minute ticks, labels (`n`, and `k`: `n` or `e`) |
| `utm`, `utml` | 10 km UTM grid (`c`: 1 on a 100 km line) and the letters of the squares (`n`) |
| `frontieres` | borders, from OpenStreetMap |

Limits:

* Safety altitudes count the terrain only, 200 ft above its highest point rounded up to the next 100 ft: no mast,
  tower or power line. A square where part of the ground is unknown has no figure.
* Only the routes of the power lines are surveyed: the pylons drawn along them are a motif, not their positions.
* Building footprints, when the edition has them, were read on the F10 map tiles published by the DCS Olympus project.

## Loading a style

The style URLs are relative to the style file (`pmtiles://./fond.pmtiles`, `./sprite/papier`,
`./glyphs/{fontstack}/{range}.pbf`). `web/charger-style.js` is a small dependency-free function that loads a style by
its URL and resolves those paths against it:

```js
const protocole = new pmtiles.Protocol();
maplibregl.addProtocol('pmtiles', protocole.tile);
const style = await chargerStyle('/fonds/lattaquie/style-clair.json');
const carte = new maplibregl.Map({ container: 'carte', style });
```

## Test page and renderer

`web/essai.html` is a local test page. `essais/rendre.py` serves a produced folder (with `Range` support) and
`web/`, opens the page in Chromium with every request outside `127.0.0.1` refused and counted, fits the map to a box,
waits for `idle` and writes a PNG; it also counts the 404 answers (the exit code is 0 only with no refused request,
no 404 and a non-empty image):

```
python3.12 essais/rendre.py ../out/ zones/lattaquie.geojson 1600x1600 clair vue_clair.png
python3.12 essais/rendre.py ../out/ carre:35.99,35.43,12 1200x1200 sombre detail_sombre.png
python3.12 essais/rendre.py ../out/ centre:36.0,35.43,7 1200x800 clair z07_clair.png
```

Chromium is taken from `/opt/pw-browsers` (or `CHROMIUM_PATH`); WebGL runs through SwiftShader.
`essais/comparer.py <A> <B>` compares two produced folders file by file (the manifest by its comparable part).
Run the tests with `python3.12 -m pytest -q`.

## Publishing a release (maintainers)

Releases are created by the workflow `.github/workflows/release.yml`, not by hand. On `main`, the `Unreleased` section of the CHANGELOG is first renamed to the new version (`## BM-V<x.y.z> — YYYY-MM-DD`). Then a branch `release/BM-V<x.y.z>` is pushed: that `main` commit plus files under `.release/` only — `notes.md` (the release text, ending with a `## Version numbers` paragraph copied word for word from the header of the CHANGELOG), any files to attach under `assets/` (most releases have none; a file over 100 MB, the limit of a git push, is pushed in parts `<name>.part001`, `<name>.part002`… that the workflow joins), and last `manifest.json` (tag, title, `main` commit, and the name, size and SHA-256 of each attached file).

The workflow checks all of it, creates the release with its files, publishes it as the latest release (which creates the tag on the `main` commit) and deletes the branch. If anything fails, nothing stays published and the branch gets `.release/FAILED.md` with the reason. A branch `release/essai-<name>` runs the same checks without publishing anything and writes `.release/CHECK.md`.

## Sources and licences

* Theatres built from DCS World data: map data and relief © Eagle Dynamics SA, non-commercial use only; borders from OpenStreetMap as below.
* Map data © OpenStreetMap contributors, available under the Open Database License (ODbL) v1.0,
  https://www.openstreetmap.org/copyright. The vector tiles are a Produced Work made available under the ODbL.
* Relief produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018
  provided under COPERNICUS by the European Union and ESA; all rights reserved (GLO-90 where GLO-30 is unavailable,
  with the same notice for WorldDEM-90). The exact notices are written into each build's `LICENCE.txt`.
* Fonts, in `polices/` with their full licence texts: Special Elite (Apache License 2.0) and JetBrains Mono (SIL Open
  Font License 1.1) for the paper map; Archivo and Jost (SIL Open Font License 1.1) for the flying chart.
* The code of this repository is under the MIT License (`LICENSE`).
* Squadron Ready Room insignia: original artwork of the project; lettering from Oswald (SIL Open Font License 1.1), converted to outlines. The banner is in `brand/`, with the font licence (`brand/OFL-Oswald.txt`).
