"""L'habit `tpc` (la carte de pilotage) : la clé `habit`, les deux fichiers facultatifs des éditions `couches-dcs-v1.5`, la
règle des villes, l'altitude de sécurité, les traits qui ne tremblent pas. Tout est synthétique ; aucun accès réseau."""
import copy
import hashlib
import json
import math
import os
import shutil

import numpy as np
import pytest
import shapely
from PIL import Image
from shapely.geometry import LineString, Point, Polygon, box

from conftest import RACINE
from test_dcs import (NOMS, URL_ED, URL_OSM, ecrire_relief, sha, au_manifeste, ecrire_edition, em_merc, feature, ligne, lire, poly, rect, une_cle_dcs)

from fabrique import bandes, dcs, glyphes, licence, merc, mvt, reliefdcs, sprite, style, styletpc, terrain, theatre as th, tpc
from fabrique import fabriquer as fab
from fabrique.verifier import citations_absentes, controles
from fabrique.magasin import Magasin
from fabrique.theatre import TheatreErreur

ELEC, BATI = "lignes_electriques.geojson.gz", "batiments.geojson.gz"
V15 = "couches-dcs-v1.5"


@pytest.fixture
def magasin(tmp_path):
    m = Magasin(str(tmp_path / "m.sqlite"))
    yield m
    m.fermer()


def edition_v15(dossier, contrat=V15, elec=True, bati=True, compte=None, **kw):
    d = ecrire_edition(str(dossier), contrat=contrat, **kw)
    if elec:
        au_manifeste(d, ELEC, [feature(1, {}, ligne([[35.98, 35.41], [36.01, 35.42]])),
                               feature(2, {}, ligne([[40.0, 40.0], [40.1, 40.1]]))], compte)
    if bati:
        au_manifeste(d, BATI, [feature(i, {}, poly(rect(36.0 + i / 1000, 35.43, 36.0004 + i / 1000, 35.4303)))
                               for i in range(3)])
    return d


# ---------------------------------------------------------------------- la clé `habit`
def descripteur(tmp_path, **cles):
    r = tmp_path / "racine"
    if not r.exists():
        (r / "zones").mkdir(parents=True)
        (r / "theatres").mkdir()
        shutil.copy(os.path.join(RACINE, "zones", "lattaquie.geojson"), r / "zones" / "e.geojson")
    d = dict({"nom": "mini", "emprise": "zones/e.geojson", "osm": [URL_OSM]}, **cles)
    (r / "theatres" / "mini.json").write_text(json.dumps(d))
    return th.charger_descripteur("mini", str(r))


def test_la_cle_habit(tmp_path):
    assert descripteur(tmp_path).habit is None
    assert descripteur(tmp_path, dcs=une_cle_dcs()).habit is None
    assert descripteur(tmp_path, dcs=une_cle_dcs(), habit="tpc").habit == "tpc"
    for valeur in ("papier", "TPC", "", None, 1, ["tpc"]):
        with pytest.raises(TheatreErreur, match="`habit` doit valoir"):
            descripteur(tmp_path, dcs=une_cle_dcs(), habit=valeur)
    with pytest.raises(TheatreErreur, match="`habit` exige la clé `dcs`"):
        descripteur(tmp_path, habit="tpc")


# ---------------------------------------------------------------------- les deux fichiers facultatifs
def test_les_deux_fichiers_en_papier_controles_et_comptes_jamais_ranges(tmp_path, magasin):
    ed = lire(edition_v15(tmp_path / "ed"), magasin)
    assert ed.elements[ELEC] == 2 and ed.elements[BATI] == 3
    assert magasin.compte("elec") == 0 and magasin.compte("batiments") == 0 and magasin.compte("eau") == 1
    assert ELEC not in ed.coupes and BATI not in ed.coupes


def test_les_deux_fichiers_en_tpc_ranges_et_la_mer_avec(tmp_path, magasin):
    ed = lire(edition_v15(tmp_path / "ed"), magasin, habit="tpc")
    assert magasin.compte("elec") == 1 and magasin.compte("batiments") == 3 and ed.absents == []
    assert ed.ecartes[ELEC] == 1 and ed.coupes[ELEC] == 1
    assert sorted(p["t"] for _, p, _ in magasin.entites("eau")) == ["lac", "mer"]
    assert {p["aerodrome"] for _, p, _ in magasin.entites("pistes")} == {"Piste Nord"}
    noms = {p["nom"]: (p["place"], p["rang"]) for _, p, _ in magasin.entites("lieux")}
    assert noms == {"ALPHAVILLE": ("city", 0), "Betaton": ("town", 2)}
    assert ed.resume()["city"]["ecrits"] == [("a1", "ALPHAVILLE")]


@pytest.mark.parametrize("contrat,elec,bati", [(V15, False, True), (V15, True, False), (V15, False, False),
                                               ("couches-dcs-v1.4", False, False)])
