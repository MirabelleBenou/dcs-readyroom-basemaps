"""L'habit `tpc` : une carte de pilotage à basse altitude, dessinée depuis les données de DCS World. Les données.

Rien ne tremble ici : les traits sont ceux de l'édition et du relief, simplifiés au demi-pixel de la bande.

Deux sortes de couches :
* celles qui se calculent UNE fois pour toute l'emprise et se rangent au magasin (`preparer`) : les villes (des bâtiments),
  les bois, les points cotés, les altitudes de sécurité, les aérodromes et leurs disques, le graticule, la grille UTM ;
* celles du relief (`teintes`, `courbes`), par cellule, comme les courbes de la carte « papier » (`derive`).

Les calculs sur une grille (villes, bois, points cotés) se font par morceaux alignés sur des multiples de leur pas, avec
une marge : le résultat ne dépend ni de l'emprise des morceaux ni du découpage en blocs.
"""
import math
import os

import contourpy
import numpy as np
import shapely
from PIL import Image
from pyproj import Transformer
from rasterio.features import rasterize
from rasterio.transform import from_origin
from scipy import ndimage
from shapely.geometry import LineString, Point, Polygon, box

from . import bandes, derive, grille as mgrs, merc, mvt, reliefdcs, terrain
from .dcs import surface_sol_km2

PIED = 1.0 / 0.3048                      # pieds par mètre

# les couches de fond.pmtiles de cet habit, dans l'ordre des tuiles
COUCHES = ("teintes", "courbes", "bois", "eau", "cours_eau", "routes", "rail", "elec", "villes", "batiments", "pistes",
           "disques", "ad", "lieux", "cotes", "mef", "grat", "ticks", "gratl", "utm", "utml", "frontieres")
# les couches d'entités du magasin (toutes sauf les deux du relief)
ENTITES = COUCHES[2:]
POINTS = ("ad", "lieux", "cotes", "mef", "gratl", "utml")
LIGNES = ("cours_eau", "routes", "rail", "elec", "grat", "ticks", "utm", "frontieres")
POLYGONES = ("bois", "eau", "villes", "disques")         # simplifiés ; `batiments` et `pistes` gardent leurs sommets

# ---------------------------------------------------------------------- les villes
CELLULE_VILLE_M = 50.0                   # le pas de la grille de densité, au sol, au milieu de l'emprise
FLOU_VILLE_M = 130.0
COUPE_FLOU = 4.0                         # en sigmas
SEUIL_DENSITE = 0.05
TROU_KM2 = 0.1                           # un trou de cette surface ou moins se bouche
VILLE_MIN_KM2 = 0.12
SIMPLIFICATION_VILLE_M = 70.0
MORCEAU = 1024                           # cellules de côté d'un morceau de grille
# ---------------------------------------------------------------------- les bois
BOIS_FERMETURE_M = 113.0
BOIS_OUVERTURE_M = 227.0
BOIS_CELLULE_M = BOIS_FERMETURE_M / 2    # la fermeture fait 2 cellules de rayon, l'ouverture 4
BOIS_ALTITUDE_FT = 1000.0
BOIS_MIN_KM2 = 1.2
MARGE_BOIS = 24
Z_RELIEF_BOIS = 11
# ---------------------------------------------------------------------- le relief
LISSAGE_M = 55.0
NIVEAUX_TEINTES = (500, 1000, 2000, 5000, 9000)
BOUCLE_MIN_M = 800.0                     # une courbe fermée plus courte que ça (au sol) ne se dessine pas
BOUCLE_MIN_250_M = 1800.0                # idem, pour la courbe de 250 ft
PRECISION_TEINTES = 0.01                 # m : la grille de l'assemblage des faces de teinte
MARGE_EXTRA = 8
# ---------------------------------------------------------------------- les points cotés, les altitudes de sécurité
Z_COTES = 11
Z_CELLULE_COTES = 10
COTE_RAYON_M = 1600.0
COTE_DENIVELE_M = 90.0
MEF_PAS = 0.5                            # degrés : 30'
MEF_MARGE_FT = 200.0
MEF_MIN_FT = 30.0
# ---------------------------------------------------------------------- les aérodromes, le graticule, l'UTM
DISQUE_DIAMETRE_FT = 8000.0
TICK_M = {10: 540.0, 5: 360.0, 1: 180.0}     # demi-longueur d'une graduation, au sol
PAS_UTM = 10000
COIN_UTM = 7000


def latitude_milieu(em):
    """La latitude (degrés) du milieu de la boîte de l'emprise (en Mercator)."""
    lat0 = float(merc.merc_vers_lonlat(0.0, em.bounds[1])[1])
    lat1 = float(merc.merc_vers_lonlat(0.0, em.bounds[3])[1])
    return (lat0 + lat1) / 2


def _lat(y):
    return float(merc.merc_vers_lonlat(0.0, y)[1])


def _echelle(y):
    return merc.echelle_sol(_lat(y))


def _polygones(g):
    if g is None or g.is_empty:
        return []
    if g.geom_type == "Polygon":
        return [g]
    if hasattr(g, "geoms"):
        return [p for h in g.geoms for p in _polygones(h)]
    return []


def _lignes(g):
    if g is None or g.is_empty:
        return []
    if g.geom_type in ("LineString", "LinearRing"):
        return [g]
    if hasattr(g, "geoms"):
        return [p for h in g.geoms for p in _lignes(h)]
    return []


# ---------------------------------------------------------------------- une grille en morceaux -> des polygones
def polygones_par_morceaux(champ, morceaux, pas, seuil, taille=MORCEAU):
    """Les polygones où le champ vaut `seuil` ou plus. La grille est faite de cellules de `pas` mètres Mercator, alignées sur
    des multiples de `pas` ; les valeurs sont au centre des cellules. `champ(i0, j0, n)` rend le tableau n x n (lignes vers
    le nord) des cellules [i0, i0 + n) x [j0, j0 + n). Un morceau de `taille` cellules se contourne avec la rangée et la
    colonne de points qu'il partage avec ses voisins : les contours se recollent exactement, et les polygones qui touchent
    un bord de morceau s'unissent. Rend la liste des polygones, dans un ordre fixe."""
    libres, au_bord = [], []
    n = taille + 1
    for ci, cj in sorted(morceaux):
        a = champ(ci * taille, cj * taille, n)
        if not (a >= seuil).any():
            continue
        xs = (ci * taille + np.arange(n) + 0.5) * pas
        ys = (cj * taille + np.arange(n) + 0.5) * pas
        gen = contourpy.contour_generator(xs, ys, a, fill_type=contourpy.FillType.OuterOffset)
        x0, x1, y0, y1 = xs[0] + pas * 0.01, xs[-1] - pas * 0.01, ys[0] + pas * 0.01, ys[-1] - pas * 0.01
        for points, decalages in zip(*gen.filled(seuil, np.inf)):
            anneaux = [points[a_:b_] for a_, b_ in zip(decalages[:-1], decalages[1:])]
            if len(anneaux[0]) < 4:
                continue
            p = Polygon(anneaux[0], [r for r in anneaux[1:] if len(r) >= 4])
            bx0, by0, bx1, by1 = p.bounds
            bord = bx0 < x0 or bx1 > x1 or by0 < y0 or by1 > y1
            for q in _polygones(p if p.is_valid else shapely.make_valid(p)):
                (au_bord if bord else libres).append(q)
    if au_bord:
        libres.extend(_polygones(shapely.union_all(au_bord)))
    # la forme normale (le point de départ et le sens des anneaux) : la simplification qui suit ne dépend pas de l'union
    libres = [shapely.normalize(p) for p in libres]
    libres.sort(key=lambda p: (p.bounds, p.area))
    return libres


