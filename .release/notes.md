Six more DCS World theatres can be built: Kola, Afghanistan, Sinai, Mariana Islands, Persian Gulf and Nevada.

**Six more theatres**
- `theatres/kola.json`, `theatres/afghanistan.json`, `theatres/sinai.json`, `theatres/marianaislands.json`, `theatres/persiangulf.json`, `theatres/nevada.json`: six more DCS World theatres, with their extents (`zones/`) and the Geofabrik extracts that cover them. Each extent is the convex hull of the theatre's airfields widened by 50 km.

## Version numbers

Each release is a GitHub release tagged `BM-V<major>.<minor>.<patch>`; releases up to 0.2.4 were tagged `v<major>.<minor>.<patch>`:
- **major**: a redesign of the map style, or a change to the produced folder that breaks a map reading it;
- **minor**: a new theatre, layer or command, or a change visible on every map;
- **patch**: fixes.

A built basemap names the exact commit of the factory in its `manifeste.json`; there is no build number.