def test_un_fichier_absent_se_dit_et_la_lecture_continue(tmp_path, magasin, contrat, elec, bati):
    journal = []
    ed = dcs.lire_edition(edition_v15(tmp_path / "ed", contrat=contrat, elec=elec, bati=bati), magasin, em_merc(),
                          ["Alphaville"], journal=journal.append, habit="tpc")
    absents = [n for n, la in ((ELEC, elec), (BATI, bati)) if not la]
    assert ed.absents == absents
    for n in absents:
        assert any(n in ligne_ and "absent" in ligne_ for ligne_ in journal), n


def test_une_edition_plus_ancienne_ignore_les_deux_fichiers(tmp_path, magasin):
    ed = lire(edition_v15(tmp_path / "ed", contrat="couches-dcs-v1.4"), magasin, habit="tpc")
    assert BATI not in ed.elements and magasin.compte("batiments") == 0 and ed.absents == [ELEC, BATI]


@pytest.mark.parametrize("habit", [None, "tpc"])
def test_le_mauvais_compte_est_refuse(tmp_path, magasin, habit):
    d = edition_v15(tmp_path / "ed", compte=5)
    with pytest.raises(dcs.DcsErreur, match=r"lignes_electriques\.geojson\.gz : 2 éléments lus, 5 au manifeste"):
        lire(d, magasin, habit=habit)


def test_la_geometrie_est_controlee(tmp_path, magasin):
    d = ecrire_edition(str(tmp_path / "ed"), contrat=V15)
    au_manifeste(d, BATI, [feature(1, {}, ligne([[35.98, 35.41], [36.01, 35.42]]))])
    with pytest.raises(dcs.DcsErreur, match="une géométrie Polygon est attendue"):
        lire(d, magasin)


def test_le_rang_des_noms():
    noms = [("KUTAISI", 0, 0), ("SENAKI", 0, 0), ("Odishi", 0, 0)]
    assert dcs.rang_du_nom("N000000", "city", noms) == 0
    assert dcs.rang_du_nom("N000001", "town", noms) == 1
    assert dcs.rang_du_nom("N000002", "town", noms) == 2
    assert dcs.rang_du_nom("a12", "town", noms) == 2
    assert [n for n, _, _ in NOMS]                       # les noms synthétiques de test_dcs servent plus haut


# ---------------------------------------------------------------------- les villes
EM_VILLES = box(*(float(v) for v in (*merc.lonlat_vers_merc(35.9, 35.3), *merc.lonlat_vers_merc(36.1, 35.5))))
PAS_SOL = 1.0 / math.cos(math.radians(tpc.latitude_milieu(EM_VILLES)))
CX, CY = (float(v) for v in merc.lonlat_vers_merc(36.0, 35.4))


def maisons(x0, y0, x1, y1, pas_m=40.0, cote_m=16.0, trou=None):
    """Des bâtiments carrés semés sur un rectangle (mètres au sol autour du centre), sauf dans `trou`."""
    out = []
    for x in np.arange(x0, x1, pas_m):
        for y in np.arange(y0, y1, pas_m):
            if trou and trou[0] <= x <= trou[2] and trou[1] <= y <= trou[3]:
                continue
            out.append(box(CX + x * PAS_SOL, CY + y * PAS_SOL, CX + (x + cote_m) * PAS_SOL, CY + (y + cote_m) * PAS_SOL))
    return out


def ranger(magasin, batiments):
    for i, g in enumerate(batiments):
        magasin.ajouter("batiments", "b%06d" % i, {}, g)


def km2(p):
    return p.area / PAS_SOL ** 2 / 1e6


def test_la_regle_des_villes_un_trou_bouche_un_grand_trou_garde_une_ville_trop_petite(tmp_path, magasin):
    ranger(magasin, maisons(0, 0, 2000, 2000, trou=(300, 300, 500, 500))          # trou de moins de 0,1 km2 : bouché
           + maisons(3000, 0, 5000, 2000, trou=(3500, 500, 4500, 1500))            # trou d'1 km2 : gardé
           + maisons(6000, 0, 6200, 200)                                            # moins de 0,12 km2 : écartée
           + maisons(0, 3000, 600, 3600))
    v = tpc.villes(magasin, EM_VILLES, True)
    assert len(v) == 3
    par_taille = sorted(v, key=lambda t: t[1])
    assert [len(p.interiors) for p, _ in par_taille] == [0, 1, 0]
    assert 0.3 < par_taille[0][1] < 0.6                    # 600 m de côté
    assert 2.5 < par_taille[1][1] < 3.8                     # 4 km2 moins 1 km2 de trou
    assert 3.6 < par_taille[2][1] < 4.6                     # 4 km2, son trou bouché
    for p, s in v:
        assert s == pytest.approx(dcs.surface_sol_km2(p), abs=0.006) and s == round(s, 2)


