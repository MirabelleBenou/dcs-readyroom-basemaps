"""Un théâtre dessiné depuis les données de DCS World : le descripteur, l'édition (contrôles, lecture ligne à ligne, noms),
le relief du jeu (tuiles Terrain-RGB, hors terrain) et une fabrication complète. Tout est synthétique, écrit par le test ;
aucun accès réseau (l'édition est servie à `theatre` par un `ouvrir` local)."""
import gzip
import hashlib
import io
import json
import os
import shutil
import zipfile

import mapbox_vector_tile
import numpy as np
import pytest
from PIL import Image
from shapely.geometry import box

from conftest import LAT0, LAT1, LON0, LON1, RACINE
from fabrique import dcs, licence, merc, reliefdcs, terrain, theatre as th
from fabrique.emprise import lire_emprise
from fabrique.fabriquer import emprise_merc
from fabrique.magasin import Magasin
from fabrique.progres import Progres
from fabrique.theatre import TheatreErreur, valider_dcs
from fabrique.verifier import controles, lire_tuiles

URL_OSM = "https://exemple.invalid/mini.osm"
URL_ED = "https://github.com/exemple/depot/releases/download/essai/edition.zip"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
COUCHES = ("mer", "rivage", "eau", "cours_eau", "courbes", "forets", "localites", "lieux", "routes", "rail", "pistes",
           "frontieres", "grille")
VILLES = ["Ville%d" % i for i in range(10)]
CLAIRE, FONCEE = "#f0e68c", "#4a5a2a"


# ---------------------------------------------------------------------- l'édition synthétique, sur l'emprise de conftest
def rect(x0, y0, x1, y1):
    return [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]


def feature(i, props, geometrie):
    return {"type": "Feature", "id": i, "properties": dict(props, id=i), "geometry": geometrie}


def poly(coords):
    return {"type": "Polygon", "coordinates": coords}


def ligne(coords):
    return {"type": "LineString", "coordinates": coords}


def ecrire_geojson(chemin, elements, premiere_ligne_pleine=False):
    """Un élément par ligne ; la première ligne peut déjà porter le premier élément ; la dernière finit par `]}`."""
    lignes = [json.dumps(e, separators=(",", ":")) for e in elements]
    texte = dcs.ENTETE + ("\n" if not premiere_ligne_pleine else "") + ",\n".join(lignes) + "\n" + dcs.PIED + "\n"
    with gzip.GzipFile(chemin, "wb", mtime=0) as f:
        f.write(texte.encode("utf-8"))


def donnees():
    """Les couches de l'édition : {fichier: éléments}. La mer déborde l'emprise ; la grande agglomération aussi."""
    mer = feature(1, {"type": "mer"}, poly(rect(LON0 - 0.08, LAT0 - 0.05, 35.985, LAT1 + 0.05)))
    lac = feature(2, {"type": "lac"}, poly(rect(36.002, 35.41, 36.016, 35.42)))
    return {
        "eau.geojson.gz": [mer, lac],
        "routes.geojson.gz": [
            feature(1, {"couleur": "5", "classe": "inconnue", "bloc": 1}, ligne([[LON0 - 0.01, 35.43], [36.0, 35.434], [LON1 + 0.01, 35.43]])),
            feature(2, {"couleur": "5", "classe": "inconnue", "bloc": 1}, ligne([[40.0, 40.0], [40.1, 40.1]]))],   # hors de l'emprise
        "cours_eau.geojson.gz": [feature(1, {"couleur": "6", "classe": "inconnue", "bloc": 1},
                                         ligne([[35.99, 35.455], [36.005, 35.44], [36.02, 35.425], [36.025, 35.405]]))],
        "rail.geojson.gz": [feature(1, {"couleur": "11", "bloc": 1}, ligne([[LON0 + 0.001, 35.42], [36.0, 35.4225], [LON1 - 0.001, 35.42]]))],
        "agglomerations.geojson.gz": [
            feature(1, {"couleur": "4", "bloc": 1}, poly(rect(35.95, 35.38, 36.012, 35.47))),        # plus de 31 km2, déborde
            feature(2, {"couleur": "4", "bloc": 1}, poly(rect(36.02, 35.445, 36.028, 35.452)))],     # petite
        "forets.geojson.gz": [
            feature(1, {"couleur": CLAIRE}, poly(rect(36.0, 35.425, 36.02, 35.44))),
            feature(2, {"couleur": FONCEE}, poly(rect(36.0, 35.445, 36.025, 35.458)))],
        "pistes.geojson.gz": [feature(1, {"aerodrome": "Piste Nord", "piste": "09-27", "longueur_m": 1800.0, "largeur_m": 45.0},
                                      poly(rect(35.992, 35.4150, 36.008, 35.4154)))],
    }


NOMS = [("Alphaville", 35.98, 35.43), ("Mosque", 35.985, 35.44), ("Betaton", 36.024, 35.448), ("Nowhere", 36.028, 35.405)]


def ecrire_edition(dossier, nom="essai-synthetique", noms=NOMS, contrat=dcs.CONTRAT, **changements):
    """Écrit l'édition et son MANIFESTE.json (octets, sha256, éléments). `changements` : {fichier: éléments} remplacés."""
    os.makedirs(dossier, exist_ok=True)
    d = donnees()
    d.update(changements)
    fichiers = []
    for f, elems in d.items():
        ecrire_geojson(os.path.join(dossier, f), elems, premiere_ligne_pleine=(f == "rail.geojson.gz"))
    with open(os.path.join(dossier, "noms.csv"), "w", encoding="utf-8", newline="") as f:
        f.write("nom,lat,lon,type\n" + "".join("%s,%.6f,%.6f,\n" % (n, la, lo) for n, lo, la in noms))
    with open(os.path.join(dossier, "aerodromes.csv"), "w", encoding="utf-8", newline="") as f:
        f.write("nom,oaci,lat,lon,type\nPiste Nord,,35.415,36.0,aerodrome\n")
    comptes = {f: len(e) for f, e in d.items()}
    comptes["noms.csv"], comptes["aerodromes.csv"] = len(noms), 1
    for f in dcs.FICHIERS:
        b = open(os.path.join(dossier, f), "rb").read()
        fichiers.append({"nom": f, "octets": len(b), "sha256": hashlib.sha256(b).hexdigest(), "elements": comptes[f]})
    with open(os.path.join(dossier, dcs.NOM_MANIFESTE), "w", encoding="utf-8") as f:
        json.dump({"contrat": contrat, "theatre": "essai", "edition": nom, "fichiers": fichiers}, f)
    return dossier


def zipper(dossier, chemin, dans_un_dossier=False):
    with zipfile.ZipFile(chemin, "w") as z:
        for f in sorted(os.listdir(dossier)):
            z.write(os.path.join(dossier, f), ("edition-v1/" + f) if dans_un_dossier else f)
    return chemin


def sha(chemin):
    return hashlib.sha256(open(chemin, "rb").read()).hexdigest()


# ---------------------------------------------------------------------- le relief synthétique : des tuiles z11
Y_HORS = (36.015, 35.445)          # le coin nord-est de l'emprise (lon, lat) est transparent : hors terrain


