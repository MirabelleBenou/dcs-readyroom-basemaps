"""Le style MapLibre de l'habit `tpc` : la carte de pilotage. Un seul dessin : `style-clair.json` et `style-sombre.json` le
portent tous deux, seul `name` change. Les couleurs et les épaisseurs sont arrêtées : elles ne se dérivent de rien.
"""

FOND = "fond"
# les piles de glyphes (voir `glyphes.POLICES_TPC`)
GRAS = ["Archivo SemiBold"]
FIN = ["Archivo Medium"]
COTE = ["Archivo Medium Italic"]
AERO = ["Jost SemiBold"]

BLEU = "#2e2e7f"
NOIR_NOM = "#141416"


def _z(*a):
    return ["interpolate", ["linear"], ["zoom"]] + list(a)


def _get(cle):
    return ["get", cle]


def _egal(cle, v):
    return ["==", ["get", cle], v]


def _couche(ident, genre, source_layer, paint, **kw):
    c = {"id": ident, "type": genre, "source": FOND, "source-layer": source_layer}
    c.update(kw)
    c["paint"] = paint
    return c


def _decalages(*paliers):
    """`text-variable-anchor-offset` par zoom : (zoom, dessus, dessous, gauche, droite)."""
    out = []
    for z, haut, bas, gauche, droite in paliers:
        out += [z, ["literal", ["top", [0, haut], "bottom", [0, bas], "left", [gauche, 0], "right", [droite, 0]]]]
    return _z(*out)


def _noms(ident, rang, taille, police, ecart, halo, largeur_halo, ancres=("bottom", "top", "left", "right"),
          plus=None, **kw):
    disposition = dict(plus or {})
    disposition.update({"text-field": _get("nom"), "text-font": police, "text-size": taille,
                        "text-variable-anchor": list(ancres), "text-radial-offset": ecart})
    return _couche(ident, "symbol", "lieux",
                   {"text-color": NOIR_NOM, "text-halo-color": halo, "text-halo-width": largeur_halo},
                   filter=_egal("rang", rang), layout=disposition, **kw)


