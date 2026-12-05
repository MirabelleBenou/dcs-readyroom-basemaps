A theatre build no longer stops when an OpenStreetMap extract is redirected to a mirror over plain HTTP.

**Mirrors over plain HTTP**
- An OpenStreetMap extract redirected to a mirror over plain HTTP is now fetched over HTTPS from the same mirror and path; if the mirror does not answer over HTTPS, the build stops with a message that names it.

## Version numbers

Each release is a GitHub release tagged `BM-V<major>.<minor>.<patch>`; releases up to 0.2.4 were tagged `v<major>.<minor>.<patch>`:
- **major**: a redesign of the map style, or a change to the produced folder that breaks a map reading it;
- **minor**: a new theatre, layer or command, or a change visible on every map;
- **patch**: fixes.

A built basemap names the exact commit of the factory in its `manifeste.json`; there is no build number.