def ecrire_relief(dossier, hors=Y_HORS):
    """Des tuiles Terrain-RGB z11 qui couvrent l'emprise : un plan incliné de 0 m (à l'ouest) à ~1 500 m (à l'est),
    avec, au nord-est, un carré d'alpha 0."""
    os.makedirs(dossier, exist_ok=True)
    b = emprise_merc(lire_emprise_boite()).bounds
    x0, x1, y0, y1 = merc.tuiles_touchant(11, (b[0] - 100, b[1] - 100, b[2] + 100, b[3] + 100))
    n = 0
    for x in range(x0, x1 + 1):
        for y in range(y0, y1 + 1):
            xmin, ymin, xmax, ymax = merc.bornes_tuile(11, x, y)
            cx = xmin + (np.arange(256) + 0.5) * (xmax - xmin) / 256
            cy = ymax - (np.arange(256) + 0.5) * (ymax - ymin) / 256
            lon, _ = merc.merc_vers_lonlat(cx, np.zeros_like(cx))
            _, lat = merc.merc_vers_lonlat(np.zeros_like(cy), cy)
            h = np.clip((lon - 35.985) * 40000.0, 0.0, 1500.0)[None, :] + 0.0 * lat[:, None]
            v = np.rint((h + 10000.0) / 0.1).astype("int64")
            im = np.zeros((256, 256, 4), dtype="uint8")
            im[..., 0], im[..., 1], im[..., 2] = v >> 16, (v >> 8) & 255, v & 255
            im[..., 3] = 255
            if hors is not None:
                im[(lat[:, None] > hors[1]) & (lon[None, :] > hors[0]), 3] = 0
            d = os.path.join(dossier, "elevation", "11", str(x))
            os.makedirs(d, exist_ok=True)
            Image.fromarray(im, "RGBA").save(os.path.join(d, "%d.png" % y))
            n += 1
    with open(os.path.join(dossier, "relief.json"), "w", encoding="utf-8") as f:
        json.dump({"format": reliefdcs.FORMAT, "edition": "relief-synthetique", "minZoom": 6, "maxNativeZoom": 11,
                   "tileSize": 256, "layers": {"elevation": {"path": "elevation/{z}/{x}/{y}.png", "encoding": "terrain-rgb",
                                                            "base_m": -10000, "step_m": 0.1}}}, f)
    return n


def lire_emprise_boite():
    from shapely.geometry import box as b
    return b(LON0, LAT0, LON1, LAT1)


class Reponse:
    def __init__(self, contenu):
        self.flux = io.BytesIO(contenu)
        self.status = 200
        self.headers = {"Content-Length": str(len(contenu))}

    def read(self, n=-1):
        return self.flux.read(n if n and n > 0 else 1024)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


# ---------------------------------------------------------------------- le descripteur
def une_cle_dcs(**plus):
    d = {"edition": {"url": URL_ED, "sha256": "a" * 64}, "relief_sha256": "b" * 64, "villes_controle": list(VILLES)}
    d.update(plus)
    return d


def test_descripteur_dcs_accepte():
    x = une_cle_dcs()
    assert valider_dcs(x) is x
    assert "dcs" in th.CLES and th.CLES[-1] == "dcs"


@pytest.mark.parametrize("changement,message", [
    ({"inconnue": 1}, "clé inconnue : inconnue"),
    ({"edition": {"url": URL_ED, "sha256": "a" * 64, "plus": 1}}, "clé inconnue : plus"),
    ({"edition": {"url": URL_ED}}, "clé manquante : sha256"),
    ({"edition": {"url": "http://github.com/x/y.zip", "sha256": "a" * 64}}, "https://github.com/"),
    ({"edition": {"url": "https://exemple.invalid/y.zip", "sha256": "a" * 64}}, "https://github.com/"),
    ({"edition": {"url": "https://github.com/x/y.tar", "sha256": "a" * 64}}, ".zip"),
    ({"edition": {"url": "https://github.com/x/y.zip?a=1", "sha256": "a" * 64}}, r"finit en \.zip"),
    ({"edition": {"url": "https://github.com/x y/z.zip", "sha256": "a" * 64}}, "refusée"),
    ({"edition": {"url": URL_ED, "sha256": "A" * 64}}, "sha256 de 64 hexadécimaux minuscules"),
    ({"edition": {"url": URL_ED, "sha256": "a" * 63}}, "sha256 de 64 hexadécimaux minuscules"),
    ({"relief_sha256": "g" * 64}, "relief_sha256"),
    ({"villes_controle": VILLES[:9]}, "au moins 10"),
    ({"villes_controle": VILLES[:9] + [VILLES[0]]}, "deux fois"),
    ({"villes_controle": VILLES[:9] + [""]}, "non vides"),
    ({"villes_controle": "Damas"}, "liste"),
])
def test_descripteur_dcs_refuse(changement, message):
    with pytest.raises(TheatreErreur, match=message):
        valider_dcs(une_cle_dcs(**changement))


def test_descripteur_dcs_manquant_ou_mal_forme():
    for cle in ("edition", "relief_sha256", "villes_controle"):
        x = une_cle_dcs()
        del x[cle]
        with pytest.raises(TheatreErreur, match="clé manquante : " + cle):
            valider_dcs(x)
    with pytest.raises(TheatreErreur, match="objet"):
        valider_dcs([])


def test_un_descripteur_sans_dcs_se_charge_comme_avant_et_celui_qui_le_porte_aussi(tmp_path):
    r = tmp_path / "racine"
    (r / "zones").mkdir(parents=True)
    (r / "theatres").mkdir()
    shutil.copy(os.path.join(RACINE, "zones", "lattaquie.geojson"), r / "zones" / "e.geojson")
    d = {"nom": "mini", "emprise": "zones/e.geojson", "osm": [URL_OSM]}
    (r / "theatres" / "mini.json").write_text(json.dumps(d))
    assert th.charger_descripteur("mini", str(r)).dcs is None
    (r / "theatres" / "mini.json").write_text(json.dumps(dict(d, dcs=une_cle_dcs())))
    assert th.charger_descripteur("mini", str(r)).dcs == une_cle_dcs()
    (r / "theatres" / "mini.json").write_text(json.dumps(dict(d, dcs=une_cle_dcs(plus=1))))
    with pytest.raises(TheatreErreur, match="clé inconnue"):
        th.charger_descripteur("mini", str(r))


def test_seuls_syria_germanycw_et_caucasus_portent_dcs():
    for nom in th.lister_descripteurs():
        if nom in ("syria", "germanycw", "caucasus"):
            assert th.charger_descripteur(nom).dcs is not None, nom
        else:
            assert th.charger_descripteur(nom).dcs is None, nom


# ---------------------------------------------------------------------- l'édition : lecture, contrôles
@pytest.fixture
def magasin(tmp_path):
    m = Magasin(str(tmp_path / "m.sqlite"))
    yield m
    m.fermer()


def em_merc():
    return emprise_merc(lire_emprise_boite())