def morceaux_couvrant(boites_cellules, marge, taille=MORCEAU):
    """Les morceaux (ci, cj) dont la fenêtre élargie de `marge` cellules touche l'une des boîtes (i0, j0, i1, j1)."""
    out = set()
    for i0, j0, i1, j1 in boites_cellules:
        for ci in range((i0 - marge) // taille - 1, (i1 + marge) // taille + 1):
            if i1 + marge < ci * taille or i0 - marge > ci * taille + taille:
                continue
            for cj in range((j0 - marge) // taille - 1, (j1 + marge) // taille + 1):
                if j1 + marge < cj * taille or j0 - marge > cj * taille + taille:
                    continue
                out.add((ci, cj))
    return out


# ---------------------------------------------------------------------- les villes
def densite_baties(bx, by, aire, pas, taille=MORCEAU):
    """Les morceaux et le champ de la densité bâtie. `bx`, `by` : le centre de chaque bâtiment (Mercator) ; `aire` : sa
    surface au sol (m2). La densité : la surface versée dans la cellule du centre, un flou gaussien de `FLOU_VILLE_M` coupé
    à `COUPE_FLOU` sigmas, divisée par la surface d'une cellule au sol."""
    i = np.floor(bx / pas).astype(np.int64)
    j = np.floor(by / pas).astype(np.int64)
    sigma = FLOU_VILLE_M / CELLULE_VILLE_M
    rayon = int(COUPE_FLOU * sigma + 0.5)
    marge = rayon + 2
    # les bâtiments rangés par morceau de leur cellule : un morceau ne regarde que ses neuf voisins
    seaux = {}
    for k, cle in enumerate(zip((i // taille).tolist(), (j // taille).tolist())):
        seaux.setdefault(cle, []).append(k)
    morceaux = morceaux_couvrant({(a * taille, b * taille, a * taille + taille - 1, b * taille + taille - 1)
                                  for a, b in seaux}, marge, taille)

    def champ(i0, j0, n):
        ci, cj = i0 // taille, j0 // taille
        ks = [k for a in (ci - 1, ci, ci + 1) for b in (cj - 1, cj, cj + 1) for k in seaux.get((a, b), ())]
        cote = n + 2 * marge
        g = np.zeros((cote, cote), dtype="float64")
        if ks:
            ks = np.sort(np.asarray(ks))                      # l'ordre de lecture : les sommes ne dépendent pas du morceau
            u, v = i[ks] - (i0 - marge), j[ks] - (j0 - marge)
            ok = (u >= 0) & (u < cote) & (v >= 0) & (v < cote)
            np.add.at(g, (v[ok], u[ok]), aire[ks][ok])
        if not g.any():
            return g[marge:marge + n, marge:marge + n]
        g = ndimage.gaussian_filter(g, sigma, mode="constant", truncate=COUPE_FLOU) / CELLULE_VILLE_M ** 2
        return g[marge:marge + n, marge:marge + n]

    return morceaux, champ


PAQUET_BATIMENTS = 50000                 # une ligne de progression à chaque paquet de bâtiments lus
PAQUET_CONTOURS = 200                    # idem, de contours de villes finis


def finir_ville(p, pas_sol):
    """Un contour de ville : les petits trous bouchés, la ville trop petite écartée, le trait simplifié. Rend
    [(polygone, km2)] ; `pas_sol` : mètres Mercator pour un mètre au sol (au milieu de l'emprise)."""
    k = _echelle(p.centroid.y) ** 2 / 1e6
    p = Polygon(p.exterior, [r for r in p.interiors if Polygon(r).area * k > TROU_KM2])
    if p.area * k < VILLE_MIN_KM2:
        return []
    q = p.simplify(SIMPLIFICATION_VILLE_M * pas_sol, preserve_topology=True)
    if not q.is_valid:
        q = shapely.make_valid(q)
    return [(r, round(surface_sol_km2(r), 2)) for r in _polygones(q)]


def batiments_du_magasin(magasin, progres=None):
    """(bx, by, aire au sol en m2) de chaque bâtiment du magasin : le centre est la moyenne de ses sommets."""
    xs, ys, aires = [], [], []
    total = magasin.compte("batiments") if progres is not None else 0
    for k, (_, _, g) in enumerate(magasin.entites("batiments"), 1):
        if progres is not None and (k % PAQUET_BATIMENTS == 0 or k == total):
            progres("villes : bâtiments", k, total)
        for p in _polygones(g):
            c = shapely.get_coordinates(p.exterior)[:-1]
            x, y = float(c[:, 0].mean()), float(c[:, 1].mean())
            xs.append(x)
            ys.append(y)
            aires.append(p.area * _echelle(y) ** 2)
    return np.asarray(xs), np.asarray(ys), np.asarray(aires)


def villes(magasin, em, avec_batiments, progres=None):
    """Les villes : [(polygone, km2)]. Des bâtiments ; sans eux, des agglomérations de l'édition, aux mêmes seuils."""
    coslat = math.cos(math.radians(latitude_milieu(em)))
    pas_sol = 1.0 / coslat
    out = []
    if avec_batiments:
        pas = CELLULE_VILLE_M * pas_sol
        bx, by, aire = batiments_du_magasin(magasin, progres)
        if len(bx):
            morceaux, champ = densite_baties(bx, by, aire, pas)
            del bx, by, aire
            fait = [0]

            def champ_suivi(i0, j0, n):
                fait[0] += 1
                if progres is not None:
                    progres("villes : densité", fait[0], len(morceaux))
                return champ(i0, j0, n)

            contours = polygones_par_morceaux(champ_suivi, morceaux, pas, SEUIL_DENSITE)
        else:
            contours = []
    else:
        contours = [p for _, _, g in magasin.entites("localites") for p in _polygones(g)]
    for k, p in enumerate(contours, 1):
        if progres is not None and (k % PAQUET_CONTOURS == 0 or k == len(contours)):
            progres("villes : contours", k, len(contours))
        out.extend(finir_ville(p, pas_sol))
    return out


def liste_villes(vs, em):
    """[[lon, lat, km2], …] des villes qui touchent l'emprise, `lon, lat` un point intérieur, trié."""
    out = []
    for p, km2 in vs:
        if not shapely.intersects(em, p):
            continue
        dedans = shapely.intersection(p, em) if not shapely.contains(em, p) else p
        parties = _polygones(dedans)
        if not parties:
            continue
        pt = max(parties, key=lambda q: q.area).representative_point()
        lon, lat = merc.merc_vers_lonlat(pt.x, pt.y)
        out.append([round(float(lon), 5), round(float(lat), 5), km2])
    return sorted(out)


# ---------------------------------------------------------------------- les bois
def _disque(r):
    y, x = np.mgrid[-r:r + 1, -r:r + 1]
    return np.hypot(x, y) <= r


def _fenetre(pyr, genre, z, xmin, ymin, xmax, ymax, marge):
    """La fenêtre du niveau z de la pyramide qui couvre la boîte Mercator, élargie de `marge` pixels : (tableau, gy0, gx0)."""
    px = merc.pixel(z)
    gx0 = int(math.floor((xmin + merc.DEMI_MONDE) / px)) - marge
    gx1 = int(math.ceil((xmax + merc.DEMI_MONDE) / px)) + marge
    gy0 = int(math.floor((merc.DEMI_MONDE - ymax) / px)) - marge
    gy1 = int(math.ceil((merc.DEMI_MONDE - ymin) / px)) + marge
    ox, oy, w, h = pyr.g.niveau(z)
    gx0, gx1 = max(gx0, ox), min(gx1, ox + w)
    gy0, gy1 = max(gy0, oy), min(gy1, oy + h)
    if gx0 >= gx1 or gy0 >= gy1:
        return None, 0, 0
    return pyr.lire(genre, z, gy0, gx0, gy1 - gy0, gx1 - gx0), gy0, gx0


def _altitude_lissee_aux(pyr, xs, ys, coslat):
    """L'altitude du relief lissé (ft) aux centres des cellules (xs croissants, ys croissants) ; NaN là où le relief est
    inconnu ou hors de la pyramide."""
    z = Z_RELIEF_BOIS
    px = merc.pixel(z)
    sigma = LISSAGE_M / (px * coslat)
    dem, gy0, gx0 = _fenetre(pyr, "dem", z, xs[0], ys[0], xs[-1], ys[-1], int(4 * sigma + 0.5) + 2)
    if dem is None:
        return np.full((len(ys), len(xs)), np.nan, dtype="float32")
    hors = np.isnan(dem)
    if hors.any():
        dem = terrain.remplir_hors_terrain(dem, hors) if not hors.all() else np.zeros_like(dem)
    lisse = ndimage.gaussian_filter(dem, sigma, mode="nearest")
    u = (xs + merc.DEMI_MONDE) / px - 0.5 - gx0
    v = (merc.DEMI_MONDE - ys) / px - 0.5 - gy0
    grille_v, grille_u = np.meshgrid(v, u, indexing="ij")
    h = ndimage.map_coordinates(lisse, [grille_v, grille_u], order=1, mode="nearest")
    inconnu = ndimage.map_coordinates(hors.astype("float32"), [grille_v, grille_u], order=0, mode="constant", cval=1.0) > 0.5
    return np.where(inconnu, np.nan, h * PIED)


def bois(magasin, em, pyr, progres=None):
    """Les bois : les forêts de l'édition (les claires écartées à la lecture), sous 1000 ft, après une fermeture de 113 m de
    rayon puis une ouverture de 227 m de rayon, de 1,2 km2 au moins. [polygone Mercator]."""
    coslat = math.cos(math.radians(latitude_milieu(em)))
    pas = BOIS_CELLULE_M / coslat
    boites = set()
    for _, _, g in magasin.entites("forets"):
        x0, y0, x1, y1 = g.bounds
        boites.add((int(x0 // pas), int(y0 // pas), int(x1 // pas), int(y1 // pas)))
    morceaux = morceaux_couvrant(boites, MARGE_BOIS)
    del boites
    fermeture, ouverture = _disque(2), _disque(4)
    fait = [0]

    def champ(i0, j0, n):
        fait[0] += 1
        if progres is not None:
            progres("bois", fait[0], len(morceaux))
        cote = n + 2 * MARGE_BOIS
        x0, y0 = (i0 - MARGE_BOIS) * pas, (j0 - MARGE_BOIS) * pas
        xmax, ymax = x0 + cote * pas, y0 + cote * pas
        tr = from_origin(x0, ymax, pas, pas)
        formes = [(p, 1) for _, _, g in magasin.entites("forets", (x0, y0, xmax, ymax))
                  for p in _polygones(shapely.clip_by_rect(g, x0, y0, xmax, ymax))]
        vide = np.zeros((n, n), dtype="float32")
        if not formes:
            return vide
        m = rasterize(formes, out_shape=(cote, cote), transform=tr, fill=0, dtype="uint8")[::-1].astype(bool)
        m = ndimage.binary_closing(m, fermeture)
        m = ndimage.binary_opening(m, ouverture)
        if not m.any():
            return vide
        # l'altitude : seulement autour de ce qui reste de forêt
        lignes, colonnes = np.flatnonzero(m.any(axis=1)), np.flatnonzero(m.any(axis=0))
        a0, a1, b0, b1 = lignes[0], lignes[-1] + 1, colonnes[0], colonnes[-1] + 1
        xs = x0 + (np.arange(b0, b1) + 0.5) * pas
        ys = y0 + (np.arange(a0, a1) + 0.5) * pas
        with np.errstate(invalid="ignore"):
            m[a0:a1, b0:b1] &= _altitude_lissee_aux(pyr, xs, ys, coslat) < BOIS_ALTITUDE_FT
        f = ndimage.gaussian_filter(m.astype("float32"), 1.0, mode="constant")
        return f[MARGE_BOIS:MARGE_BOIS + n, MARGE_BOIS:MARGE_BOIS + n]

    out = []
    for p in polygones_par_morceaux(champ, morceaux, pas, 0.5):
        if surface_sol_km2(p) >= BOIS_MIN_KM2:
            out.append(p)
    return out


# ---------------------------------------------------------------------- les points cotés
def cotes_de_la_cellule(h, coslat, pas, mer=None):
    """Les sommets d'un tableau d'altitudes (m, NaN inconnu) : [(ligne, colonne)] des pixels les plus hauts à
    `COTE_RAYON_M` à la ronde (à égalité, le premier en ligne puis colonne), `COTE_DENIVELE_M` au moins au-dessus du plus bas
    de ce voisinage. `pas` : le pixel en mètres Mercator. Les pixels en mer ne comptent pas."""
    r = COTE_RAYON_M / (pas * coslat)
    ri = int(r)
    yy, xx = np.mgrid[-ri:ri + 1, -ri:ri + 1]
    disque = np.hypot(yy, xx) <= r
    avant = (yy < 0) | ((yy == 0) & (xx < 0))
    connu = ~np.isnan(h)
    haut = np.where(connu, h, -np.inf)
    bas = np.where(connu, h, np.inf)
    interieur = int(r / math.sqrt(2))
    # deux filtres carrés écartent presque tout : le carré inscrit pour le maximum, le carré circonscrit pour le minimum
    cand = connu & (haut == ndimage.maximum_filter(haut, size=2 * interieur + 1, mode="constant", cval=-np.inf))
    with np.errstate(invalid="ignore"):
        cand &= haut - ndimage.minimum_filter(bas, size=2 * ri + 1, mode="constant", cval=np.inf) >= COTE_DENIVELE_M
    if mer is not None:
        cand &= ~mer
    bh = np.pad(haut, ri, constant_values=-np.inf)
    bb = np.pad(bas, ri, constant_values=np.inf)
    out = []
    for a, b in zip(*(v.tolist() for v in np.nonzero(cand))):
        v = h[a, b]
        fh = bh[a:a + 2 * ri + 1, b:b + 2 * ri + 1]
        if (fh[disque] > v).any() or (fh[disque & avant] == v).any():
            continue
        if v - bb[a:a + 2 * ri + 1, b:b + 2 * ri + 1][disque].min() >= COTE_DENIVELE_M:
            out.append((a, b))
    return out


def cotes(em, pyr, progres=None):
    """Les points cotés : [(Point, ft)], cellule par cellule (tuiles du zoom 10, au niveau 11 de la pyramide)."""
    z = Z_COTES
    pas = merc.pixel(z)
    n = 512 << (z - Z_CELLULE_COTES)
    x0, x1, y0, y1 = merc.tuiles_touchant(Z_CELLULE_COTES, em.bounds)
    cellules = [(x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)
                if shapely.intersects(em, box(*merc.bornes_tuile(Z_CELLULE_COTES, x, y)))]
    out = []
    for k, (x, y) in enumerate(cellules, 1):
        if progres is not None:
            progres("points cotés", k, len(cellules))
        _, ymin, _, ymax = merc.bornes_tuile(Z_CELLULE_COTES, x, y)
        coslat = _echelle((ymin + ymax) / 2)
        m = int(COTE_RAYON_M / (pas * coslat)) + 2
        gx0, gy0 = x * n - m, y * n - m
        h = pyr.lire("dem", z, gy0, gx0, n + 2 * m, n + 2 * m)
        if np.isnan(h).all():
            continue
        mer = pyr.lire("mer", z, gy0, gx0, n + 2 * m, n + 2 * m) >= 128
        for a, b in cotes_de_la_cellule(h, coslat, pas, mer):
            if not (m <= a < m + n and m <= b < m + n):
                continue
            p = Point(-merc.DEMI_MONDE + (gx0 + b + 0.5) * pas, merc.DEMI_MONDE - (gy0 + a + 0.5) * pas)
            if not shapely.contains(em, p):
                continue
            # l'altitude : le plus haut des quatre pixels du zoom 12 sous ce pixel
            fin = pyr.lire("dem", terrain.Z_GRILLE, 2 * (gy0 + a), 2 * (gx0 + b), 2, 2)
            out.append((p, int(round(float(np.nanmax(fin)) * PIED))))
    return out


# ---------------------------------------------------------------------- les altitudes de sécurité
def chiffre_securite(maximum_m, complet, tout_en_mer):
    """(milliers, centaines) d'un carreau, ou None. `maximum_m` : le plus haut point du relief brut du carreau (m) ; `complet` :
    chaque pixel est du relief connu ou de la mer de l'édition ; un carreau incomplet, tout en mer, ou sous 30 ft n'a pas de
    chiffre. Le chiffre : le maximum plus 200 ft, arrondi à la centaine de pieds au-dessus."""
    if not complet or tout_en_mer or maximum_m is None:
        return None
    ft = maximum_m * PIED
    if ft < MEF_MIN_FT:
        return None
    v = int(math.ceil((ft + MEF_MARGE_FT) / 100.0 - 1e-9))
    return v // 10, v % 10


def _tuile_native(dossier, x, y):
    """Les altitudes (m) d'une tuile native du relief du jeu, NaN hors terrain ; None si la tuile manque."""
    chemin = os.path.join(dossier, "elevation", str(reliefdcs.Z_NATIF), str(x), "%d.png" % y)
    if not os.path.isfile(chemin):
        return None
    try:
        im = np.asarray(Image.open(chemin).convert("RGBA"))
    except (OSError, ValueError) as e:
        raise reliefdcs.ReliefErreur("--relief-dcs : tuile illisible %d/%d/%d (%s)" % (reliefdcs.Z_NATIF, x, y, e))
    v = im[..., 0].astype("int64") * 65536 + im[..., 1].astype("int64") * 256 + im[..., 2].astype("int64")
    h = (v + int(round(reliefdcs.BASE_M / reliefdcs.PAS_M))) * reliefdcs.PAS_M
    h[im[..., 3] == 0] = np.nan
    return h


def examiner_carreau(dossier_relief, mer, boite):
    """Les pixels natifs du relief qui touchent la boîte Mercator : (maximum connu en m ou None, complet, tout en mer).
    `mer` : les polygones de la mer de l'édition (Mercator)."""
    z, cote = reliefdcs.Z_NATIF, reliefdcs.TUILE
    px = merc.pixel(z, cote)
    c0 = int(math.floor((boite[0] + merc.DEMI_MONDE) / px))
    c1 = int(math.ceil((boite[2] + merc.DEMI_MONDE) / px)) - 1
    r0 = int(math.floor((merc.DEMI_MONDE - boite[3]) / px))
    r1 = int(math.ceil((merc.DEMI_MONDE - boite[1]) / px)) - 1
    mers = []
    large = (boite[0] - px, boite[1] - px, boite[2] + px, boite[3] + px)
    for g in mer:
        bx0, by0, bx1, by1 = g.bounds
        if bx1 < large[0] or bx0 > large[2] or by1 < large[1] or by0 > large[3]:
            continue
        mers.extend(_polygones(shapely.clip_by_rect(g, *large)))
    maximum, complet, tout_en_mer = None, True, True
    for tx in range(c0 // cote, c1 // cote + 1):
        for ty in range(r0 // cote, r1 // cote + 1):
            a0, a1 = max(r0, ty * cote) - ty * cote, min(r1, ty * cote + cote - 1) - ty * cote + 1
            b0, b1 = max(c0, tx * cote) - tx * cote, min(c1, tx * cote + cote - 1) - tx * cote + 1
            h = _tuile_native(dossier_relief, tx, ty)
            h = np.full((a1 - a0, b1 - b0), np.nan) if h is None else h[a0:a1, b0:b1]
            if mers:
                tr = from_origin(-merc.DEMI_MONDE + (tx * cote + b0) * px, merc.DEMI_MONDE - (ty * cote + a0) * px, px, px)
                en_mer = rasterize([(g, 1) for g in mers], out_shape=h.shape, transform=tr, fill=0, dtype="uint8").astype(bool)
            else:
                en_mer = np.zeros(h.shape, dtype=bool)
            connu = ~np.isnan(h)
            complet &= bool((connu | en_mer).all())
            tout_en_mer &= bool(en_mer.all())
            if connu.any():
                m = float(h[connu].max())
                maximum = m if maximum is None else max(maximum, m)
    return maximum, complet, tout_en_mer


def altitudes_de_securite(em, dossier_relief, mer, progres=None):
    """[(Point, g, p)] : un chiffre au centre de chaque carreau de 30' qui en a un et dont le centre est dans l'emprise."""
    lon0, lat0 = (float(v) for v in merc.merc_vers_lonlat(em.bounds[0], em.bounds[1]))
    lon1, lat1 = (float(v) for v in merc.merc_vers_lonlat(em.bounds[2], em.bounds[3]))
    carreaux = [(i, j) for i in range(int(math.floor(lon0 / MEF_PAS)), int(math.floor(lon1 / MEF_PAS)) + 1)
                for j in range(int(math.floor(lat0 / MEF_PAS)), int(math.floor(lat1 / MEF_PAS)) + 1)]
    out = []
    for k, (i, j) in enumerate(carreaux, 1):
        if progres is not None:
            progres("altitudes de sécurité", k, len(carreaux))
        cx, cy = merc.lonlat_vers_merc((i + 0.5) * MEF_PAS, (j + 0.5) * MEF_PAS)
        p = Point(float(cx), float(cy))
        if not shapely.contains(em, p):
            continue
        xa, ya = merc.lonlat_vers_merc(i * MEF_PAS, j * MEF_PAS)
        xb, yb = merc.lonlat_vers_merc((i + 1) * MEF_PAS, (j + 1) * MEF_PAS)
        c = chiffre_securite(*examiner_carreau(dossier_relief, mer, (float(xa), float(ya), float(xb), float(yb))))
        if c is not None:
            out.append((p, c[0], c[1]))
    return out


# ---------------------------------------------------------------------- les aérodromes
def _grand_cote(p):
    """(longueur en Mercator, cap de 0 à 180) du grand côté du rectangle d'une piste."""
    c = shapely.get_coordinates(p.minimum_rotated_rectangle.exterior)
    v = max((c[i + 1] - c[i] for i in range(len(c) - 1)), key=lambda d: (round(float(np.hypot(*d)), 3), abs(float(d[1]))))
    return float(np.hypot(*v)), math.degrees(math.atan2(v[0], v[1])) % 180.0


def aerodromes(magasin, em, pyr, progres=None):
    """Un disque et un point par aérodrome, sur sa plus longue piste : [(disque, point, propriétés)]."""
    pistes = {}
    for ident, props, g in magasin.entites("pistes"):
        for p in _polygones(g):
            cote, cap = _grand_cote(p)
            longueur = props.get("longueur_m", cote * _echelle(p.centroid.y))
            pistes.setdefault(props["aerodrome"], []).append((-longueur, ident, p, cap, props.get("nom")))
    out = []
    for k, nom in enumerate(sorted(pistes), 1):
        if progres is not None:
            progres("aérodromes", k, len(pistes))
        longueur, _, p, cap, ecrit = min(pistes[nom], key=lambda t: (t[0], t[1]))
        c = p.centroid
        rayon = DISQUE_DIAMETRE_FT / 2 / PIED / _echelle(c.y)
        a = np.linspace(0.0, 2 * math.pi, 72, endpoint=False)
        disque = Polygon(np.column_stack([c.x + rayon * np.sin(a), c.y + rayon * np.cos(a)]))
        props = {"n": ecrit or nom.upper(), "l": int(round(-longueur * PIED / 100.0)), "cap": round(cap, 1)}
        niveau = terrain.Z_GRILLE
        px = merc.pixel(niveau)
        gx = int((c.x + merc.DEMI_MONDE) // px)
        gy = int((merc.DEMI_MONDE - c.y) // px)
        ox, oy, w, h = pyr.g.niveau(niveau)
        if ox <= gx < ox + w and oy <= gy < oy + h:
            alt = float(pyr.lire("dem", niveau, gy, gx, 1, 1)[0, 0])
            if not math.isnan(alt):
                props["e"] = int(round(alt * PIED))
        out.append((disque, c, props))
    return out


# ---------------------------------------------------------------------- le graticule et la grille UTM
def _demi_degres(v):
    return "%d°%s" % (int(abs(v)), "30′" if abs(v) % 1 else "")


def etiquette_latitude(lat):
    return _demi_degres(lat) + ("N" if lat >= 0 else "S")


def etiquette_longitude(lon):
    return _demi_degres(lon) + ("E" if lon >= 0 else "W")


def graticule(em, progres=None):
    """(lignes, graduations, étiquettes) : les parallèles et les méridiens tous les 30', une graduation à chaque minute (plus
    longue à 5 et à 10), une étiquette de latitude et une de longitude à chaque croisement."""
    lon0, lat0 = (float(v) for v in merc.merc_vers_lonlat(em.bounds[0], em.bounds[1]))
    lon1, lat1 = (float(v) for v in merc.merc_vers_lonlat(em.bounds[2], em.bounds[3]))

    def xy(lon, lat):
        x, y = merc.lonlat_vers_merc(lon, lat)
        return float(x), float(y)

    def demi(m):
        return TICK_M[10] if m % 10 == 0 else TICK_M[5] if m % 5 == 0 else TICK_M[1]

    meridiens = [k / 2 for k in range(int(math.ceil(lon0 * 2)), int(math.floor(lon1 * 2)) + 1)]
    paralleles = [k / 2 for k in range(int(math.ceil(lat0 * 2)), int(math.floor(lat1 * 2)) + 1)]
    lignes, ticks, etiquettes = [], [], []
    total = len(meridiens) + len(paralleles)
    for k, lon in enumerate(meridiens, 1):
        if progres is not None:
            progres("graticule", k, total)
        lignes.append(LineString([xy(lon, lat0), xy(lon, lat1)]))
        for m in range(int(math.ceil(lat0 * 60)), int(math.floor(lat1 * 60)) + 1):
            x, y = xy(lon, m / 60)
            t = demi(m) / merc.echelle_sol(m / 60)
            ticks.append(LineString([(x - t, y), (x + t, y)]))
    for k, lat in enumerate(paralleles, len(meridiens) + 1):
        if progres is not None:
            progres("graticule", k, total)
        lignes.append(LineString([xy(lon0, lat), xy(lon1, lat)]))
        for m in range(int(math.ceil(lon0 * 60)), int(math.floor(lon1 * 60)) + 1):
            x, y = xy(m / 60, lat)
            t = demi(m) / merc.echelle_sol(lat)
            ticks.append(LineString([(x, y - t), (x, y + t)]))
        for lon in meridiens:
            p = Point(*xy(lon, lat))
            etiquettes.append((p, {"n": etiquette_latitude(lat), "k": "n"}))
            etiquettes.append((p, {"n": etiquette_longitude(lon), "k": "e"}))
    return lignes, ticks, etiquettes


def grille_utm(em, em_wgs, progres=None):
    """([(ligne, c)], [(point, deux lettres)]) : la grille UTM de 10 km (`c` = 1 sur celle de 100 km) et les lettres de
    chaque carré de 100 km à 7 km de chacun de ses coins ; fuseaux et lettres comme `grille.py`."""
    lignes, points = [], []
    parties = list(mgrs.parties_par_fuseau(em, em_wgs))
    for k, (zone, partie) in enumerate(parties, 1):
        if progres is not None:
            progres("grille UTM", k, len(parties))
        vers_utm = Transformer.from_crs(3857, mgrs.epsg_fuseau(zone), always_xy=True)
        vers_merc = Transformer.from_crs(mgrs.epsg_fuseau(zone), 3857, always_xy=True)
        bords = [vers_utm.transform(*np.asarray(p.segmentize(5000.0).exterior.coords).T) for p in _polygones(partie)]
        ex = np.concatenate([b[0] for b in bords])
        ey = np.concatenate([b[1] for b in bords])
        e0, e1 = int(ex.min() // PAS_UTM - 1) * PAS_UTM, int(ex.max() // PAS_UTM + 2) * PAS_UTM
        n0, n1 = int(ey.min() // PAS_UTM - 1) * PAS_UTM, int(ey.max() // PAS_UTM + 2) * PAS_UTM
        es = np.arange(e0, e1 + 1, mgrs.PAS_DENSIFICATION)
        ns = np.arange(n0, n1 + 1, mgrs.PAS_DENSIFICATION)
        tracees = [(e, vers_merc.transform(np.full_like(ns, e), ns)) for e in range(e0, e1 + 1, PAS_UTM)]
        tracees += [(n, vers_merc.transform(es, np.full_like(es, n))) for n in range(n0, n1 + 1, PAS_UTM)]
        for valeur, (x, y) in tracees:
            for g in _lignes(LineString(np.column_stack([x, y])).intersection(partie)):
                lignes.append((g, 1 if valeur % 100000 == 0 else 0))
        for e in range(e0 // 100000 * 100000, e1 + 1, 100000):
            for n in range(n0 // 100000 * 100000, n1 + 1, 100000):
                for de in (COIN_UTM, 100000 - COIN_UTM):
                    for dn in (COIN_UTM, 100000 - COIN_UTM):
                        x, y = vers_merc.transform(e + de, n + dn)
                        p = Point(float(x), float(y))
                        if partie.contains(p):
                            points.append((p, mgrs.carre_100km(zone, e + de, n + dn)))
    return lignes, points


# ---------------------------------------------------------------------- tout ce qui se calcule une fois
def preparer(magasin, em, em_wgs, pyr, dossier_relief, mer, avec_batiments, journal=print, progres=None, etape=None):
    """Range au magasin les couches calculées une fois. `etape(nom)` est appelé après chacune."""
    def fait(nom):
        magasin.valider()
        if etape is not None:
            etape(nom)

    def ranger(couche, elements):
        for k, (g, props) in enumerate(elements):
            magasin.ajouter(couche, "%07d" % k, props, g)

    v = villes(magasin, em, avec_batiments, progres)
    ranger("villes", [(p, {"km2": km2}) for p, km2 in v])
    fait("villes : %d (%s)" % (len(v), "des bâtiments" if avec_batiments else "des agglomérations"))
    del v
    b = bois(magasin, em, pyr, progres)
    ranger("bois", [(p, {}) for p in b])
    fait("bois : %d" % len(b))
    del b
    c = cotes(em, pyr, progres)
    ranger("cotes", [(p, {"ft": ft}) for p, ft in c])
    fait("points cotés : %d" % len(c))
    s = altitudes_de_securite(em, dossier_relief, mer, progres)
    ranger("mef", [(p, {"g": str(g), "p": str(d)}) for p, g, d in s])
    fait("altitudes de sécurité : %d carreaux" % len(s))
    a = aerodromes(magasin, em, pyr, progres)
    ranger("disques", [(d, {}) for d, _, _ in a if shapely.intersects(em, d)])
    ranger("ad", [(p, props) for _, p, props in a if shapely.contains(em, p)])
    lignes, ticks, etiquettes = graticule(em, progres)
    ranger("grat", [(g, {}) for g in lignes if shapely.intersects(em, g)])
    ranger("ticks", [(g, {}) for g in ticks if shapely.intersects(em, g)])
    ranger("gratl", [(p, props) for p, props in etiquettes if shapely.contains(em, p)])
    u, ul = grille_utm(em, em_wgs, progres)
    ranger("utm", [(g, {"c": k}) for g, k in u])
    ranger("utml", [(p, {"n": n}) for p, n in ul if shapely.contains(em, p)])
    fait("aérodromes (%d), graticule, grille UTM" % len(a))


# ---------------------------------------------------------------------- les entités, à la bande
def zooms_de(couche, props, zooms):
    """Les zooms de la bande où l'entité se range."""
    if couche == "batiments":
        return [z for z in zooms if z >= 11]
    if couche == "ticks":
        return [z for z in zooms if 8 <= z <= 12]
    if couche == "utm" and not props["c"]:
        return [z for z in zooms if z >= 10]
    return zooms


def geometries(couche, g, b, em):
    """La géométrie d'une entité à la bande : simplifiée au demi-pixel (entière), puis coupée à l'emprise. [géométrie]."""
    if couche in POINTS:
        return [g] if shapely.contains(em, g) else []
    if couche in LIGNES:
        g = g.simplify(bandes.tolerance(b), preserve_topology=False)
    elif couche in POLYGONES:
        g = g.simplify(bandes.tolerance(b), preserve_topology=True)
        if not g.is_valid:
            g = shapely.make_valid(g)
    if g.is_empty or not shapely.intersects(g, em):
        return []
    if not shapely.contains(em, g):
        g = g.intersection(em)
    return _lignes(g) if couche in LIGNES else _polygones(g)


def _proprietes(couche, props):
    """Les propriétés écrites dans les tuiles."""
    if couche in ("cours_eau", "routes", "rail", "elec", "bois", "batiments", "pistes", "disques", "grat", "ticks",
                  "frontieres"):
        return {}
    return props


def produire_entites(ctx, b, zooms, zone, bloc, coll):
    for couche in ENTITES:
        if couche == "batiments" and not zooms_de(couche, {}, zooms):
            continue                                    # aucun zoom ne les montre : ils ne se lisent même pas
        for ident, props, g in ctx.magasin.entites(couche, zone):
            zs = zooms_de(couche, props, zooms)
            if not zs:
                continue
            for k, gg in enumerate(geometries(couche, g, b, ctx.em)):
                # une petite géométrie se coupe directement à chaque tuile ; une grande descend du zoom 5. Le seuil se
                # calcule sur la bande, pas sur `zs` que le zoom pivot réduit : le choix ne dépend pas du découpage en blocs
                x0, y0, x1, y1 = gg.bounds
                petit = max(x1 - x0, y1 - y0) < 2 * (2 * merc.DEMI_MONDE / 2 ** b[1])
                ranger = mvt.repartir_morceau if petit else mvt.repartir
                ranger(coll, couche, "%s|%06d" % (ident, k), gg, _proprietes(couche, props), zs, bloc)


# ---------------------------------------------------------------------- le relief : teintes et courbes, par cellule
def niveaux_courbes(b, alt_max):
    """Les niveaux (ft) calculés pour la bande : toutes les 500 ft et 250 ft ; aux bandes basses (jusqu'au zoom 6), les seuls
    multiples de 2000 ft et les bords des teintes."""
    if b[1] <= 6:
        n = set(range(2000, int(alt_max) + 1, 2000)) | set(NIVEAUX_TEINTES)
    else:
        n = set(range(500, int(alt_max) + 1, 500)) | set(NIVEAUX_TEINTES) | ({250} if b[1] >= 9 else set())
    return sorted(v for v in n if v <= alt_max)


def rang_courbe(ft):
    return 2 if ft % 2000 == 0 else 1 if ft % 1000 == 0 else 0


def zooms_de_la_courbe(ft, zooms):
    """Les zooms où la courbe du niveau se range : le style ne dessine que celles de `r` = 2 sous le zoom 8, et celle de
    250 ft à partir du zoom 9."""
    if ft == 250:
        return [z for z in zooms if z >= 9]
    if ft % 500 != 0:
        return []
    return zooms if rang_courbe(ft) == 2 else [z for z in zooms if z >= 8]


def boucle_min(ft, b, coslat):
    """La longueur (Mercator) sous laquelle une courbe fermée ne se dessine pas à la bande."""
    m = BOUCLE_MIN_250_M if ft == 250 else BOUCLE_MIN_M
    return max(bandes.SEUIL_LIGNE_PX * bandes.px(b), m / coslat)


class Champ:
    """Le relief lissé d'une cellule, en pieds (mer à zéro), sur la fenêtre ; le hors terrain est rempli, et retenu à part."""

    def __init__(self, pyr, zc, nv, x, y, coslat):
        n = 512 << (nv - zc)
        pas = merc.pixel(nv)
        bandes_cellule = derive.bandes_de_la_cellule(zc, nv)
        plus_long = max(boucle_min(250, b, coslat) for b in bandes_cellule)
        sigma = LISSAGE_M / (pas * coslat)
        m = int(math.ceil(plus_long / pas)) + int(4 * sigma + 0.5) + MARGE_EXTRA
        taille = n + 2 * m
        gx0, gy0 = x * n - m, y * n - m
        self.xs = -merc.DEMI_MONDE + (gx0 + np.arange(taille) + 0.5) * pas
        self.ys = merc.DEMI_MONDE - (gy0 + np.arange(taille) + 0.5) * pas
        self.pas = pas
        z = pyr.lire("dem", nv, gy0, gx0, taille, taille)
        z = np.where(pyr.lire("mer", nv, gy0, gx0, taille, taille) >= 128, 0.0, z).astype("float32")
        hors = np.isnan(z)
        self.hors = None
        if hors.any():
            self.hors = hors
            z = np.zeros_like(z) if hors.all() else terrain.remplir_hors_terrain(z, hors)
        if sigma >= 0.4:
            z = ndimage.gaussian_filter(z, sigma, mode="nearest")
        self.ft = z * np.float32(PIED)
        self.altitude_max = float(self.ft.max())
        self._lignes = {}
        self._generateur = None

    def lignes(self, ft):
        if ft not in self._lignes:
            if self._generateur is None:
                self._generateur = contourpy.contour_generator(self.xs, self.ys, self.ft,
                                                               line_type=contourpy.LineType.Separate)
            self._lignes[ft] = [np.asarray(l) for l in self._generateur.lines(float(ft)) if len(l) >= 2]
        return self._lignes[ft]

    def valeur(self, x, y):
        """Le champ (ft) au point Mercator, interpolé."""
        u = (x - self.xs[0]) / self.pas
        v = (self.ys[0] - y) / self.pas
        i = min(max(int(u), 0), len(self.xs) - 2)
        j = min(max(int(v), 0), len(self.ys) - 2)
        tu, tv = min(max(u - i, 0.0), 1.0), min(max(v - j, 0.0), 1.0)
        a = self.ft
        return float((a[j, i] * (1 - tu) + a[j, i + 1] * tu) * (1 - tv) + (a[j + 1, i] * (1 - tu) + a[j + 1, i + 1] * tu) * tv)

    def hors_terrain(self):
        """La zone hors terrain de la fenêtre (élargie d'un pixel), en polygone ; None s'il n'y en a pas."""
        if self.hors is None:
            return None
        masque = ndimage.binary_dilation(self.hors).astype("float32")
        gen = contourpy.contour_generator(self.xs, self.ys, masque, fill_type=contourpy.FillType.OuterOffset)
        polys = terrain.polygones_depuis_remplissage(gen, 0.5, 2.0)
        return shapely.union_all(polys) if polys else None


def classe_teinte(ft):
    """La borne basse de la teinte d'une altitude, ou None sous 500 ft."""
    classe = None
    for n in NIVEAUX_TEINTES:
        if ft >= n:
            classe = n
    return classe


def _hors_des_boucles(face, point, boucles, arbre):
    """(géométrie, point) pour classer la face : `point` est dans la face ; s'il tombe dans une boucle écartée, la face privée
    des boucles qui la touchent (son plus grand morceau) et un point de ce reste. Une boucle écartée n'a pas de courbe : elle
    ne découpe pas les faces, et ne doit pas non plus leur donner sa teinte."""
    if arbre is None or not len(arbre.query(point, predicate="within")):
        return face, point
    ks = np.sort(arbre.query(face, predicate="intersects"))
    reste = _polygones(face.difference(shapely.union_all([boucles[k] for k in ks])))
    if not reste:                                   # rien de la face hors des boucles : elle se classe comme elle est
        return face, point
    libre = max(reste, key=lambda p: p.area)
    return libre, libre.representative_point()


def teintes(champ, zone, traits, ecartees=()):
    """Les teintes de la zone : ses faces découpées par les courbes des bords (`traits`, celles-là mêmes qui se dessinent),
    classées par le champ, en un point hors des petites boucles `ecartees` de ces niveaux (des anneaux de points).
    {classe: géométrie}."""
    if traits:
        reseau = shapely.union_all(list(_lignes(zone.boundary)) + traits, grid_size=PRECISION_TEINTES)
        faces = _polygones(shapely.polygonize(list(_lignes(reseau))))
    else:
        faces = _polygones(zone)
    shapely.prepare(zone)
    boucles = [p for a in ecartees for p in _polygones(shapely.make_valid(Polygon(a)))]
    arbre = shapely.STRtree(boucles) if boucles else None
    par_classe = {}
    for f in faces:
        g, p = _hors_des_boucles(f, f.representative_point(), boucles, arbre)
        if not zone.contains(p):
            continue
        v = champ.valeur(p.x, p.y)
        if min(abs(v - n) for n in NIVEAUX_TEINTES) < 60.0 and g.area > champ.pas ** 2:
            # près d'un bord : le point le plus loin du contour de la face tranche
            c = shapely.maximum_inscribed_circle(g, champ.pas / 4)
            q = Point(shapely.get_coordinates(c)[0])
            q = _hors_des_boucles(g, q, boucles, arbre)[1]
            v = champ.valeur(q.x, q.y)
        classe = classe_teinte(v)
        if classe is not None:
            par_classe.setdefault(classe, []).append(f)
    return {c: shapely.union_all(fs) for c, fs in sorted(par_classe.items())}


def fragments(champ, b, zone, cle, coslat):
    """Les morceaux de la bande pour la cellule : [(couche, clé, géométrie, propriétés, niveau)]."""
    out = []
    tol = bandes.tolerance(b)
    hors = champ.hors_terrain()
    terre = zone if hors is None else zone.difference(hors)
    shapely.prepare(zone)
    traits, ecartees = [], []
    for ft in niveaux_courbes(b, champ.altitude_max):
        mini = boucle_min(ft, b, coslat)
        lst = champ.lignes(ft)
        lst = sorted(lst, key=lambda l: (round(float(l[0][0])), round(float(l[0][1])), len(l)))
        k = 0
        for c in lst:
            ligne = LineString(c)
            if np.array_equal(c[0], c[-1]) and ligne.length < mini:
                if ft in NIVEAUX_TEINTES and len(c) >= 4:
                    ecartees.append(c)
                continue
            if not zone.intersects(ligne):
                continue
            for morceau in _lignes(ligne.intersection(zone)):
                s = morceau.simplify(tol, preserve_topology=False)
                if s.is_empty or len(s.coords) < 2:
                    continue
                if ft in NIVEAUX_TEINTES:
                    traits.append(s)
                visibles = [s] if hors is None else _lignes(s.intersection(terre))
                for g in visibles:
                    out.append(("courbes", "%s|%05d|%06d" % (cle, ft, k), g, {"ft": ft, "r": rang_courbe(ft)}, ft))
                    k += 1
    for classe, g in teintes(champ, zone, traits, ecartees).items():
        if hors is not None:
            g = g.intersection(terre)
        for k, p in enumerate(_polygones(g)):
            out.append(("teintes", "%s|%05d|%06d" % (cle, classe, k), p, {"a": classe}, None))
    return out


def produire_derive(ctx, actives, zone, bloc, coll):
    """Les teintes et les courbes, cellule par cellule ; `actives` : [(bande, zooms)]."""
    coslat = math.cos(math.radians(latitude_milieu(ctx.em)))
    groupes = {}
    for b, zooms in actives:
        groupes.setdefault(derive.cellule_de(b), []).append((b, zooms))
    for (zc, nv), lst in sorted(groupes.items()):
        bo = ctx.em.bounds
        if zone is not None:
            bo = (max(bo[0], zone[0]), max(bo[1], zone[1]), min(bo[2], zone[2]), min(bo[3], zone[3]))
            if bo[0] > bo[2] or bo[1] > bo[3]:
                continue
        x0, x1, y0, y1 = merc.tuiles_touchant(zc, bo)
        for x in range(x0, x1 + 1):
            for y in range(y0, y1 + 1):
                z = derive.zone_de_cellule(zc, x, y, ctx.em)
                if z is None:
                    continue
                champ = Champ(ctx.pyr, zc, nv, x, y, coslat)
                cle = "%02d/%07d/%07d" % (zc, x, y)
                for b, zooms in lst:
                    for couche, c, g, props, ft in fragments(champ, b, z, cle, coslat):
                        zs = zooms if ft is None else zooms_de_la_courbe(ft, zooms)
                        if zs:
                            mvt.repartir_morceau(coll, couche, c, g, props, zs, bloc)
                del champ


# ---------------------------------------------------------------------- l'ombrage (relief.pmtiles)
OMBRE = (112, 78, 34)
LUMIERE = (255, 255, 246)
ECHELLES = ((70.0, 0.55, 1.5), (260.0, 0.45, 2.2))       # (flou en m au sol, poids, exagération du relief)
AZIMUT, HAUTEUR = 315.0, 45.0
OMBRE_MAX, LUMIERE_MAX = 0.5, 0.32


def encrage(h, pas_sol):
    """L'ombrage d'un relief (m) au pas donné au sol : (rgb, alpha de 0 à 1) ; nul sur le plat."""
    a, al = math.radians(AZIMUT), math.radians(HAUTEUR)
    s = 0.0
    for flou, poids, exageration in ECHELLES:
        g2, g1 = np.gradient(ndimage.gaussian_filter(h, flou / pas_sol, mode="nearest"), pas_sol)
        g1, g2 = g1 * exageration, g2 * exageration
        s = s + poids * (math.sin(al) + math.cos(al) * (-g1 * math.sin(a) + g2 * math.cos(a))) / np.sqrt(1 + g1 * g1 + g2 * g2)
    r = s / math.sin(al)
    ombre = np.clip((0.97 - r) * 0.85, 0.0, OMBRE_MAX)
    clair = np.clip((r - 1.06) * 0.9, 0.0, LUMIERE_MAX)
    rgb = np.empty(h.shape + (3,), dtype="uint8")
    rgb[:] = OMBRE
    rgb[clair > 0] = LUMIERE
    return rgb, np.maximum(ombre, clair)


def tuile_ombrage(z, x, y, pyr, emprise):
    """Une tuile RGBA : l'ombrage de cet habit ; transparente sur le plat, la mer, le hors terrain et hors de l'emprise."""
    t = merc.TAILLE_TUILE
    xmin, ymin, xmax, ymax = merc.bornes_tuile(z, x, y)
    pas_sol = merc.pixel(z) * _echelle((ymin + ymax) / 2)
    m = int(4 * max(e[0] for e in ECHELLES) / pas_sol + 0.5) + 2
    gx0, gy0 = x * t, y * t
    fen = pyr.lire("dem", z, gy0 - m, gx0 - m, t + 2 * m, t + 2 * m).astype("float64")
    hors = np.isnan(fen)
    if hors.all():
        return np.zeros((t, t, 4), dtype="uint8")
    if hors.any():
        fen = terrain.remplir_hors_terrain(fen, hors)
    rgb, a = encrage(fen, pas_sol)
    rgb, a = rgb[m:m + t, m:m + t], a[m:m + t, m:m + t]
    en_mer = pyr.lire("mer", z, gy0, gx0, t, t) >= 128
    if shapely.contains(emprise, box(xmin, ymin, xmax, ymax)):
        dedans = np.ones((t, t), dtype=bool)
    else:
        tr = from_origin(xmin, ymax, (xmax - xmin) / t, (ymax - ymin) / t)
        dedans = rasterize([(emprise, 1)], out_shape=(t, t), transform=tr, fill=0, all_touched=True, dtype="uint8").astype(bool)
    a = np.where(dedans & ~en_mer & ~hors[m:m + t, m:m + t], a, 0.0)
    out = np.zeros((t, t, 4), dtype="uint8")
    out[..., :3] = rgb
    out[..., 3] = np.rint(a * 255).astype("uint8")
    return out
