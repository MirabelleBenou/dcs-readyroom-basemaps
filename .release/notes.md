The Caucasus and Cold War Germany join Syria: their roads, railways, water, towns and forests are now drawn as the game has them, over the game's relief. Town names follow a list made for each theatre, so that the big cities keep their place.

### Added
- The Caucasus and Cold War Germany are now drawn from the game-data editions of their map layers (Airfield Charts AC-V1.19.0) and the game's relief; their borders still come from OpenStreetMap.
- Place names of a theatre drawn from DCS World data can follow a rule of its own: the `noms` key of its descriptor lists the cities, says which other names are written, and which are left out. Without it, nothing changes.
- Editions of map layers in the `couches-dcs-v1.4` format are read, next to `couches-dcs-v1.3`; their optional border file is checked and not drawn.

### Fixed
- The motorway exclusions of a theatre drawn from DCS World data, which takes only its borders from OpenStreetMap, no longer stop the build.

## Version numbers

Each release is a GitHub release tagged `BM-V<major>.<minor>.<patch>`; releases up to 0.2.4 were tagged `v<major>.<minor>.<patch>`:
- **major**: a redesign of the map style, or a change to the produced folder that breaks a map reading it;
- **minor**: a new theatre, layer or command, or a change visible on every map;
- **patch**: fixes.

A built basemap names the exact commit of the factory in its `manifeste.json`; there is no build number.