def test_sans_batiments_les_agglomerations_aux_memes_seuils(tmp_path, magasin):
    def carre(x, cote, trou=None):
        ext = box(CX + x * PAS_SOL, CY, CX + (x + cote) * PAS_SOL, CY + cote * PAS_SOL)
        if trou:
            c = ext.centroid
            ext = ext.difference(box(c.x - trou / 2 * PAS_SOL, c.y - trou / 2 * PAS_SOL,
                                     c.x + trou / 2 * PAS_SOL, c.y + trou / 2 * PAS_SOL))
        return ext
    magasin.ajouter("localites", "a1", {}, carre(0, 1000, trou=250))
    magasin.ajouter("localites", "a2", {}, carre(2000, 300))                        # 0,09 km2
    magasin.ajouter("localites", "a3", {}, carre(3000, 1000, trou=400))
    v = tpc.villes(magasin, EM_VILLES, False)
    assert sorted((len(p.interiors), round(s)) for p, s in v) == [(0, 1), (1, 1)]


def test_les_villes_ne_dependent_pas_du_decoupage_en_morceaux(magasin):
    ranger(magasin, maisons(-1500, -900, 1900, 1200) + maisons(2500, 2500, 3100, 3300, pas_m=55))
    bx, by, aire = tpc.batiments_du_magasin(magasin)
    pas = tpc.CELLULE_VILLE_M * PAS_SOL
    resultats = []
    for taille in (16, 37, 1024):
        morceaux, champ = tpc.densite_baties(bx, by, aire, pas, taille=taille)
        polys = tpc.polygones_par_morceaux(champ, morceaux, pas, tpc.SEUIL_DENSITE, taille=taille)
        resultats.append([tpc.finir_ville(p, PAS_SOL) for p in polys])
    assert len(resultats[0]) >= 1
    for autre in resultats[1:]:
        assert len(autre) == len(resultats[0])
        for a, b in zip(resultats[0], autre):
            assert [s for _, s in a] == [s for _, s in b]
            for (p, _), (q, _) in zip(a, b):
                assert shapely.symmetric_difference(p, q).area < 1.0


def test_la_liste_des_villes_est_triee_et_ses_points_sont_dedans(magasin):
    ranger(magasin, maisons(0, 0, 800, 800) + maisons(-3000, 0, -2200, 800))
    v = tpc.villes(magasin, EM_VILLES, True)
    liste = tpc.liste_villes(v, EM_VILLES)
    assert len(liste) == 2 and liste == sorted(liste)
    for lon, lat, s in liste:
        p = Point(*(float(c) for c in merc.lonlat_vers_merc(lon, lat)))
        assert any(q.contains(p) and s == t for q, t in v)


# ---------------------------------------------------------------------- l'altitude de sécurité
@pytest.mark.parametrize("m,attendu", [
    (1000 / tpc.PIED, (1, 2)),                   # 1000 ft + 200 : pile à la centaine
    (1001 / tpc.PIED, (1, 3)),                   # un pied de plus : la centaine au-dessus
    (3801 / tpc.PIED, (4, 1)),
    (13000 / tpc.PIED, (13, 2)),
    (30 / tpc.PIED + 1e-6, (0, 3)),
    (29 / tpc.PIED, None),
    (0.0, None),
    (None, None),
])
def test_le_chiffre_de_securite_s_arrondit_au_dessus(m, attendu):
    assert tpc.chiffre_securite(m, True, False) == attendu


def test_un_carreau_incomplet_ou_tout_en_mer_n_a_pas_de_chiffre():
    assert tpc.chiffre_securite(1000.0, False, False) is None
    assert tpc.chiffre_securite(1000.0, True, True) is None


def ecrire_tuiles_natives(dossier, x0, x1, y0, y1, hauteur=100.0, pic=None, trous=(), sans=()):
    """Des tuiles z11 de relief : `hauteur` partout ; `pic` (x, y, ligne, colonne, m) ; `trous` : des tuiles (x, y) dont un
    pixel est hors terrain ; `sans` : des tuiles absentes."""
    for x in range(x0, x1 + 1):
        for y in range(y0, y1 + 1):
            if (x, y) in sans:
                continue
            h = np.full((256, 256), hauteur)
            if pic and pic[:2] == (x, y):
                h[pic[2], pic[3]] = pic[4]
            v = np.rint((h + 10000.0) / 0.1).astype("int64")
            im = np.zeros((256, 256, 4), dtype="uint8")
            im[..., 0], im[..., 1], im[..., 2], im[..., 3] = v >> 16, (v >> 8) & 255, v & 255, 255
            if (x, y) in trous:
                im[128, 128, 3] = 0
            d = os.path.join(str(dossier), "elevation", "11", str(x))
            os.makedirs(d, exist_ok=True)
            Image.fromarray(im, "RGBA").save(os.path.join(d, "%d.png" % y))