def couches():
    """Les couches du style, dans leur ordre."""
    L = []
    ajouter = L.append
    rond = {"line-join": "round", "line-cap": "round"}
    joint = {"line-join": "round"}

    ajouter({"id": "fond", "type": "background", "paint": {"background-color": "#ffffff"}})
    ajouter(_couche("teintes", "fill", "teintes", {"fill-antialias": False, "fill-color": [
        "match", _get("a"), 500, "#ffffdd", 1000, "#fffebe", 2000, "#fdf19a", 5000, "#feda8a", "#fcbb6b"]}))
    ajouter({"id": "ombrage", "type": "raster", "source": "relief",
             "paint": {"raster-opacity": _z(7, 0.75, 10, 0.9, 13, 0.7), "raster-fade-duration": 0}})
    ajouter(_couche("bois", "fill", "bois", {"fill-color": "#c5df7d", "fill-antialias": False}))
    # les courbes
    ajouter(_couche("courbes", "line", "courbes",
                    {"line-color": "#76582f", "line-opacity": _z(8.2, 0.3, 9.2, 0.62, 12, 0.7),
                     "line-width": _z(8, 0.35, 10, 0.7, 13, 1.1)},
                    minzoom=8.2, filter=["all", ["!=", _get("ft"), 250], ["!=", _get("r"), 2]], layout=joint))
    ajouter(_couche("courbes250", "line", "courbes",
                    {"line-color": "#76582f", "line-opacity": 0.55, "line-width": _z(9, 0.4, 13, 1),
                     "line-dasharray": [7, 3]},
                    minzoom=9.3, filter=_egal("ft", 250)))
    ajouter(_couche("courbes2", "line", "courbes",
                    {"line-color": "#6d4f28", "line-opacity": _z(7, 0.45, 9.5, 0.85),
                     "line-width": _z(7, 0.4, 10, 1.15, 13, 1.9)},
                    filter=_egal("r", 2), layout=joint))
    # l'eau
    ajouter(_couche("eau", "fill", "eau", {"fill-color": ["match", _get("t"), "mer", "#def8ff", "#a5d9f7"],
                                           "fill-outline-color": "#3476aa"}))
    ajouter(_couche("eau-bord", "line", "eau", {"line-color": "#3476aa", "line-width": _z(7, 0.5, 12, 1.3)}))
    ajouter(_couche("rivieres", "line", "cours_eau",
                    {"line-color": "#3ca0d7", "line-width": _z(8, 0.35, 10, 0.9, 13, 1.8)}, minzoom=8))
    # la grille UTM, les frontières
    ajouter(_couche("utm10", "line", "utm", {"line-color": "#46a0e1", "line-width": 0.6, "line-opacity": 0.55},
                    minzoom=10.4, filter=_egal("c", 0)))
    ajouter(_couche("utm", "line", "utm", {"line-color": "#46a0e1", "line-width": _z(7, 0.8, 12, 1.6)},
                    filter=_egal("c", 1)))
    ajouter(_couche("frontieres", "line", "frontieres",
                    {"line-color": "#232326", "line-width": 1.4, "line-dasharray": [6, 3]}))
    # les villes et le bâti
    opacite_ville = _z(11.5, 1, 13, 0.55)
    ajouter(_couche("villes", "fill", "villes", {"fill-color": "#8c8b89", "fill-opacity": opacite_ville},
                    filter=[">", _get("km2"), 0.35]))
    ajouter(_couche("villes-petites", "fill", "villes", {"fill-color": "#8c8b89", "fill-opacity": opacite_ville},
                    minzoom=10, filter=["<=", _get("km2"), 0.35]))
    ajouter(_couche("villes-bord", "line", "villes", {"line-color": "#463c1e", "line-width": _z(8, 0.4, 12, 1)},
                    filter=[">", _get("km2"), 0.35]))
    ajouter(_couche("batiments", "fill", "batiments",
                    {"fill-color": "#26221c", "fill-opacity": _z(11.3, 0, 12, 0.85)}, minzoom=11.3))
    # les routes, le rail, les lignes électriques
    ajouter(_couche("routes-b", "line", "routes",
                    {"line-color": "#ffffff", "line-width": _z(10.5, 2.6, 13, 7), "line-opacity": _z(10.5, 0, 11.5, 0.8)},
                    minzoom=10.5, layout=rond))
    ajouter(_couche("routes", "line", "routes",
                    {"line-color": "#701e0e", "line-width": _z(7, 0.7, 9, 1.4, 11, 2.1, 13, 4)}, layout=rond))
    ajouter(_couche("rail", "line", "rail", {"line-color": "#1c1c1e", "line-width": _z(7, 0.6, 10, 1.3, 13, 2.2)},
                    layout=joint))
    ajouter({"id": "rail-t", "type": "symbol", "source": FOND, "source-layer": "rail", "minzoom": 8.4,
             "layout": {"symbol-placement": "line", "symbol-spacing": _z(8, 16, 13, 34), "icon-image": "barbule",
                        "icon-size": _z(8.4, 0.5, 11, 0.85, 13, 1.3), "icon-allow-overlap": True,
                        "icon-ignore-placement": True, "icon-padding": 0}})
    ajouter(_couche("elec", "line", "elec",
                    {"line-color": BLEU, "line-width": _z(8.8, 0.7, 10, 1.15, 13, 2),
                     "line-opacity": _z(8.8, 0.5, 10, 0.95)}, minzoom=8.8))
    ajouter({"id": "elec-p", "type": "symbol", "source": FOND, "source-layer": "elec", "minzoom": 9.2,
             "layout": {"symbol-placement": "line", "symbol-spacing": _z(9, 70, 13, 130), "icon-image": "pylone",
                        "icon-size": _z(9.2, 0.6, 13, 1.2), "icon-allow-overlap": True, "icon-ignore-placement": True}})
    # le graticule
    ajouter(_couche("grat", "line", "grat",
                    {"line-color": "#232326", "line-width": _z(7, 0.5, 11, 1), "line-opacity": 0.8}))
    ajouter(_couche("ticks", "line", "ticks", {"line-color": "#232326", "line-width": 0.8, "line-opacity": 0.8},
                    minzoom=8.3, maxzoom=12.5))
    # les aérodromes
    ajouter(_couche("disques", "fill", "disques", {"fill-color": BLEU, "fill-opacity": _z(10.6, 1, 11.9, 0.1)},
                    minzoom=9.6))
    ajouter(_couche("disques-b", "line", "disques", {"line-color": BLEU, "line-width": _z(9.6, 1, 13, 2.6)},
                    minzoom=9.6))
    blanc_puis_bleu = _z(10.6, "#ffffff", 11.9, BLEU)
    ajouter(_couche("pistes-l", "line", "pistes", {"line-color": blanc_puis_bleu, "line-width": _z(9.6, 2.4, 11, 3, 13, 1.5)},
                    minzoom=9.6))
    ajouter(_couche("pistes", "fill", "pistes", {"fill-color": blanc_puis_bleu}, minzoom=9.6))
    ajouter({"id": "ad", "type": "symbol", "source": FOND, "source-layer": "ad", "maxzoom": 9.6,
             "layout": {"icon-image": "terrain", "icon-rotate": _get("cap"), "icon-size": _z(7, 0.62, 9.6, 1.05),
                        "icon-allow-overlap": True, "icon-ignore-placement": True}})
    # les lettres UTM, les cotes des courbes, les points cotés
    ajouter(_couche("utml", "symbol", "utml", {"text-color": "#46a0e1", "text-opacity": 0.8}, minzoom=8,
                    layout={"text-field": _get("n"), "text-font": GRAS, "text-size": _z(8, 13, 11, 26),
                            "text-allow-overlap": False}))
    ajouter(_couche("courbes-n", "symbol", "courbes",
                    {"text-color": "#6d4f28", "text-halo-color": "rgba(255,250,214,.9)", "text-halo-width": 1.4},
                    minzoom=9.2, filter=["in", _get("ft"), ["literal", [250, 500, 1000, 2000, 4000, 5000, 6000, 8000,
                                                                        10000, 12000]]],
                    layout={"symbol-placement": "line", "symbol-spacing": 420, "text-field": ["to-string", _get("ft")],
                            "text-font": COTE, "text-size": _z(9.2, 9.5, 13, 12.5), "text-padding": 12}))
    ajouter(_couche("cotes", "symbol", "cotes",
                    {"text-color": "#1a1a1a", "text-halo-color": "rgba(255,250,214,.75)", "text-halo-width": 1.1},
                    minzoom=9.4,
                    layout={"symbol-sort-key": ["-", 0, _get("ft")], "icon-image": "point", "icon-size": 0.8,
                            "text-field": ["to-string", _get("ft")], "text-font": FIN,
                            "text-size": _z(9.4, 10, 13, 12.5), "text-variable-anchor": ["left", "right", "top"],
                            "text-radial-offset": 0.35}))
    # les noms
    n_loc = _noms("n-loc", 2, _z(9.2, 10.5, 13, 14), FIN, 0.45, "rgba(255,255,245,.88)", 1.5,
                  plus={"icon-image": "cercle", "icon-size": 0.8}, minzoom=9.2)
    n_loc["layout"]["text-optional"] = False
    ajouter(n_loc)
    ajouter(_noms("n-bourg", 1, _z(7.9, 10.5, 10, 14, 13, 18), GRAS, 0.75, "rgba(255,255,245,.9)", 1.7, minzoom=7.9))
    ajouter(_noms("n-ville", 0, _z(7, 12, 10, 17, 13, 23), GRAS, 0.9, "rgba(255,255,245,.9)", 1.9))
    ajouter(_couche("n-ad", "symbol", "ad",
                    {"text-color": BLEU, "text-halo-color": "rgba(255,255,250,.92)", "text-halo-width": 1.8}, minzoom=8,
                    layout={"text-field": ["concat", _get("n"), "/", ["to-string", _get("l")], "\n", ["to-string", _get("e")]],
                            "text-font": AERO, "text-size": _z(8, 10.5, 10, 13, 13, 17), "text-line-height": 1.02,
                            "text-max-width": 20,
                            "text-variable-anchor-offset": _decalages(
                                (8, 1.1, -1.1, 1.2, -1.2), (9.6, 1.3, -1.3, 1.4, -1.4), (11, 4.1, -3.5, 3.7, -3.7),
                                (12, 6.6, -6.1, 6.3, -6.3), (13, 10.6, -10.6, 10.9, -10.9), (14, 20, -20, 20.4, -20.4))}))
    # les étiquettes du graticule, les altitudes de sécurité
    for k, ancre, decalage in (("n", "bottom-right", [-0.6, -0.15]), ("e", "top-left", [0.4, 0.25])):
        ajouter(_couche("gratl-%s" % k, "symbol", "gratl",
                        {"text-color": "#232326", "text-halo-color": "#ffffff", "text-halo-width": 1.2},
                        filter=_egal("k", k),
                        layout={"text-field": _get("n"), "text-font": FIN, "text-size": _z(7, 10, 11, 14),
                                "text-anchor": ancre, "text-offset": decalage}))
    ajouter(_couche("mef", "symbol", "mef", {"text-color": BLEU, "text-opacity": _z(10, 1, 10.8, 0)},
                    minzoom=7.2, maxzoom=10.8,
                    layout={"text-field": ["format", _get("g"), {"font-scale": 1}, _get("p"),
                                           {"font-scale": 0.62, "vertical-align": "top"}],
                            "text-font": AERO, "text-size": _z(7.2, 22, 9, 36, 11, 56), "text-allow-overlap": True,
                            "text-padding": 0}))
    return L


def construire(attributions, centre=(0.0, 0.0), zoom=9.0, sombre=False):
    """Le style complet. attributions : {"fond": "...", "relief": "..."}."""
    return {
        "version": 8,
        "name": "tpc-sombre" if sombre else "tpc",
        "center": [round(centre[0], 5), round(centre[1], 5)],
        "zoom": zoom,
        "sources": {
            "fond": {"url": "pmtiles://./fond.pmtiles", "type": "vector", "attribution": attributions["fond"]},
            "relief": {"url": "pmtiles://./relief.pmtiles", "type": "raster", "tileSize": 512,
                       "attribution": attributions["relief"]},
        },
        "sprite": "./sprite/papier",
        "glyphs": "./glyphs/{fontstack}/{range}.pbf",
        "layers": couches(),
    }