def lire(dossier, magasin, villes=("Alphaville", "Betaton"), **kw):
    return dcs.lire_edition(str(dossier), magasin, em_merc(), list(villes), journal=lambda *a: None, **kw)


def test_lecture_ligne_a_ligne_une_ligne_pleine_ou_non(tmp_path):
    for plein in (False, True):
        f = str(tmp_path / ("a%d.geojson.gz" % plein))
        ecrire_geojson(f, [feature(i, {}, poly(rect(0, 0, 1, 1))) for i in range(5)], premiere_ligne_pleine=plein)
        assert [e["id"] for e in dcs.lire_elements(f)] == list(range(5))
    vide = str(tmp_path / "vide.geojson.gz")
    ecrire_geojson(vide, [])
    assert list(dcs.lire_elements(vide)) == []


def test_lecture_refuse_un_fichier_tronque_ou_mal_forme(tmp_path):
    f = str(tmp_path / "t.geojson.gz")
    with gzip.open(f, "wt") as h:
        h.write(dcs.ENTETE + "\n" + json.dumps(feature(1, {}, poly(rect(0, 0, 1, 1)))) + ",\n")
    with pytest.raises(dcs.DcsErreur, match="tronqué"):
        list(dcs.lire_elements(f))
    with gzip.open(f, "wt") as h:
        h.write('{"type":"Autre"}\n]}\n')
    with pytest.raises(dcs.DcsErreur, match="première ligne"):
        list(dcs.lire_elements(f))
    with open(f, "wb") as h:
        h.write(b"pas du gzip")
    with pytest.raises(dcs.DcsErreur, match="lecture impossible"):
        list(dcs.lire_elements(f))


def test_edition_lue_dans_le_magasin(tmp_path, magasin):
    ed = lire(ecrire_edition(str(tmp_path / "ed")), magasin)
    assert {c: magasin.compte(c) for c in ("eau", "cours_eau", "forets", "localites", "lieux", "routes", "rail", "pistes")} == {
        "eau": 1, "cours_eau": 1, "forets": 1, "localites": 2, "lieux": 2, "routes": 1, "rail": 1, "pistes": 1}
    assert len(ed.mer) == 1 and ed.forets_claires == 1 and ed.nom == "essai-synthetique"
    # les éléments qui sortent de l'emprise : coupés (un sommet dehors) ou écartés (tout dehors) ; comptés par fichier
    assert ed.coupes["eau.geojson.gz"] == 1 and ed.coupes["agglomerations.geojson.gz"] == 1
    assert ed.coupes["routes.geojson.gz"] == 2 and ed.ecartes["routes.geojson.gz"] == 1
    assert ed.coupes["pistes.geojson.gz"] == 0 and ed.coupes["forets.geojson.gz"] == 0 and ed.coupes["rail.geojson.gz"] == 0
    # un nom par agglomération : jamais « Mosque », jamais le nom hors agglomération ; `city` à 30 km2 ou plus
    assert ed.resume() == {"city": {"ecrits": [("a1", "Alphaville")], "tus": []},
                           "town": {"ecrits": [("a2", "Betaton")], "tus": []}}
    assert {i: p["place"] for i, p, _ in magasin.entites("lieux")} == {"a1": "city", "a2": "town"}
    # toutes les routes et tous les cours d'eau : la classe `inconnue`, jamais de `lien`
    for c in ("routes", "cours_eau"):
        assert [p for _, p, _ in magasin.entites(c)] == [{"classe": "inconnue"}]


def test_forets_claires_regle_et_seuil():
    assert dcs.couleur_claire("#f0e68c") and not dcs.couleur_claire("#4a5a2a")
    assert dcs.couleur_claire("#c8c878", 200) and not dcs.couleur_claire("#c7c878", 200)     # min(R, G) >= S
    assert not dcs.couleur_claire("#fffff0", 200)                                         # B < G - 40 : pas jaune
    assert dcs.couleur_claire("#ffe997", 200) and not dcs.couleur_claire("#ffe997", 256)
    assert not dcs.couleur_claire("pas une couleur") and not dcs.couleur_claire(None)


def test_un_nom_par_agglomeration_les_regles():
    a = [("a", box(0, 0, 100, 100)), ("b", box(200, 0, 300, 100))]
    noms = [("Grand Hotel", 10, 10), ("Zeta Mosque", 20, 20), ("12 rue", 30, 30), ("Long Nom Admis", 50, 50),
            ("Court", 90, 90), ("Autre", 40, 60),                      # « Court » et « Autre » : 5 lettres, le plus proche du barycentre
            ("Dehors", 500, 500), ("Port Said", 250, 50), ("Centre", 260, 60), ("Bridgeton", 270, 70)]
    r = dcs.noms_par_agglomeration(a, noms)
    assert r["a"][0] == "Autre" and r["a"][3] == 6                     # (50, 50) est le barycentre : « Autre » (40, 60) est plus proche que « Court »
    assert r["b"][0] == "Bridgeton"                                    # « Port Said » et « Centre » : mots exclus (mots entiers)
    assert dcs.nom_retenu("Bridgeton") and not dcs.nom_retenu("PORT Said") and not dcs.nom_retenu("9 Avenue")
    assert dcs.noms_par_agglomeration([("c", box(0, 0, 1, 1))], [("Mosque", 0.5, 0.5)]) == {}


@pytest.mark.parametrize("quoi,message", [
    ("contrat", "`contrat` vaut 'couches-dcs-v0', 'couches-dcs-v1.3' ou 'couches-dcs-v1.4' ou 'couches-dcs-v1.5' est attendu"),
    ("sha", r"routes\.geojson\.gz : sha256 différent"),
    ("octets", r"rail\.geojson\.gz : \d+ octets"),
    ("de_trop", r"surplus\.txt : fichier que MANIFESTE\.json ne nomme pas"),
    ("absent", r"noms\.csv : fichier absent"),
    ("elements", r"routes\.geojson\.gz : 2 éléments lus, 3 au manifeste"),
    ("aerodrome", r"l'aérodrome 'Piste Nord' n'a pas de ligne dans aerodromes\.csv"),
    ("ville_absente", "ville de contrôle absente : Atlantide"),
    ("ville_loin", "à moins d'1 km de la ville de contrôle : Nowhere"),
    ("mauvais_type", r"`type` 'etang'"),
])
def test_refus_de_l_edition(tmp_path, magasin, quoi, message):
    d = ecrire_edition(str(tmp_path / "ed"), contrat="couches-dcs-v0" if quoi == "contrat" else dcs.CONTRAT)
    villes = ("Alphaville",)
    m = json.load(open(os.path.join(d, dcs.NOM_MANIFESTE)))

    def ecrire_m():
        json.dump(m, open(os.path.join(d, dcs.NOM_MANIFESTE), "w"))
    if quoi == "sha":
        open(os.path.join(d, "routes.geojson.gz"), "ab").write(b"x")
        for e in m["fichiers"]:
            if e["nom"] == "routes.geojson.gz":
                e["octets"] += 1
        ecrire_m()
    elif quoi == "octets":
        next(e for e in m["fichiers"] if e["nom"] == "rail.geojson.gz")["octets"] += 1
        ecrire_m()
    elif quoi == "de_trop":
        open(os.path.join(d, "surplus.txt"), "w").write("x")
    elif quoi == "absent":
        os.remove(os.path.join(d, "noms.csv"))
    elif quoi == "elements":
        next(e for e in m["fichiers"] if e["nom"] == "routes.geojson.gz")["elements"] = 3
        ecrire_m()
    elif quoi == "aerodrome":
        open(os.path.join(d, "aerodromes.csv"), "w").write("nom,oaci,lat,lon,type\nAutre,,35.4,36.0,aerodrome\n")
        for e in m["fichiers"]:
            if e["nom"] == "aerodromes.csv":
                b = open(os.path.join(d, "aerodromes.csv"), "rb").read()
                e["octets"], e["sha256"] = len(b), hashlib.sha256(b).hexdigest()
        ecrire_m()
    elif quoi == "ville_absente":
        villes = ("Alphaville", "Atlantide")
    elif quoi == "ville_loin":
        villes = ("Alphaville", "Nowhere")
    elif quoi == "mauvais_type":
        ed = donnees()["eau.geojson.gz"]
        ed[1]["properties"]["type"] = "etang"
        d = ecrire_edition(str(tmp_path / "ed2"), **{"eau.geojson.gz": ed})
    with pytest.raises(dcs.DcsErreur, match=message):
        lire(d, magasin, villes=villes)