def test_le_carreau_sur_le_relief_natif(tmp_path):
    px = merc.pixel(11, 256)
    t = 256 * px
    x, y = int((CX + merc.DEMI_MONDE) // t), int((merc.DEMI_MONDE - CY) // t)

    def coin(i, j):
        return -merc.DEMI_MONDE + i * t, merc.DEMI_MONDE - j * t

    # une boîte à cheval sur quatre tuiles
    boite = (coin(x, y)[0] + 100 * px, coin(x, y + 1)[1] - 50 * px, coin(x + 1, y)[0] + 60 * px, coin(x, y)[1] - 70 * px)
    plein = tmp_path / "plein"
    ecrire_tuiles_natives(plein, x, x + 1, y, y + 1, pic=(x + 1, y + 1, 10, 20, 2000.0))
    assert tpc.examiner_carreau(str(plein), [], boite) == (2000.0, True, False)
    # un seul pixel inconnu, ou une tuile absente : pas de chiffre
    for nom, kw in (("trou", {"trous": {(x, y)}}), ("sans", {"sans": {(x + 1, y)}})):
        d = tmp_path / nom
        ecrire_tuiles_natives(d, x, x + 1, y, y + 1, **kw)
        m, complet, mer = tpc.examiner_carreau(str(d), [], boite)
        assert (m, complet, mer) == (100.0, False, False)
        assert tpc.chiffre_securite(m, complet, mer) is None
    # le pixel inconnu est de la mer de l'édition : le carreau reste complet
    d = tmp_path / "trou"
    assert tpc.examiner_carreau(str(d), [box(*boite).buffer(5000)], boite)[1:] == (True, True)
    m, complet, mer = tpc.examiner_carreau(str(d), [box(boite[0] - 1000, boite[1] - 1000, coin(x + 1, y)[0],
                                                        boite[3] + 1000)], boite)
    assert complet and not mer
    # aucune tuile, et la mer partout : complet, tout en mer, sans chiffre
    r = tpc.examiner_carreau(str(tmp_path / "vide"), [box(*boite).buffer(5000)], boite)
    assert r == (None, True, True) and tpc.chiffre_securite(*r) is None


def test_un_chiffre_au_centre_des_carreaux_de_l_emprise(tmp_path):
    em = box(*(float(v) for v in (*merc.lonlat_vers_merc(36.0, 35.5), *merc.lonlat_vers_merc(37.0, 36.0))))
    px = merc.pixel(11, 256) * 256
    x0 = int((em.bounds[0] + merc.DEMI_MONDE) // px) - 1
    x1 = int((em.bounds[2] + merc.DEMI_MONDE) // px) + 1
    y0 = int((merc.DEMI_MONDE - em.bounds[3]) // px) - 1
    y1 = int((merc.DEMI_MONDE - em.bounds[1]) // px) + 1
    ecrire_tuiles_natives(tmp_path, x0, x1, y0, y1, hauteur=304.8)
    s = tpc.altitudes_de_securite(em, str(tmp_path), [])
    assert [(g, d) for _, g, d in s] == [(1, 2), (1, 2)]
    lons = sorted(round(float(merc.merc_vers_lonlat(p.x, p.y)[0]), 2) for p, _, _ in s)
    assert lons == [36.25, 36.75]


# ---------------------------------------------------------------------- les points cotés
def test_les_points_cotes():
    pas, coslat = 38.0, 0.75
    yy, xx = np.mgrid[0:300, 0:300]

    def bosse(ligne_, colonne, hauteur, rayon_m):
        d = np.hypot(yy - ligne_, xx - colonne) * pas * coslat
        return np.clip(hauteur * (1 - d / rayon_m), 0, None)

    h = (bosse(80, 80, 500.0, 900.0) + bosse(80, 110, 300.0, 600.0)        # le second à 855 m du premier : pas un sommet
         + bosse(220, 220, 80.0, 900.0) + bosse(220, 80, 200.0, 900.0)).astype("float32")   # 80 m : sous le dénivelé
    assert sorted(tpc.cotes_de_la_cellule(h, coslat, pas)) == [(80, 80), (220, 80)]
    plat = np.zeros((200, 200), dtype="float32")
    assert tpc.cotes_de_la_cellule(plat, coslat, pas) == []
    mer = np.zeros(h.shape, dtype=bool)
    mer[60:100, 60:100] = True
    assert (80, 80) not in tpc.cotes_de_la_cellule(h, coslat, pas, mer)


# ---------------------------------------------------------------------- rien ne tremble
def test_les_traits_ne_tremblent_pas():
    xs = np.linspace(0.0, 20000.0, 400)
    trait = LineString(np.column_stack([CX - 10000 + xs, CY + 800 * np.sin(xs / 1500.0)]))
    surface = Polygon(np.column_stack([CX + 3000 * np.cos(np.linspace(0, 2 * math.pi, 200)),
                                       CY + 3000 * np.sin(np.linspace(0, 2 * math.pi, 200))]))
    origine = {tuple(c) for c in shapely.get_coordinates(trait)} | {tuple(c) for c in shapely.get_coordinates(surface)}
    for b in bandes.BANDES:
        for couche, g in (("routes", trait), ("eau", surface)):
            for r in tpc.geometries(couche, g, b, EM_VILLES):
                assert {tuple(c) for c in shapely.get_coordinates(r)} <= origine, (couche, b)
                assert shapely.hausdorff_distance(r, g.boundary if couche == "eau" else g) <= bandes.tolerance(b) * 1.5 \
                    or couche == "eau"
    assert tpc.COUCHES[:2] == ("teintes", "courbes") and tpc.ENTITES == tpc.COUCHES[2:]


def test_la_source_du_relief_natif_est_celle_du_jeu():
    assert reliefdcs.Z_NATIF == 11 and reliefdcs.TUILE == 256


# ---------------------------------------------------------------------- le style porté
EMPREINTE_STYLE = "a03d1385a7370f5b4b5100ff8b2a8320e7dfca938f03f27003559688f9b6fdf0"
PILES_DE_LA_REFERENCE = {"Archivo SemiBold": "Lieu", "Archivo Medium": "LieuFin", "Archivo Medium Italic": "Cote",
                         "Jost SemiBold": "Aero"}


BLANCS_EN_SIX_CHIFFRES = {"routes-b": "line-color", "gratl-n": "text-halo-color", "gratl-e": "text-halo-color"}


def retour_a_la_reference(couches):
    """Défait les seules différences du portage : les sources, la propriété `nom` des lieux, le rang, les piles de polices,
    la couche des frontières, et les trois blancs que la référence écrit `#fff`."""
    out = []
    for c in copy.deepcopy(couches):
        if c["id"] == "frontieres":
            continue
        if c.get("type") == "raster":
            assert c["source"] == "relief"
            c["source"] = "ombrage"
        elif "source" in c:
            assert c["source"] == "fond"
            couche = c.pop("source-layer")
            c["source"] = "noms" if couche == "lieux" else couche
            if couche == "lieux":
                assert c["filter"][1] == ["get", "rang"] and c["layout"]["text-field"] == ["get", "nom"]
                c["filter"][1] = ["get", "c"]
                c["layout"]["text-field"] = ["get", "n"]
        if c["id"] in BLANCS_EN_SIX_CHIFFRES:
            cle = BLANCS_EN_SIX_CHIFFRES[c["id"]]
            assert c["paint"][cle] == "#ffffff"
            c["paint"][cle] = "#fff"
        if "text-font" in c.get("layout", {}):
            c["layout"]["text-font"] = [PILES_DE_LA_REFERENCE[f] for f in c["layout"]["text-font"]]
        out.append(c)
    return out


def test_le_style_porte_est_celui_de_la_reference():
    texte = json.dumps(retour_a_la_reference(styletpc.couches()), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    assert hashlib.sha256(texte.encode("utf-8")).hexdigest() == EMPREINTE_STYLE


def test_les_frontieres_entre_l_utm_et_les_villes():
    ids = [c["id"] for c in styletpc.couches()]
    f = next(c for c in styletpc.couches() if c["id"] == "frontieres")
    assert f["source-layer"] == "frontieres" and f["paint"]["line-color"] == "#232326"
    assert ids.index("utm") < ids.index("frontieres") < ids.index("villes")


def test_les_deux_styles_sont_du_meme_habit():
    att = licence.attributions_courtes([], dcs=True, habit="tpc")
    clair, sombre = styletpc.construire(att, (36.0, 35.43)), styletpc.construire(att, (36.0, 35.43), sombre=True)
    assert clair["name"] == "tpc" and sombre["name"] == "tpc-sombre"
    assert clair["layers"] == sombre["layers"]
    assert clair["sources"]["relief"]["attribution"] == licence.TPC_RELIEF_COURT


def test_les_images_et_les_polices():
    for ratio in (1, 2):
        im = dict(sprite.images_tpc(ratio))
        assert list(im) == ["barbule", "pylone", "terrain", "point", "cercle"]
        assert [i.size for i in im.values()] == [(w * ratio, h * ratio) for w, h in
                                                 ((3, 9), (13, 13), (26, 26), (5, 5), (9, 9))]
    polices = glyphes.charger_polices_tpc(os.path.join(RACINE, "polices"))
    assert list(polices) == [n for n, _ in glyphes.POLICES_TPC]
    assert glyphes.couvre_tpc(polices, "KUTAISI 45/12") and not glyphes.couvre_tpc(polices, "\u10e5")
    assert polices["Jost SemiBold"].glyphe(ord("5")) != polices["Archivo SemiBold"].glyphe(ord("5"))


def test_la_licence_de_l_habit():
    sans = licence.paragraphes([], dcs=True, habit="tpc")
    assert sans == [licence.DCS_LONG, licence.POLICES_TPC, licence.CODE, licence.CODE_DETENTEUR]
    assert licence.paragraphes([], dcs=True, habit="tpc", batiments=True) == [
        licence.DCS_LONG, licence.BATIMENTS, licence.POLICES_TPC, licence.CODE, licence.CODE_DETENTEUR]
    assert licence.paragraphes([], dcs=True)[1] == licence.POLICES


# ---------------------------------------------------------------------- la syntaxe des couleurs d'un `match`
def couche_match(*valeur):
    return {"layers": [{"id": "x", "paint": {"fill-color": list(valeur)}}]}


def test_les_etiquettes_d_un_match_ne_sont_pas_des_couleurs():
    for etiquette in ("mer", "#fff", ["mer", "lac"]):
        assert style.couleurs_invalides(couche_match("match", ["get", "t"], etiquette, "#aabbcc", "rgb(1,2,3)")) == []
    imbrique = ["match", ["get", "t"], "mer", ["match", ["get", "u"], "red", "#aabbcc", "#001122"], "#ddeeff"]
    assert style.couleurs_invalides(couche_match(*imbrique)) == []


@pytest.mark.parametrize("mauvaise", ["#fff", "red", "hsl(1, 2%, 3%)"])
def test_une_mauvaise_couleur_rendue_par_un_match_ou_par_defaut_est_refusee(mauvaise):
    for valeur in (("match", ["get", "t"], "mer", mauvaise, "#aabbcc"),
                   ("match", ["get", "t"], "mer", "#aabbcc", mauvaise),
                   ("match", ["get", "t"], "mer", "#aabbcc", "lac", mauvaise, "#001122"),
                   ("match", ["get", "t"], "mer", ["match", ["get", "u"], 1, mauvaise, "#001122"], "#aabbcc")):
        assert style.couleurs_invalides(couche_match(*valeur)) == [("x", "fill-color", mauvaise)], valeur


# ---------------------------------------------------------------------- une petite fabrication de bout en bout
def fabriquer_tpc(jeu, tmp, bloc_zoom):
    """`fabriquer`, qui ne vérifie pas le dossier : le test le fait lui-même."""
    ed = edition_v15(tmp / "ed")
    relief = str(tmp / "relief")
    ecrire_relief(relief)
    sortie = str(tmp / "sortie")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(terrain, "MerParBandes", None)
        mp.setattr(terrain, "SourceDEM", None)
        fab.fabriquer(jeu["emprise"], [jeu["osm"]], str(tmp / "cache"), sortie, journal=lambda *a: None,
                      bloc_zoom=bloc_zoom,
                      dcs={"edition_dossier": ed, "relief_dossier": relief, "villes_controle": ["Alphaville", "Betaton"],
                           "url": URL_ED, "sha256": "a" * 64,
                           "relief_sha256": sha(os.path.join(relief, "relief.json")), "noms": None, "habit": "tpc"})
    return sortie


@pytest.fixture(scope="module")
def carte(jeu, tmp_path_factory):
    return fabriquer_tpc(jeu, tmp_path_factory.mktemp("tpc"), 8)


def test_la_petite_fabrication(carte):
    assert sorted(os.listdir(carte)) == ["LICENCE.txt", "fond.pmtiles", "glyphs", "manifeste.json", "relief.pmtiles",
                                         "sprite", "style-clair.json", "style-sombre.json"]
    m = json.load(open(os.path.join(carte, "manifeste.json")))
    assert m["habit"] == "tpc" and m["entrees"]["dcs"]["absents"] == []
    assert sorted(os.listdir(os.path.join(carte, "glyphs"))) == sorted(n for n, _ in glyphes.POLICES_TPC)


def test_une_image_ou_une_police_citee_et_absente_se_voit(carte):
    st = json.load(open(os.path.join(carte, "style-clair.json")))
    assert citations_absentes(carte, st) == []
    st["layers"].append({"id": "x", "layout": {"icon-image": "rien", "text-font": ["Personne"]}})
    assert len(citations_absentes(carte, st)) == 2


def test_la_petite_fabrication_passe_verifier(carte):
    ok, res = controles(carte, journal=lambda *a: None)
    assert ok, res["echecs"]


def test_le_meme_fond_a_un_autre_zoom_pivot(jeu, carte, tmp_path):
    autre = fabriquer_tpc(jeu, tmp_path, 10)
    assert sha(os.path.join(autre, "fond.pmtiles")) == sha(os.path.join(carte, "fond.pmtiles"))


# ---------------------------------------------------------------------- les teintes et les petites boucles écartées
def champ_synthetique(hauteur, cote_m=6000.0, n=301):
    """Un `tpc.Champ` écrit à la main : `hauteur(distance au centre en m au sol)` en pieds, sur un carré de `cote_m` mètres."""
    champ = tpc.Champ.__new__(tpc.Champ)
    champ.pas = cote_m * PAS_SOL / (n - 1)
    champ.xs = CX + (np.arange(n) - (n - 1) / 2) * champ.pas
    champ.ys = CY - (np.arange(n) - (n - 1) / 2) * champ.pas
    gx, gy = np.meshgrid(champ.xs, champ.ys)
    champ.ft = hauteur(np.hypot(gx - CX, gy - CY) / PAS_SOL).astype("float32")
    champ.altitude_max = float(champ.ft.max())
    champ.hors, champ._lignes, champ._generateur = None, {}, None
    return champ


@pytest.mark.parametrize("centre,rayon_m", [(5600.0, 300.0), (400.0, 150.0)], ids=["sommet", "creux"])
def test_une_petite_boucle_ecartee_ne_donne_pas_sa_teinte(centre, rayon_m):
    # un plateau à 3 000 ft, et au milieu un petit cône : ses courbes de 5 000 (sommet) ou de 2 000 et 1 000 ft (creux) font
    # moins de 800 m, elles ne se dessinent pas. La face qui les entoure a son point représentatif en plein dedans
    champ = champ_synthetique(lambda d: 3000.0 + (centre - 3000.0) * np.clip(1 - d / rayon_m, 0.0, None))
    zone = box(CX - 2000 * PAS_SOL, CY - 2000 * PAS_SOL, CX + 2000 * PAS_SOL, CY + 2000 * PAS_SOL)
    assert zone.representative_point().distance(Point(CX, CY)) < 10 * PAS_SOL
    out = tpc.fragments(champ, (11, 12), zone, "c", 1.0 / PAS_SOL)
    assert [p["ft"] for couche, _, _, p, _ in out if couche == "courbes" and p["ft"] in tpc.NIVEAUX_TEINTES] == []
    faces = [(p["a"], g) for couche, _, g, p, _ in out if couche == "teintes"]
    assert [a for a, _ in faces] == [2000]                        # le plateau : ni teinte 5000, ni perte de teinte
    assert faces[0][1].area == pytest.approx(zone.area, rel=1e-6)


# ---------------------------------------------------------------------- le même fond à deux zooms pivots, grands polygones
def couronne(x, y, diametre_m, epaisseur_m, ondes=47, n=720):
    """Un anneau au bord festonné, de `diametre_m` de diamètre (mètres Mercator) : la découpe en descendant du zoom 5 et la
    découpe directe n'en donnent pas les mêmes octets, ce qui montre laquelle des deux a servi."""
    a = np.linspace(0.0, 2 * math.pi, n, endpoint=False)
    r = diametre_m / 2 / 1.12 * (1 + 0.12 * np.sin(ondes * a))

    def anneau(rayon):
        return Polygon(np.column_stack([x + rayon * np.cos(a), y + rayon * np.sin(a)]))

    return anneau(r).difference(anneau(r - epaisseur_m))


def tuiles_des_entites(magasin, em, em_wgs, pivot, dossier):
    """Les tuiles de fond des seules entités du magasin, par les blocs et le survol de la fabrique."""
    dossier.mkdir()
    depot = mvt.Depot(str(dossier / "fond.tuiles"))
    try:
        ctx = fab.Contexte(em, em_wgs, magasin, None, depot, {}, "tpc")
        ctx.produire_derive = lambda *a: None
        for bloc in fab.blocs_du_pivot(pivot, em):
            fab.traiter_bloc(ctx, bloc)
        fab.traiter_survol(ctx, pivot, str(dossier))
        return {k: depot.lire(*k) for k in depot.index}
    finally:
        depot.fermer()


def test_de_grands_polygones_identiques_a_deux_zooms_pivots(tmp_path, magasin):
    grand = couronne(CX, CY, 400000.0, 3000.0)
    moyen = couronne(CX, CY, 120000.0, 20000.0)
    magasin.ajouter("eau", "a1", {"t": "lac"}, grand)
    magasin.ajouter("eau", "a2", {"t": "lac"}, moyen)
    magasin.valider()
    em = box(*shapely.union(grand, moyen).bounds).buffer(1000.0)
    em_wgs = shapely.transform(em, lambda c: np.column_stack(merc.merc_vers_lonlat(c[:, 0], c[:, 1])))
    a = tuiles_des_entites(magasin, em, em_wgs, 8, tmp_path / "p8")
    b = tuiles_des_entites(magasin, em, em_wgs, 10, tmp_path / "p10")
    assert sorted(a) == sorted(b) and len(a) > 100
    assert [k for k in sorted(a) if a[k] != b[k]] == []


# ---------------------------------------------------------------------- les noms d'aérodromes
def test_le_nom_d_un_aerodrome_sans_les_accents_que_jost_n_a_pas():
    polices = glyphes.charger_polices_tpc(os.path.join(RACINE, "polices"))
    cmap = polices[glyphes.PILE_AERO_TPC].cmap
    assert glyphes.nom_aerodrome_tpc(polices, "Kutaisi") == "KUTAISI"
    assert glyphes.nom_aerodrome_tpc(polices, "Çiğli") == "ÇIĞLI"                # Jost les a : ils restent
    absent = "\u1ea4"                                                            # A accent circonflexe et aigu
    assert ord(absent) not in cmap
    assert glyphes.nom_aerodrome_tpc(polices, "B" + absent) == "BA"
    assert glyphes.nom_aerodrome_tpc(polices, "Senaki \u10e1") is None           # une lettre géorgienne : pas d'accent


def piste(aerodrome):
    return [feature(1, {"aerodrome": aerodrome, "piste": "09-27", "longueur_m": 1800.0, "largeur_m": 45.0},
                    poly(rect(35.992, 35.4150, 36.008, 35.4154)))]


def edition_aerodrome(dossier, aerodrome):
    d = ecrire_edition(str(dossier), contrat=V15, **{"pistes.geojson.gz": piste(aerodrome)})
    with open(os.path.join(d, "aerodromes.csv"), "w", encoding="utf-8", newline="") as f:
        f.write("nom,oaci,lat,lon,type\n%s,,35.415,36.0,aerodrome\n" % aerodrome)
    chemin = os.path.join(d, dcs.NOM_MANIFESTE)
    with open(chemin, encoding="utf-8") as f:
        m = json.load(f)
    e = next(x for x in m["fichiers"] if x["nom"] == "aerodromes.csv")
    with open(os.path.join(d, "aerodromes.csv"), "rb") as f:
        octets = f.read()
    e.update(octets=len(octets), sha256=hashlib.sha256(octets).hexdigest())
    with open(chemin, "w", encoding="utf-8") as f:
        json.dump(m, f)
    return d


def test_la_lecture_ecrit_le_nom_de_l_aerodrome_ou_refuse_en_le_nommant(tmp_path, magasin):
    polices = glyphes.charger_polices_tpc(os.path.join(RACINE, "polices"))

    def nom_aerodrome(n):
        return glyphes.nom_aerodrome_tpc(polices, n)

    lire(edition_aerodrome(tmp_path / "a", "B\u1ea5 Nord"), magasin, habit="tpc", nom_aerodrome=nom_aerodrome)
    assert [(p["aerodrome"], p["nom"]) for _, p, _ in magasin.entites("pistes")] == [("B\u1ea5 Nord", "BA NORD")]
    autre = Magasin(str(tmp_path / "autre.sqlite"))
    try:
        with pytest.raises(dcs.DcsErreur, match="l'aérodrome 'Piste \u10e1'"):
            lire(edition_aerodrome(tmp_path / "b", "Piste \u10e1"), autre, habit="tpc", nom_aerodrome=nom_aerodrome)
    finally:
        autre.fermer()


def test_verifier_exige_les_plages_de_jost_pour_les_aerodromes(carte, tmp_path):
    copie = str(tmp_path / "carte")
    shutil.copytree(carte, copie)
    os.remove(os.path.join(copie, "glyphs", glyphes.PILE_AERO_TPC, "0-255.pbf"))
    ok, res = controles(copie, journal=lambda *a: None)
    assert not ok
    assert any("PISTE NORD" in e and "plage de glyphes 0-255" in e for e in res["echecs"]), res["echecs"]


# ---------------------------------------------------------------------- la progression, les bâtiments
def test_les_couches_calculees_une_fois_disent_leur_progression(magasin):
    ranger(magasin, maisons(0, 0, 800, 800))
    magasin.ajouter("pistes", "p1", {"aerodrome": "Piste Nord"}, box(CX, CY, CX + 2000 * PAS_SOL, CY + 45 * PAS_SOL))
    vus = []

    def progres(nom, n, total):
        assert 1 <= n <= total, nom
        vus.append(nom)

    class Pyramide:                                       # aucun relief : les aérodromes n'ont pas d'altitude
        class g:
            @staticmethod
            def niveau(z):
                return 0, 0, 0, 0

    tpc.villes(magasin, EM_VILLES, True, progres)
    assert {"villes : bâtiments", "villes : densité", "villes : contours"} <= set(vus)
    tpc.aerodromes(magasin, EM_VILLES, Pyramide(), progres)
    tpc.graticule(EM_VILLES, progres)
    em_wgs = box(35.9, 35.3, 36.1, 35.5)
    tpc.grille_utm(EM_VILLES, em_wgs, progres)
    assert {"aérodromes", "graticule", "grille UTM"} <= set(vus)


@pytest.mark.parametrize("b,zooms,lus", [((9, 10), [9, 10], False), ((11, 12), [11, 12], True), ((13, 14), [13, 14], True),
                                         ((11, 12), [], False)])
def test_les_batiments_ne_se_lisent_qu_aux_zooms_qui_les_montrent(magasin, b, zooms, lus):
    ranger(magasin, maisons(0, 0, 200, 200))
    demandes = []

    class Espion:
        def entites(self, couche, zone=None):
            demandes.append(couche)
            return magasin.entites(couche, zone)

    class Contexte:
        em = EM_VILLES
        magasin = Espion()

    tpc.produire_entites(Contexte(), b, zooms, None, None, mvt.Collecteur())
    assert ("batiments" in demandes) == lus
    assert "routes" in demandes
