"""Le relief du jeu : des tuiles Terrain-RGB (z11, PNG RGBA de 256 pixels en Web Mercator) lues dans un dossier local, et la
mer de l'édition rastérisée sur la grille. Rien ne vient de Copernicus.

La hauteur d'un pixel vaut `base + (R x 65536 + G x 256 + B) x pas` mètres (-10 000 m et 0,1 m). Un pixel d'alpha 0, une
tuile absente, ou un point dont un voisin est hors terrain : hors terrain, c'est-à-dire NaN. `terrain.construire` range ce
NaN dans la pyramide ; ni l'ombrage ni les courbes n'y dessinent rien (R1324).
"""
import hashlib
import json
import os

import numpy as np
import shapely
from PIL import Image
from rasterio.features import rasterize
from rasterio.transform import from_origin
from shapely.geometry import box

from . import merc

FORMAT = "dcs-relief-tiles-v1"
Z_NATIF = 11
TUILE = 256
BASE_M = -10000.0
PAS_M = 0.1
NOM_RELIEF = "relief.json"


class ReliefErreur(RuntimeError):
    pass


def sha256_relief(dossier):
    chemin = os.path.join(dossier, NOM_RELIEF)
    if not os.path.isfile(chemin):
        raise ReliefErreur("--relief-dcs : %s absent de %s" % (NOM_RELIEF, dossier))
    with open(chemin, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def lire_relief_json(dossier):
    """`relief.json` du dossier, contrôlé : le format, le zoom natif, la taille des tuiles, le codage Terrain-RGB."""
    chemin = os.path.join(dossier, NOM_RELIEF)
    try:
        with open(chemin, encoding="utf-8") as f:
            r = json.load(f)
    except (OSError, ValueError) as e:
        raise ReliefErreur("--relief-dcs : %s illisible (%s)" % (NOM_RELIEF, e))
    if not isinstance(r, dict) or r.get("format") != FORMAT:
        raise ReliefErreur("--relief-dcs : %s : `format` vaut %r, %r est attendu" % (
            NOM_RELIEF, r.get("format") if isinstance(r, dict) else None, FORMAT))
    if r.get("maxNativeZoom") != Z_NATIF or r.get("tileSize") != TUILE:
        raise ReliefErreur("--relief-dcs : %s : zoom natif %r et tuiles de %r pixels, %d et %d sont attendus" % (
            NOM_RELIEF, r.get("maxNativeZoom"), r.get("tileSize"), Z_NATIF, TUILE))
    el = (r.get("layers") or {}).get("elevation")
    if not isinstance(el, dict) or el.get("encoding") != "terrain-rgb" or el.get("base_m") != BASE_M \
            or el.get("step_m") != PAS_M or el.get("path") != "elevation/{z}/{x}/{y}.png":
        raise ReliefErreur("--relief-dcs : %s : la couche `elevation` n'est pas du Terrain-RGB à base %s m et pas %s m, "
                           "en elevation/{z}/{x}/{y}.png" % (NOM_RELIEF, BASE_M, PAS_M))
    return r


class SourceReliefDcs:
    """Les tuiles z11 du dossier, rééchantillonnées sur la grille du zoom 12 de `terrain.Grille` (bilinéaire). Même
    interface que `terrain.SourceDEM` : `lignes(grille, i0, i1)` (float32) et `fermer()`. Une tuile absente ou un pixel
    d'alpha 0 est hors terrain (NaN) ; un point dont l'un des quatre voisins est hors terrain l'est aussi."""

    hors_terrain = True          # cette source range des NaN : `terrain.construire` les traite

    def __init__(self, dossier):
        self.dossier = dossier
        lire_relief_json(dossier)
        self._tuiles = {}

    def fermer(self):
        self._tuiles = {}

    def _tuile(self, x, y):
        k = (x, y)
        if k not in self._tuiles:
            chemin = os.path.join(self.dossier, "elevation", str(Z_NATIF), str(x), "%d.png" % y)
            if not os.path.isfile(chemin):
                t = None
            else:
                try:
                    im = np.asarray(Image.open(chemin).convert("RGBA"))
                except (OSError, ValueError) as e:
                    raise ReliefErreur("--relief-dcs : tuile illisible %d/%d/%d (%s)" % (Z_NATIF, x, y, e))
                if im.shape != (TUILE, TUILE, 4):
                    raise ReliefErreur("--relief-dcs : la tuile %d/%d/%d n'a pas %d pixels de côté" % (Z_NATIF, x, y, TUILE))
                v = (im[..., 0].astype("int64") * 65536 + im[..., 1].astype("int64") * 256 + im[..., 2].astype("int64"))
                t = (BASE_M + v * PAS_M).astype("float32")
                t[im[..., 3] == 0] = np.nan
            self._tuiles[k] = t
        return self._tuiles[k]

    def _oublier(self, lignes_utiles):
        """Ne garde que les tuiles des rangées `lignes_utiles` (le balayage va du haut vers le bas)."""
        for k in [k for k in self._tuiles if k[1] not in lignes_utiles]:
            del self._tuiles[k]

    def _bande(self, v0, v1, c0, c1):
        """Les pixels z11 [v0, v1] x [c0, c1] (indices du monde), NaN hors des tuiles : (hauteur, largeur) float32."""
        out = np.full((v1 - v0 + 1, c1 - c0 + 1), np.nan, dtype="float32")
        ty0, ty1 = v0 // TUILE, v1 // TUILE
        tx0, tx1 = c0 // TUILE, c1 // TUILE
        n = 1 << Z_NATIF
        self._oublier(set(range(ty0, ty1 + 1)))
        for ty in range(ty0, ty1 + 1):
            for tx in range(tx0, tx1 + 1):
                if not (0 <= tx < n and 0 <= ty < n):
                    continue
                t = self._tuile(tx, ty)
                if t is None:
                    continue
                a0, a1 = max(v0, ty * TUILE), min(v1, ty * TUILE + TUILE - 1)
                b0, b1 = max(c0, tx * TUILE), min(c1, tx * TUILE + TUILE - 1)
                out[a0 - v0:a1 - v0 + 1, b0 - c0:b1 - c0 + 1] = t[a0 - ty * TUILE:a1 - ty * TUILE + 1,
                                                                   b0 - tx * TUILE:b1 - tx * TUILE + 1]
        return out

    def lignes(self, grille, i0, i1):
        """Les lignes [i0, i1) de la grille (altitudes en float32, NaN hors terrain)."""
        # un pixel de la grille (zoom 12, tuiles de 512) tombe à (indice + 0,5) / f - 0,5 en pixels natifs
        f = (merc.TAILLE_TUILE * 2.0 ** 12) / (TUILE * 2.0 ** Z_NATIF)
        u = (grille.ix0 + np.arange(grille.larg) + 0.5) / f - 0.5
        v = (grille.iy0 + np.arange(i0, i1) + 0.5) / f - 0.5
        c0, r0 = int(np.floor(u.min())), int(np.floor(v.min()))
        c1, r1 = int(np.floor(u.max())) + 1, int(np.floor(v.max())) + 1
        b = self._bande(r0, r1, c0, c1)
        ci = np.floor(u).astype(np.int64) - c0
        ri = np.floor(v).astype(np.int64) - r0
        tc = (u - np.floor(u)).astype("float64")
        tr = (v - np.floor(v)).astype("float64")
        # séparable : verticalement, puis horizontalement. Un NaN se propage même à poids nul (NaN x 0 = NaN) : un point dont
        # l'un des quatre voisins est hors terrain l'est aussi.
        tmp = b[ri] * (1 - tr).astype("float32")[:, None] + b[ri + 1] * tr.astype("float32")[:, None]
        h = tmp[:, ci] * (1 - tc).astype("float32")[None, :] + tmp[:, ci + 1] * tc.astype("float32")[None, :]
        return h.astype("float32", copy=False)


def mer_par_bandes(polygones, grille):
    """Une fonction `(i0, i1) -> float32 (0 ou 1)` : les lignes [i0, i1) de la grille du zoom 12 où la mer de l'édition
    (polygones en Mercator) couvre le centre du pixel. Les polygones se coupent une fois à la boîte de la grille."""
    px = grille.px
    boite = box(grille.x0, grille.y1 - grille.haut * px, grille.x0 + grille.larg * px, grille.y1)
    coupes = []
    for g in polygones:
        c = shapely.clip_by_rect(g, *boite.bounds)
        if c is None or c.is_empty:
            continue
        coupes.extend(p for p in (c.geoms if hasattr(c, "geoms") else [c]) if p.geom_type == "Polygon" and not p.is_empty)

    def lignes(i0, i1):
        if not coupes:
            return np.zeros((i1 - i0, grille.larg), dtype="float32")
        tr = from_origin(grille.x0, grille.y1 - i0 * px, px, px)
        r = rasterize([(g, 1) for g in coupes], out_shape=(i1 - i0, grille.larg), transform=tr, fill=0,
                      all_touched=False, dtype="uint8")
        return r.astype("float32")
    return lignes