def test_la_ville_de_controle_a_moins_d_un_km_d_une_agglomeration_passe(tmp_path, magasin):
    # « Nowhere » est à 3 km d'une agglomération : refus ; à 0,5 km : accepté
    d = ecrire_edition(str(tmp_path / "ed"), noms=NOMS + [("Prochedici", 36.0285, 35.452)])
    lire(d, magasin, villes=("Prochedici",))             # 0,0005° de l'agglomération « b » (36,028)


def test_archive_a_la_racine_ou_dans_un_dossier_et_refus(tmp_path):
    d = ecrire_edition(str(tmp_path / "ed"))
    for dedans in (False, True):
        sortie = tmp_path / ("x%d" % dedans)
        sortie.mkdir()
        dcs.extraire(zipper(d, str(tmp_path / ("e%d.zip" % dedans)), dedans), str(sortie))
        assert sorted(os.listdir(sortie)) == sorted(os.listdir(d))
    for noms, message in ((["../evil"], "refusé"), (["/abs"], "refusé"), (["a/b/c"], "racine ou dans un seul dossier"),
                          (["a/x", "b/y"], "racine ou dans un seul dossier"), (["x", "d/y"], "racine ou dans un seul dossier")):
        z = str(tmp_path / "mauvais.zip")
        with zipfile.ZipFile(z, "w") as h:
            for n in noms:
                h.writestr(n, "x")
        sortie = tmp_path / "s"
        shutil.rmtree(sortie, ignore_errors=True)
        sortie.mkdir()
        with pytest.raises(dcs.DcsErreur, match=message):
            dcs.extraire(z, str(sortie))
    with pytest.raises(dcs.DcsErreur, match="illisible"):
        open(tmp_path / "x.zip", "wb").write(b"pas un zip")
        dcs.extraire(str(tmp_path / "x.zip"), str(tmp_path))


# ---------------------------------------------------------------------- le téléchargement de l'édition
def test_telechargement_de_l_edition_sha256_controle_avant_usage(tmp_path):
    d = ecrire_edition(str(tmp_path / "ed"))
    z = zipper(d, str(tmp_path / "edition.zip"))
    brut = open(z, "rb").read()
    cache = tmp_path / "cache"
    cache.mkdir()
    vus = []

    def ouvrir(req, timeout=None):
        vus.append(req.full_url)
        return Reponse(brut)
    f = th.obtenir_edition(URL_ED, sha(z), str(cache), ouvrir=ouvrir)
    assert f == th.chemin_edition(str(cache), URL_ED, sha(z)) and open(f, "rb").read() == brut and vus == [URL_ED]
    # au bon sha256 dans le cache : jamais retéléchargé
    assert th.obtenir_edition(URL_ED, sha(z), str(cache), ouvrir=lambda *a, **k: 1 / 0) == f
    # au mauvais sha256 : refusée, et ni `.part` ni fichier
    c2 = tmp_path / "cache2"
    c2.mkdir()
    with pytest.raises(TheatreErreur, match="refusée"):
        th.obtenir_edition(URL_ED, "0" * 64, str(c2), ouvrir=ouvrir)
    assert os.listdir(c2 / "dcs") == []


# ---------------------------------------------------------------------- le relief du jeu
def test_relief_json_controle(tmp_path):
    r = tmp_path / "r"
    ecrire_relief(str(r))
    assert reliefdcs.lire_relief_json(str(r))["format"] == reliefdcs.FORMAT
    j = json.load(open(r / "relief.json"))
    for changement in ({"format": "autre"}, {"maxNativeZoom": 10}, {"tileSize": 512}):
        json.dump(dict(j, **changement), open(r / "relief.json", "w"))
        with pytest.raises(reliefdcs.ReliefErreur):
            reliefdcs.lire_relief_json(str(r))
    j["layers"]["elevation"]["step_m"] = 1
    json.dump(j, open(r / "relief.json", "w"))
    with pytest.raises(reliefdcs.ReliefErreur, match="Terrain-RGB"):
        reliefdcs.lire_relief_json(str(r))


