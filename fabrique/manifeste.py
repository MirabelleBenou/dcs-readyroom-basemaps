"""manifeste.json : les entrées, les outils, les réglages. `fabrique_le` est la seule donnée datée."""
import datetime
import hashlib
import importlib.metadata
import json
import os
import platform
import subprocess

from . import bandes, derive, osm, terrain, tpc
from .sources import sha256_fichier

DEPENDANCES = ("numpy", "scipy", "shapely", "pyproj", "rasterio", "osmium", "contourpy", "mapbox-vector-tile",
               "pmtiles", "Pillow", "fonttools", "brotli", "protobuf", "pyclipper")


def commit_fabrique(racine):
    """Le commit du code de la fabrique (et s'il y a des modifications non validées)."""
    try:
        h = subprocess.run(["git", "-C", racine, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
        sale = subprocess.run(["git", "-C", racine, "status", "--porcelain", "--untracked-files=no"],
                              capture_output=True, text=True, check=True).stdout.strip() != ""
        return {"commit": h, "modifie": sale}
    except (OSError, subprocess.CalledProcessError):
        return {"commit": "inconnu", "modifie": None}


def versions():
    out = {}
    for n in DEPENDANCES:
        try:
            out[n] = importlib.metadata.version(n)
        except importlib.metadata.PackageNotFoundError:
            out[n] = None
    return out


def bibliotheques():
    """Les versions des bibliothèques natives dont dépendent les octets produits : zlib (gzip des tuiles), libwebp (relief),
    FreeType (glyphes), GEOS (géométrie), GDAL (dalles), PROJ (grille), et le runtime SQLite du magasin."""
    import sqlite3
    import zlib

    import pyproj
    import rasterio
    import shapely
    from PIL import features
    return {"zlib": zlib.ZLIB_RUNTIME_VERSION, "libwebp": features.version("webp"),
            "freetype": features.version("freetype2"), "geos": shapely.geos_version_string,
            "gdal": rasterio.__gdal_version__, "proj": pyproj.proj_version_str, "sqlite": sqlite3.sqlite_version}


def entree_fichier(chemin, nom=None):
    return {"fichier": nom or os.path.basename(chemin), "taille": os.path.getsize(chemin), "sha256": sha256_fichier(chemin)}


def reglages():
    return {
        "bandes": [list(b) for b in bandes.BANDES],
        "zooms_fond": [bandes.ZOOM_MIN_FOND, bandes.ZOOM_MAX_FOND],
        "zooms_relief": [bandes.ZOOM_MIN_RELIEF, bandes.ZOOM_MAX_RELIEF],
        "tremblement": {"amplitude_px": bandes.AMPLITUDE_PX, "longueur_onde_px": bandes.ONDE_PX},
        "tolerance_px": bandes.TOLERANCE_PX,
        "arbres_espacement_px": bandes.ESPACE_ARBRES_PX,
        "seuils": {"localite_m2": osm.SEUIL_LOCALITE_M2, "ruisseau_m": osm.SEUIL_RUISSEAU_M,
                   "eau_px2": bandes.SEUIL_EAU_PX2, "ligne_px": bandes.SEUIL_LIGNE_PX},
        "mer": {"seuil_m": terrain.SEUIL_MER, "semence_m": terrain.SEMENCE_MER, "grille_globale_zoom": terrain.Z_MER},
        "courbes": {"sigma_px": terrain.SIGMA_COURBES},
        "cellules": {"%d-%d" % b: {"zoom_cellule": z, "niveau_relief": n} for b, (z, n) in derive.PARAMS.items()},
        "tolerance_apres_px": derive.TOLERANCE_APRES_PX,
        "estompage": dict(terrain.ESTOMPAGE),
        "tuile_relief_px": 512,
        "etendue_mvt": 4096,
    }


def reglages_tpc():
    """Les réglages de l'habit `tpc` : rien n'y tremble."""
    return {
        "bandes": [list(b) for b in bandes.BANDES],
        "zooms_fond": [bandes.ZOOM_MIN_FOND, bandes.ZOOM_MAX_FOND],
        "zooms_relief": [bandes.ZOOM_MIN_RELIEF, bandes.ZOOM_MAX_RELIEF],
        "tolerance_px": bandes.TOLERANCE_PX,
        "cellules": {"%d-%d" % b: {"zoom_cellule": z, "niveau_relief": n} for b, (z, n) in derive.PARAMS.items()},
        "courbes": {"lissage_m": tpc.LISSAGE_M, "boucle_min_m": tpc.BOUCLE_MIN_M,
                    "boucle_min_250_m": tpc.BOUCLE_MIN_250_M, "teintes_ft": list(tpc.NIVEAUX_TEINTES)},
        "villes": {"cellule_m": tpc.CELLULE_VILLE_M, "flou_m": tpc.FLOU_VILLE_M, "seuil": tpc.SEUIL_DENSITE,
                   "trou_km2": tpc.TROU_KM2, "min_km2": tpc.VILLE_MIN_KM2, "simplification_m": tpc.SIMPLIFICATION_VILLE_M},
        "bois": {"fermeture_m": tpc.BOIS_FERMETURE_M, "ouverture_m": tpc.BOIS_OUVERTURE_M,
                 "altitude_ft": tpc.BOIS_ALTITUDE_FT, "min_km2": tpc.BOIS_MIN_KM2},
        "cotes": {"rayon_m": tpc.COTE_RAYON_M, "denivele_m": tpc.COTE_DENIVELE_M},
        "securite": {"pas_degres": tpc.MEF_PAS, "marge_ft": tpc.MEF_MARGE_FT, "min_ft": tpc.MEF_MIN_FT},
        "ombrage": {"echelles": [list(e) for e in tpc.ECHELLES], "azimut": tpc.AZIMUT, "hauteur": tpc.HAUTEUR},
        "tuile_relief_px": 512,
        "etendue_mvt": 4096,
    }


def construire(racine, emprise, osm_entrees, relief, polices, nom_emprise, noms=None, execution=None, commit=None,
               theatre=None, dcs=None, habit=None):
    """Rend le manifeste (dict). `emprise` : {fichier, sha256, taille, geometrie}. `noms` : les noms écrits et tus par classe
    (le résultat de la lecture). `execution` : ce qui dépend de la machine ou du découpage (zoom pivot, durée, mémoire) :
    hors de la partie comparable. `commit` : le commit de la fabrique, donné (sinon Git le dit) ; `theatre` : le nom du
    théâtre (`entrees.theatre`) ; `dcs` : pour un théâtre dessiné depuis les données de DCS World, l'entrée `entrees.dcs`
    (l'édition, le relief du jeu, le seuil des forêts claires, les éléments coupés à l'emprise ; pas d'entrée Copernicus) ;
    `habit` : l'habit du théâtre (clé `habit` du manifeste, absente pour la carte « papier »)."""
    entrees = {
        "emprise": emprise,
        "osm": osm_entrees,
        "relief": [{k: v for k, v in e.items() if k != "fichier"} for e in relief],
        "polices": polices,
    }
    if theatre is not None:
        entrees["theatre"] = theatre
    if dcs is not None:
        entrees["dcs"] = dcs
    m = {
        "fabrique_le": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "fabrique": commit if commit is not None else commit_fabrique(racine),
        "python": platform.python_version(),
        "dependances": versions(),
        "bibliotheques": bibliotheques(),
        "reglages": reglages() if habit is None else reglages_tpc(),
        "entrees": entrees,
        "noms": noms if noms is not None else {},
        "execution": execution if execution is not None else {},
    }
    if habit is not None:
        m["habit"] = habit
    return m


def partie_comparable(m):
    """Tout, sauf la date de fabrication et ce qui tient à l'exécution (le zoom pivot des blocs, la durée, la mémoire)."""
    return {k: v for k, v in m.items() if k not in ("fabrique_le", "execution")}


def sha256_comparable(m):
    blob = json.dumps(partie_comparable(m), sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def ecrire(chemin, m):
    with open(chemin, "w", encoding="utf-8") as f:
        json.dump(m, f, indent=1, sort_keys=True, ensure_ascii=False)
        f.write("\n")