def test_source_du_relief_du_jeu_bilineaire_et_hors_terrain(tmp_path):
    r = tmp_path / "r"
    ecrire_relief(str(r))
    src = reliefdcs.SourceReliefDcs(str(r))
    g = terrain.Grille(em_merc().bounds, marge_blocs=0)
    xs = -merc.DEMI_MONDE + (g.ix0 + np.arange(g.larg) + 0.5) * g.px
    lon, _ = merc.merc_vers_lonlat(xs, np.zeros_like(xs))
    milieu = src.lignes(g, g.haut // 2, g.haut // 2 + 1)[0]
    haut = src.lignes(g, 0, 1)[0]
    assert milieu.dtype == np.float32 and milieu.shape == (g.larg,)
    # un plan incliné vers l'est, 0 m à l'ouest de 35,985° E : bilinéaire (pixel natif de 76 m, soit ~ 12 m de rampe)
    est = (lon > 36.0) & (lon < 36.025)
    assert est.any() and not np.isnan(milieu[est]).any()
    assert np.abs(milieu[est] - np.clip((lon[est] - 35.985) * 40000.0, 0, 1500)).max() < 12.0
    # la rangée du haut est au nord de 35,445° N : le carré transparent est hors terrain (NaN), pas la partie ouest
    assert np.isnan(haut[lon > 36.02]).all() and not np.isnan(milieu[(lon > 36.0) & (lon < 36.03)]).any()
    src.fermer()


def test_mer_de_l_edition_rasterisee_sur_la_grille():
    g = terrain.Grille(em_merc().bounds, marge_blocs=0)
    x0, y0 = merc.lonlat_vers_merc(LON0 - 0.05, LAT0 - 0.05)
    x1, y1 = merc.lonlat_vers_merc(36.0, LAT1 + 0.05)
    f = reliefdcs.mer_par_bandes([box(float(x0), float(y0), float(x1), float(y1))], g)
    m = f(0, g.haut)
    xs = -merc.DEMI_MONDE + (g.ix0 + np.arange(g.larg) + 0.5) * g.px
    lon, _ = merc.merc_vers_lonlat(xs, np.zeros_like(xs))
    ligne_ = m[g.haut // 2]
    assert set(np.unique(m)) <= {0.0, 1.0}
    assert ligne_[lon < 35.99].min() == 1.0 and ligne_[lon > 36.005].max() == 0.0
    assert not reliefdcs.mer_par_bandes([], g)(0, 4).any()


# ---------------------------------------------------------------------- la fabrication complète
def lonlat_tuile(z, x, y, cx, cy):
    xmin, ymin, xmax, ymax = merc.bornes_tuile(z, x, y)
    t = xmax - xmin
    lo, la = merc.merc_vers_lonlat(xmin + cx / merc.ETENDUE_MVT * t, ymax - cy / merc.ETENDUE_MVT * t)
    return float(lo), float(la)


def points_et_coords(feat, z, x, y):
    g = feat["geometry"]
    types = {"Point": lambda c: [c], "LineString": lambda c: c, "MultiLineString": lambda c: [p for l in c for p in l],
             "Polygon": lambda c: [p for r in c for p in r], "MultiPolygon": lambda c: [p for q in c for r in q for p in r]}
    return [lonlat_tuile(z, x, y, cx, cy) for cx, cy in types[g["type"]](g["coordinates"])]


@pytest.fixture(scope="module")
def fabrication(jeu, tmp_path_factory):
    """Une fabrication complète (la seule du fichier) : édition servie par un `ouvrir` local, relief du jeu synthétique, OSM
    du jeu minuscule pour les seules frontières ; aucun accès réseau, aucune dalle, MerParBandes interdite."""
    tmp = tmp_path_factory.mktemp("dcs")
    ed = ecrire_edition(str(tmp / "ed"))
    z = zipper(ed, str(tmp / "edition.zip"))
    relief = str(tmp / "relief")
    ecrire_relief(relief)
    for d in ("cache", "travail", "sortie_parent"):
        (tmp / d).mkdir()
    (tmp / "cache" / "osm").mkdir()
    shutil.copy(jeu["osm"], th.chemin_osm(str(tmp / "cache"), URL_OSM))
    em = lire_emprise(jeu["emprise"])
    desc = th.Descripteur("mini-dcs", "zones/e.geojson", jeu["emprise"], [URL_OSM], 8, em, None,
                          {"edition": {"url": URL_ED, "sha256": sha(z)}, "relief_sha256": sha(os.path.join(relief, "relief.json")),
                           "villes_controle": ["Alphaville", "Betaton"]})       # construit à la main : la borne de 10 villes est celle du code
    brut = open(z, "rb").read()

    def interdit(*a, **k):
        raise AssertionError("ni dalle Copernicus ni mer par seuil pour un théâtre dessiné depuis DCS World")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(th, "charger_descripteur", lambda nom, racine=None: desc)
        mp.setattr(th, "preparer_dalles", interdit)
        mp.setattr(terrain, "MerParBandes", interdit)
        mp.setattr(terrain, "SourceDEM", interdit)
        sortie = str(tmp / "sortie_parent" / "sortie")
        res = th.theatre("mini-dcs", sortie, str(tmp / "travail"), str(tmp / "cache"), environ={"FABRIQUE_COMMIT": COMMIT},
                         journal=lambda *a: None, progres=Progres(ecrire=lambda l: None, intervalle=60),
                         ouvrir=lambda req, timeout=None: Reponse(brut), relief_dcs=relief)
    return {"sortie": sortie, "tmp": tmp, "res": res, "relief": relief, "desc": desc, "zip": z}


def tuiles(fab):
    return {(z, x, y): mapbox_vector_tile.decode(d, default_options={"y_coord_down": True})
            for z, x, y, d in lire_tuiles(os.path.join(fab["sortie"], "fond.pmtiles"))}


def test_la_fabrication_passe_verifier_et_laisse_le_travail_vide(fabrication):
    ok, res = controles(fabrication["sortie"], journal=lambda *a: None)
    assert ok, res["echecs"]
    assert os.listdir(fabrication["tmp"] / "travail") == []
    assert not os.path.exists(fabrication["tmp"] / "cache" / "relief"), "aucune dalle Copernicus"
    assert res["villes"] == 1 and res["bourgs"] == 1


def test_les_treize_couches_la_mer_de_l_edition_et_aucun_lien(fabrication):
    couches, routes, mer = set(), [], 0
    for t in tuiles(fabrication).values():
        for nom, c in t.items():
            couches.add(nom)
            if nom == "routes":
                routes += [f["properties"] for f in c["features"]]
            if nom == "mer":
                mer += len(c["features"])
    assert set(COUCHES) <= couches
    assert routes and all(p == {"classe": "inconnue"} for p in routes), "ni `lien`, ni classe d'OpenStreetMap"
    assert mer > 0


def test_la_mer_vient_de_l_edition(fabrication):
    """À l'ouest de 35,985° E la mer ; à l'est, la terre : la côte (`rang` 0) est à la limite du polygone de l'édition."""
    cote = []
    for (z, x, y), t in tuiles(fabrication).items():
        if z == 14 and "rivage" in t:
            for f in t["rivage"]["features"]:
                if f["properties"]["rang"] == 0:
                    cote += [lo for lo, _ in points_et_coords(f, z, x, y)]
    assert cote and abs(float(np.median(cote)) - 35.985) < 0.003


def test_une_foret_claire_est_ecartee_et_les_arbres_restent_dans_l_autre(fabrication):
    arbres = []
    for (z, x, y), t in tuiles(fabrication).items():
        if z == 14 and "forets" in t:
            for f in t["forets"]["features"]:
                arbres += points_et_coords(f, z, x, y)
    assert arbres
    for lo, la in arbres:
        assert not (36.0 <= lo <= 36.02 and 35.425 <= la <= 35.44), "arbre dans la forêt claire"
        assert 36.0 <= lo <= 36.025 and 35.445 <= la <= 35.458, "arbre hors de la forêt foncée"


def test_un_seul_nom_par_agglomeration_le_plus_court_sans_la_mosquee(fabrication):
    noms = {}
    for t in tuiles(fabrication).values():
        for f in t.get("lieux", {}).get("features", []):
            noms[f["properties"]["nom"]] = f["properties"]["place"]
    assert noms == {"Alphaville": "city", "Betaton": "town"}
    m = json.load(open(os.path.join(fabrication["sortie"], "manifeste.json")))
    assert m["noms"]["city"]["ecrits"] == [["a1", "Alphaville"]] and m["noms"]["town"]["ecrits"] == [["a2", "Betaton"]]


def test_la_piste_est_un_polygone(fabrication):
    types = set()
    for t in tuiles(fabrication).values():
        for f in t.get("pistes", {}).get("features", []):
            types.add(f["geometry"]["type"])
    assert types and types <= {"Polygon", "MultiPolygon"}


def test_la_voie_osm_ne_donne_que_les_frontieres(fabrication):
    noms, front = set(), 0
    for t in tuiles(fabrication).values():
        for f in t.get("lieux", {}).get("features", []):
            noms.add(f["properties"]["nom"])
        front += len(t.get("frontieres", {}).get("features", []))
    assert front > 0 and not ({"Ville", "Bourg", "Latakia"} & noms)


def test_ni_ombrage_ni_courbe_sur_la_partie_transparente(fabrication):
    """Le coin nord-est de l'emprise (lon > 36,015 et lat > 35,445) est hors terrain : alpha 0 au relief, aucune courbe."""
    lon_h, lat_h = Y_HORS
    marge = 0.004                                                      # quelques pixels du zoom 12, et plus
    n_courbes = 0
    for (z, x, y), t in tuiles(fabrication).items():
        if z < 11 or "courbes" not in t:
            continue
        for f in t["courbes"]["features"]:
            n_courbes += 1
            for lo, la in points_et_coords(f, z, x, y):
                assert not (lo > lon_h + marge and la > lat_h + marge), "courbe sur du hors terrain"
    assert n_courbes > 0, "le relief rend des courbes ailleurs"
    vu_alpha0 = vu_ink = 0
    for z, x, y, data in lire_tuiles(os.path.join(fabrication["sortie"], "relief.pmtiles")):
        if z != 12:
            continue
        a = np.array(Image.open(io.BytesIO(data)).convert("RGBA"))[..., 3]
        xmin, ymin, xmax, ymax = merc.bornes_tuile(12, x, y)
        cx = xmin + (np.arange(a.shape[1]) + 0.5) * (xmax - xmin) / a.shape[1]
        cy = ymax - (np.arange(a.shape[0]) + 0.5) * (ymax - ymin) / a.shape[0]
        lon, _ = merc.merc_vers_lonlat(cx, np.zeros_like(cx))
        _, lat = merc.merc_vers_lonlat(np.zeros_like(cy), cy)
        dedans = (lat[:, None] > lat_h + marge) & (lon[None, :] > lon_h + marge) & (lon[None, :] < LON1) & (lat[:, None] < LAT1)
        vu_alpha0 += int(dedans.sum())
        assert (a[dedans] == 0).all(), "de l'encre sur du hors terrain"
        loin = (lat[:, None] < lat_h - marge) & (lon[None, :] > 36.0) & (lon[None, :] < LON1) & (lat[:, None] > LAT0)
        vu_ink += int((a[loin] > 0).sum())
    assert vu_alpha0 > 0 and vu_ink > 0, "l'encre existe sur le terrain, pas sur le hors terrain"


def test_licence_et_attributions_du_jeu(fabrication):
    s = fabrication["sortie"]
    texte = open(os.path.join(s, "LICENCE.txt"), encoding="utf-8").read()
    assert texte.split("\n\n")[0] == (
        "Map data (roads, railways, rivers, built-up areas, water, forests, runways, place names) and relief from DCS World, "
        "© Eagle Dynamics SA. Non-commercial use only.\n"
        "Borders: map data © OpenStreetMap contributors, available under the Open Database License (ODbL) v1.0, "
        "https://www.openstreetmap.org/copyright.")
    assert "Copernicus" not in texte and "Produced Work" not in texte
    for t in ("clair", "sombre"):
        st = json.load(open(os.path.join(s, "style-%s.json" % t)))
        assert st["sources"]["fond"]["attribution"] == "© DCS World, Eagle Dynamics SA · © OpenStreetMap contributors"


def test_manifeste_de_l_edition(fabrication):
    m = json.load(open(os.path.join(fabrication["sortie"], "manifeste.json")))
    assert m["entrees"]["relief"] == [] and m["entrees"]["theatre"] == "mini-dcs"
    d = m["entrees"]["dcs"]
    assert d["edition"] == {"adresse": URL_ED, "sha256": sha(fabrication["zip"]), "nom": "essai-synthetique"}
    assert d["relief_sha256"] == sha(os.path.join(fabrication["relief"], "relief.json"))
    assert d["seuil_foret_claire"] == dcs.SEUIL_FORET_CLAIRE == 200 and d["forets_claires_ecartees"] == 1
    assert d["coupes_a_l_emprise"]["eau.geojson.gz"] == 1 and d["coupes_a_l_emprise"]["agglomerations.geojson.gz"] == 1
    assert d["coupes_a_l_emprise"]["routes.geojson.gz"] == 2 and d["hors_emprise"]["routes.geojson.gz"] == 1
    assert str(fabrication["tmp"]) not in json.dumps(m), "jamais un chemin du cache ni du travail au manifeste"


# ---------------------------------------------------------------------- les refus de `theatre`
@pytest.fixture
def refus(tmp_path, jeu):
    for d in ("cache", "travail", "parent"):
        (tmp_path / d).mkdir()
    ed = ecrire_edition(str(tmp_path / "ed"))
    z = zipper(ed, str(tmp_path / "edition.zip"))
    relief = str(tmp_path / "relief")
    ecrire_relief(relief)
    desc = th.Descripteur("mini-dcs", "zones/e.geojson", jeu["emprise"], [URL_OSM], 8, lire_emprise(jeu["emprise"]), None,
                          {"edition": {"url": URL_ED, "sha256": sha(z)}, "relief_sha256": sha(os.path.join(relief, "relief.json")),
                           "villes_controle": ["Alphaville"]})
    (tmp_path / "cache" / "osm").mkdir()
    shutil.copy(jeu["osm"], th.chemin_osm(str(tmp_path / "cache"), URL_OSM))
    return {"tmp": tmp_path, "desc": desc, "relief": relief, "zip": z}


def lancer(r, monkeypatch, desc=None, **kw):
    monkeypatch.setattr(th, "charger_descripteur", lambda nom, racine=None: desc or r["desc"])
    t = r["tmp"]
    return th.theatre("mini-dcs", str(t / "parent" / "sortie"), str(t / "travail"), str(t / "cache"),
                      environ={"FABRIQUE_COMMIT": COMMIT}, journal=lambda *a: None,
                      progres=Progres(ecrire=lambda l: None, intervalle=60),
                      ouvrir=lambda req, timeout=None: Reponse(open(r["zip"], "rb").read()), **kw)


def photo(d):
    return sorted(os.path.join(a, n) for a, ds, fs in os.walk(d) for n in ds + fs)


def test_relief_dcs_obligatoire_si_dcs_et_refuse_sinon(refus, monkeypatch):
    avant = photo(refus["tmp"])
    with pytest.raises(TheatreErreur, match="--relief-dcs est obligatoire"):
        lancer(refus, monkeypatch)
    sans = th.Descripteur("mini-dcs", "zones/e.geojson", refus["desc"].emprise, [URL_OSM], 8, refus["desc"].em_wgs)
    with pytest.raises(TheatreErreur, match="--relief-dcs est refusée"):
        lancer(refus, monkeypatch, desc=sans, relief_dcs=refus["relief"])
    assert photo(refus["tmp"]) == avant, "rien ne s'écrit avant un refus"


def test_relief_json_au_mauvais_sha256_refuse_avant_ecriture(refus, monkeypatch):
    j = json.load(open(os.path.join(refus["relief"], "relief.json")))
    j["edition"] = "autre"
    json.dump(j, open(os.path.join(refus["relief"], "relief.json"), "w"))
    avant = photo(refus["tmp"])
    with pytest.raises(TheatreErreur, match="sha256 de relief.json"):
        lancer(refus, monkeypatch, relief_dcs=refus["relief"])
    assert photo(refus["tmp"]) == avant


def test_edition_au_mauvais_sha256_refusee(refus, monkeypatch):
    d = refus["desc"]
    mauvais = th.Descripteur(d.nom, d.emprise_relative, d.emprise, d.osm, d.bloc_zoom, d.em_wgs, None,
                             dict(d.dcs, edition={"url": URL_ED, "sha256": "0" * 64}))
    with pytest.raises(TheatreErreur, match="refusée"):
        lancer(refus, monkeypatch, desc=mauvais, relief_dcs=refus["relief"])
    assert os.listdir(refus["tmp"] / "travail") == [] and os.listdir(refus["tmp"] / "cache" / "dcs") == []
    assert not os.path.exists(refus["tmp"] / "parent" / "sortie")


def test_les_noms_du_descripteur_arrivent_a_la_lecture(refus, monkeypatch):
    d = refus["desc"]
    mauvais = th.Descripteur(d.nom, d.emprise_relative, d.emprise, d.osm, d.bloc_zoom, d.em_wgs, None,
                             dict(d.dcs, noms={"villes": ["Atlantide"], "bourgs": "tous"}))
    with pytest.raises(TheatreErreur, match="nom absent : `noms.villes` : Atlantide"):
        lancer(refus, monkeypatch, desc=mauvais, relief_dcs=refus["relief"])
    assert os.listdir(refus["tmp"] / "travail") == []
    assert not os.path.exists(refus["tmp"] / "parent" / "sortie")


def test_ville_de_controle_absente_refusee_et_rien_ne_reste(refus, monkeypatch):
    d = refus["desc"]
    mauvais = th.Descripteur(d.nom, d.emprise_relative, d.emprise, d.osm, d.bloc_zoom, d.em_wgs, None,
                             dict(d.dcs, villes_controle=["Alphaville", "Atlantide"]))
    with pytest.raises(TheatreErreur, match="ville de contrôle absente : Atlantide"):
        lancer(refus, monkeypatch, desc=mauvais, relief_dcs=refus["relief"])
    assert os.listdir(refus["tmp"] / "travail") == []
    assert not os.path.exists(refus["tmp"] / "parent" / "sortie")


def test_licence_pour_un_theatre_osm_inchangee():
    assert licence.paragraphes([{"source": "glo30"}])[0] == licence.OSM_LONG
    assert licence.attributions_courtes([{"source": "glo30"}]) == {"fond": licence.OSM_COURT, "relief": licence.GLO30_COURT}
    assert licence.paragraphes([], dcs=True) == [licence.DCS_LONG, licence.POLICES, licence.CODE, licence.CODE_DETENTEUR]
    assert licence.texte([], dcs=True).endswith(licence.CODE_DETENTEUR + "\n")


# ---------------------------------------------------------------------- les deux contrats, les frontières, une couche vide
def au_manifeste(dossier, nom, elements, compte=None):
    """Écrit un fichier de plus dans l'édition et l'ajoute à son manifeste."""
    chemin = os.path.join(dossier, nom)
    ecrire_geojson(chemin, elements)
    p = os.path.join(dossier, dcs.NOM_MANIFESTE)
    m = json.load(open(p))
    m["fichiers"].append({"nom": nom, "octets": os.path.getsize(chemin), "sha256": sha(chemin),
                          "elements": len(elements) if compte is None else compte})
    json.dump(m, open(p, "w"))


@pytest.mark.parametrize("contrat", ["couches-dcs-v1.3", "couches-dcs-v1.4"])
def test_les_deux_contrats(tmp_path, magasin, contrat):
    assert lire(ecrire_edition(str(tmp_path / "ed"), contrat=contrat), magasin).manifeste["contrat"] == contrat


def test_un_contrat_inconnu_est_refuse_et_les_trois_sont_cites(tmp_path, magasin):
    d = ecrire_edition(str(tmp_path / "ed"), contrat="couches-dcs-v1.6")
    with pytest.raises(dcs.DcsErreur, match=r"couches-dcs-v1\.3.*couches-dcs-v1\.4.*couches-dcs-v1\.5"):
        lire(d, magasin)


def test_frontieres_de_l_edition_controlees_comptees_jamais_dessinees(tmp_path, magasin):
    d = ecrire_edition(str(tmp_path / "ed"), contrat="couches-dcs-v1.4")
    au_manifeste(d, dcs.FRONTIERES, [feature(i, {}, ligne([[35.98, 35.41], [36.01, 35.42 + i / 1000]])) for i in range(3)])
    ed = lire(d, magasin)
    assert ed.elements[dcs.FRONTIERES] == 3 and magasin.compte("frontieres") == 0
    assert dcs.FRONTIERES not in ed.coupes and dcs.FRONTIERES not in ed.ecartes


def test_sans_frontieres_rien_de_plus(tmp_path, magasin):
    ed = lire(ecrire_edition(str(tmp_path / "ed")), magasin)
    assert set(ed.elements) == set(dcs.FICHIERS)


@pytest.mark.parametrize("elements,compte,message", [
    ([feature(1, {}, ligne([[35.98, 35.41], [36.01, 35.42]]))], 2, r"frontieres\.geojson\.gz : 1 éléments lus, 2 au manifeste"),
    ([feature(1, {}, poly(rect(35.98, 35.41, 36.0, 35.42)))], None, "une géométrie LineString est attendue"),
    ([feature(1, {}, ligne([[35.98, 35.41]]))], None, "coordonnées inutilisables"),
])
def test_frontieres_refusees(tmp_path, magasin, elements, compte, message):
    d = ecrire_edition(str(tmp_path / "ed"))
    au_manifeste(d, dcs.FRONTIERES, elements, compte)
    with pytest.raises(dcs.DcsErreur, match=message):
        lire(d, magasin)


def test_une_couche_vide(tmp_path, magasin):
    ed = lire(ecrire_edition(str(tmp_path / "ed"), **{"cours_eau.geojson.gz": []}), magasin)
    assert ed.elements["cours_eau.geojson.gz"] == 0 and magasin.compte("cours_eau") == 0 and magasin.compte("routes") == 1


# ---------------------------------------------------------------------- la règle des noms (`dcs.noms`)
def une_regle(**plus):
    d = {"villes": ["TBILISI"], "bourgs": "capitales", "exclus": ["ZAGES"]}
    d.update(plus)
    return d


def test_descripteur_noms_accepte():
    for regle in (une_regle(), {"villes": ["A"], "bourgs": "tous"}, une_regle(exclus=[])):
        assert valider_dcs(une_cle_dcs(noms=regle))["noms"] == regle


@pytest.mark.parametrize("regle,message", [
    ([], r"`dcs\.noms` doit être un objet"),
    (une_regle(plus=1), "clé inconnue : plus"),
    ({"bourgs": "tous"}, "clé manquante : villes"),
    ({"villes": ["A"]}, "clé manquante : bourgs"),
    (une_regle(villes=[]), r"dcs\.noms\.villes"),
    (une_regle(villes="TBILISI"), r"dcs\.noms\.villes"),
    (une_regle(villes=["A", "A"]), r"dcs\.noms\.villes"),
    (une_regle(villes=["A", " "]), r"dcs\.noms\.villes"),
    (une_regle(bourgs="aucun"), r"dcs\.noms\.bourgs"),
    (une_regle(exclus="ZAGES"), r"dcs\.noms\.exclus"),
    (une_regle(exclus=["A", "A"]), r"dcs\.noms\.exclus"),
    (une_regle(exclus=[1]), r"dcs\.noms\.exclus"),
    (une_regle(exclus=["TBILISI"]), "porte des noms de `dcs.noms.villes` : TBILISI"),
])
def test_descripteur_noms_refuse(regle, message):
    with pytest.raises(TheatreErreur, match=message):
        valider_dcs(une_cle_dcs(noms=regle))


# (nom, lon, lat) ; 0,001° de longitude vaut environ 90 m
NOMS_REGLE = [
    ("NAL'CHIK", 35.974, 35.406), ("UST'-LABINSK", 35.979, 35.408), ("Ab", 35.977, 35.407),     # agglomération 1
    ("Petit", 35.994, 35.406), ("VOISIN", 36.0013, 35.406),                  # 300 m à l'est de l'agglomération 2
    ("Kappa", 36.012, 35.406), ("Exc", 36.013, 35.407), ("Hotel Z", 36.011, 35.405),           # agglomération 3
    ("SLAVYANSK-NA-KUBANI", 35.975, 35.45),                                  # une ville hors de toute agglomération
    ("ZAGES", 35.99, 35.45), ("PORT SEC", 36.00, 35.45), ("XY", 36.01, 35.45),
    ("DEUX", 35.99, 35.43), ("DEUX", 36.02, 35.43),
    ("DEHORS", 36.20, 35.43),
]
AGGLOS_REGLE = [feature(1, {}, poly(rect(35.972, 35.402, 35.982, 35.412))),
                feature(2, {}, poly(rect(35.990, 35.402, 35.998, 35.412))),
                feature(3, {}, poly(rect(36.010, 35.402, 36.015, 35.412)))]


def lire_regle(tmp_path, magasin, bourgs, villes=("SLAVYANSK-NA-KUBANI",), exclus=("ZAGES", "Exc"), noms=NOMS_REGLE,
               agglos=AGGLOS_REGLE, **kw):
    d = ecrire_edition(str(tmp_path / "ed"), noms=noms, **{"agglomerations.geojson.gz": agglos})
    regle = {"villes": list(villes), "bourgs": bourgs, "exclus": list(exclus)}
    return lire(d, magasin, villes=(noms[0][0],), regle_noms=regle, **kw)


def ecrits(ed, classe):
    return sorted(n for _, n in ed.noms[classe]["ecrits"])


def test_noms_regle_capitales(tmp_path, magasin):
    ed = lire_regle(tmp_path, magasin, "capitales")
    assert ecrits(ed, "city") == ["Slavyansk-Na-Kubani"]
    # deux capitales dans l'agglomération 1 ; l'agglomération 2 a une capitale à moins de 500 m : pas de « Petit » ; la 3 garde
    # le plus court de ses noms restants ; ni exclu, ni « PORT SEC », ni « XY », ni le nom hors de l'emprise
    assert ecrits(ed, "town") == ["Deux", "Deux", "Kappa", "Nal'chik", "Ust'-Labinsk", "Voisin"]
    idents = [i for c in ("city", "town") for i, _ in ed.noms[c]["ecrits"]]
    assert len(set(idents)) == len(idents) == magasin.compte("lieux") == 7
    assert [i for i, n in ed.noms["town"]["ecrits"] if n == "Kappa"] == ["a3"]
    assert all(i.startswith("N") and i < "a" for i in idents if i != "a3")      # rangés avant les noms du repli
    points = {p["nom"]: g for _, p, g in magasin.entites("lieux")}
    x, y = merc.lonlat_vers_merc(35.974, 35.406)
    assert points["Nal'chik"].distance(box(x, y, x, y)) < 0.01


def test_noms_regle_tous(tmp_path, magasin):
    ed = lire_regle(tmp_path, magasin, "tous")
    assert ecrits(ed, "city") == ["Slavyansk-Na-Kubani"]
    assert ecrits(ed, "town") == ["Ab", "Deux", "Deux", "Kappa", "Nal'chik", "Petit", "Ust'-Labinsk", "Voisin", "Xy"]
    assert all(i.startswith("N") for i, _ in ed.noms["town"]["ecrits"])


def test_noms_regle_stable_d_une_lecture_a_l_autre(tmp_path, magasin):
    m2 = Magasin(str(tmp_path / "m2.sqlite"))
    try:
        assert lire_regle(tmp_path, magasin, "capitales").resume() == lire_regle(tmp_path, m2, "capitales").resume()
    finally:
        m2.fermer()


def test_noms_regle_le_bourg_par_agglomeration_reste_un_bourg_meme_grand(tmp_path, magasin):
    grande = [feature(1, {}, poly(rect(35.95, 35.38, 36.012, 35.47)))]
    ed = lire_regle(tmp_path, magasin, "capitales", villes=("Loin",), exclus=(), agglos=grande,
                    noms=[("Grande", 35.99, 35.43), ("Loin", 36.028, 35.405)])
    assert ecrits(ed, "town") == ["Grande"] and ecrits(ed, "city") == ["Loin"]


def test_noms_regle_un_nom_que_les_polices_ne_couvrent_pas_est_tu(tmp_path, magasin):
    ed = lire_regle(tmp_path, magasin, "tous", couvre=lambda t: "KUBANI" not in t.upper())
    assert ed.noms["city"]["ecrits"] == [] and len(ed.noms["city"]["tus"]) == 1


def test_noms_regle_un_nom_absent_de_noms_csv_refus_unique(tmp_path, magasin):
    with pytest.raises(dcs.DcsErreur, match=r"`noms\.villes` : Atlantide, Nal'chik ; `noms\.exclus` : Mu$"):
        lire_regle(tmp_path, magasin, "tous", villes=("Atlantide", "Nal'chik"), exclus=("Mu",))
    assert magasin.compte("lieux") == 0


def test_casse():
    assert [dcs.casse(n) for n in ("NAL'CHIK", "UST'-LABINSK", "SLAVYANSK-NA-KUBANI", "MINERAL'NYE VODY")] == [
        "Nal'chik", "Ust'-Labinsk", "Slavyansk-Na-Kubani", "Mineral'nye Vody"]
    assert dcs.casse("GSFG Headquarters") == "GSFG Headquarters" and dcs.casse("McDo") == "McDo"
