"""Un théâtre dessiné depuis les données de DCS World : l'édition de couches (routes, rail, cours d'eau, agglomérations,
eau, forêts, pistes, noms), contrôlée puis rangée dans le magasin comme le fait la lecture d'OpenStreetMap.

L'édition est une archive `.zip` (ses fichiers et `MANIFESTE.json` à la racine, ou dans un seul dossier). Les fichiers
`.geojson.gz` ont un élément par ligne : ils se lisent ligne à ligne, jamais d'un bloc (la mémoire ne dépend pas de la
taille d'une couche). Les coordonnées hors de l'emprise ne refusent rien : elles se coupent à l'emprise, et leur nombre
se note, par fichier, au manifeste produit.

`frontieres.geojson.gz` est facultatif : contrôlé et compté, jamais dessiné (les frontières restent celles
d'OpenStreetMap). Les noms suivent la règle de la clé `noms` du descripteur ; sans elle, un nom par agglomération.
"""
import csv
import gzip
import hashlib
import json
import math
import os
import re
import zipfile
import zlib

import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon
from shapely.strtree import STRtree
from shapely.validation import make_valid

from . import merc
from .merc import lonlat_vers_merc

CONTRAT = "couches-dcs-v1.3"
CONTRAT_V15 = "couches-dcs-v1.5"                 # deux fichiers facultatifs de plus : `FACULTATIFS`
CONTRATS = (CONTRAT, "couches-dcs-v1.4", CONTRAT_V15)         # les formats d'édition lus
NOM_MANIFESTE = "MANIFESTE.json"
ENTETE = '{"type":"FeatureCollection","features":['
PIED = "]}"

# les fichiers de l'édition : couche du magasin, genre de géométrie attendu
GEOJSON = {"routes.geojson.gz": ("routes", "LineString"), "rail.geojson.gz": ("rail", "LineString"),
           "cours_eau.geojson.gz": ("cours_eau", "LineString"), "agglomerations.geojson.gz": ("localites", "Polygon"),
           "eau.geojson.gz": ("eau", "Polygon"), "forets.geojson.gz": ("forets", "Polygon"),
           "pistes.geojson.gz": ("pistes", "Polygon")}
CSV = ("noms.csv", "aerodromes.csv")
FRONTIERES = "frontieres.geojson.gz"             # facultatif : des LineString, contrôlées, jamais dessinées
FICHIERS = tuple(GEOJSON) + CSV
# facultatifs, dans une édition `couches-dcs-v1.5` : contrôlés et comptés ; dessinés par le seul habit `tpc`
FACULTATIFS = {"lignes_electriques.geojson.gz": ("elec", "LineString"), "batiments.geojson.gz": ("batiments", "Polygon")}
PREFIXE = {"routes": "r", "rail": "f", "cours_eau": "c", "localites": "a", "eau": "e", "forets": "o", "pistes": "p",
           "elec": "l", "batiments": "b"}
HABIT_TPC = "tpc"

# Les forêts claires : un élément dont la couleur #rrggbb donne min(R, G) >= S et B < G - 40 est écarté. S est un
# paramètre de la fabrique, une valeur pour tous les théâtres.
SEUIL_FORET_CLAIRE = 200
ECART_BLEU = 40
SEUIL_VILLE_KM2 = 30.0                  # une agglomération de cette surface au sol ou plus donne une `city`, sinon une `town`
DISTANCE_CONTROLE_M = 1000.0            # une ville de contrôle tombe dans une agglomération ou à moins de cette distance
VILLES_CONTROLE_MIN = 10
BOURGS = ("capitales", "tous")          # les valeurs de `noms.bourgs`
# règle `capitales` : une agglomération qui a une ville ou un nom en capitales à moins de cette distance n'en reçoit pas d'autre
DISTANCE_NOM_PROCHE_M = 500.0
LONGUEUR_MAX_SIGLE = 2                  # règle `capitales` : un nom en capitales de cette longueur ou moins n'est pas un bourg
# un mot, pour la casse : l'apostrophe ne le coupe pas
_MOT_CASSE = re.compile(r"[^\W_]+(?:['\u2019][^\W_]*)*", re.UNICODE)
# un nom qui contient l'un de ces mots (mot entier, sans tenir compte de la casse) n'est pas le nom d'une agglomération
MOTS_EXCLUS = ("mosque church hotel hospital ministry monastery citadel building hall mall galleria park sheraton hilton "
               "cyta center centre stadium university school factory station port airport base tower bridge cathedral "
               "palace market square optimum merkez").split()
_MOT = re.compile(r"\w+", re.UNICODE)
_COULEUR = re.compile(r"^#([0-9a-fA-F]{2})([0-9a-fA-F]{2})([0-9a-fA-F]{2})$")


class DcsErreur(RuntimeError):
    pass


# ---------------------------------------------------------------------- l'archive
def sha256_fichier(chemin):
    h = hashlib.sha256()
    with open(chemin, "rb") as f:
        for bloc in iter(lambda: f.read(1 << 20), b""):
            h.update(bloc)
    return h.hexdigest()


def extraire(archive, dossier):
    """Extrait l'archive dans `dossier` (qui existe) : les fichiers à plat. L'archive porte ses fichiers à sa racine ou
    dans un seul dossier ; un nom absolu, un `..`, un lien, deux fichiers de même nom : refus."""
    try:
        z = zipfile.ZipFile(archive)
    except (zipfile.BadZipFile, OSError) as e:
        raise DcsErreur("édition : l'archive est illisible (%s)" % e)
    with z:
        membres = [i for i in z.infolist() if not i.is_dir()]
        if not membres:
            raise DcsErreur("édition : l'archive est vide")
        parties = []
        for i in membres:
            nom = i.filename
            p = nom.split("/")
            if nom.startswith("/") or "\\" in nom or ".." in p or "" in p or ((i.external_attr >> 16) & 0o170000) == 0o120000:
                raise DcsErreur("édition : nom refusé dans l'archive : %r" % (nom,))
            parties.append(p)
        if len({len(p) for p in parties}) != 1 or len(parties[0]) > 2 or (len(parties[0]) == 2 and len({p[0] for p in parties}) != 1):
            raise DcsErreur("édition : l'archive porte ses fichiers à sa racine ou dans un seul dossier, rien d'autre")
        vus = set()
        for i, p in zip(membres, parties):
            if p[-1] in vus:
                raise DcsErreur("édition : fichier en double dans l'archive : %s" % p[-1])
            vus.add(p[-1])
            with z.open(i) as src, open(os.path.join(dossier, p[-1]), "wb") as dst:
                for bloc in iter(lambda: src.read(1 << 20), b""):
                    dst.write(bloc)
    return dossier


def charger_manifeste(dossier):
    chemin = os.path.join(dossier, NOM_MANIFESTE)
    if not os.path.isfile(chemin):
        raise DcsErreur("édition : %s absent" % NOM_MANIFESTE)
    try:
        with open(chemin, encoding="utf-8") as f:
            m = json.load(f)
    except (OSError, ValueError) as e:
        raise DcsErreur("édition : %s illisible (%s)" % (NOM_MANIFESTE, e))
    if not isinstance(m, dict):
        raise DcsErreur("édition : %s doit être un objet JSON" % NOM_MANIFESTE)
    if m.get("contrat") not in CONTRATS:
        raise DcsErreur("édition : %s : `contrat` vaut %r, %s est attendu"
                        % (NOM_MANIFESTE, m.get("contrat"), " ou ".join(repr(c) for c in CONTRATS)))
    if not isinstance(m.get("edition"), str) or not m["edition"].strip():
        raise DcsErreur("édition : %s : `edition` (le nom de l'édition) est absent" % NOM_MANIFESTE)
    if not isinstance(m.get("fichiers"), list):
        raise DcsErreur("édition : %s : `fichiers` doit être une liste" % NOM_MANIFESTE)
    return m


def controler_fichiers(dossier, m):
    """Chaque fichier de `fichiers` existe, avec ses octets et son sha256 ; aucun autre fichier dans l'édition ; les neuf
    fichiers de l'édition y sont tous. Rend {nom: elements}."""
    attendus = {}
    for e in m["fichiers"]:
        if not isinstance(e, dict) or not isinstance(e.get("nom"), str):
            raise DcsErreur("édition : %s : une entrée de `fichiers` n'a pas de `nom`" % NOM_MANIFESTE)
        if e["nom"] in attendus:
            raise DcsErreur("édition : %s : `fichiers` nomme deux fois %s" % (NOM_MANIFESTE, e["nom"]))
        attendus[e["nom"]] = e
    for nom in FICHIERS:
        if nom not in attendus:
            raise DcsErreur("édition : %s : absent de `fichiers` de %s" % (nom, NOM_MANIFESTE))
    presents = set(os.listdir(dossier)) - {NOM_MANIFESTE}
    for nom in sorted(presents - set(attendus)):
        raise DcsErreur("édition : %s : fichier que %s ne nomme pas" % (nom, NOM_MANIFESTE))
    for nom, e in attendus.items():
        chemin = os.path.join(dossier, nom)
        if not os.path.isfile(chemin):
            raise DcsErreur("édition : %s : fichier absent" % nom)
        if os.path.getsize(chemin) != e.get("octets"):
            raise DcsErreur("édition : %s : %d octets, %r au manifeste" % (nom, os.path.getsize(chemin), e.get("octets")))
        if sha256_fichier(chemin) != e.get("sha256"):
            raise DcsErreur("édition : %s : sha256 différent de celui du manifeste" % nom)
        if isinstance(e.get("elements"), bool) or not isinstance(e.get("elements"), int):
            raise DcsErreur("édition : %s : `elements` du manifeste n'est pas un entier" % nom)
    return {nom: e["elements"] for nom, e in attendus.items()}


# ---------------------------------------------------------------------- la lecture ligne à ligne
def lire_elements(chemin):
    """Les éléments d'un `.geojson.gz` de l'édition, un par ligne (un générateur : rien n'est gardé). La première ligne
    commence par l'en-tête (et peut porter déjà le premier élément), chaque ligne finit par `,`, la dernière par `]}`."""
    nom = os.path.basename(chemin)
    debut = True
    fini = False
    try:
        with gzip.open(chemin, "rt", encoding="utf-8") as f:
            for ligne in f:
                s = ligne.strip()
                if debut:
                    debut = False
                    if not s.startswith(ENTETE):
                        raise DcsErreur("édition : %s : la première ligne ne commence pas par %s" % (nom, ENTETE))
                    s = s[len(ENTETE):].strip()
                if fini:
                    if s:
                        raise DcsErreur("édition : %s : du texte après la dernière ligne" % nom)
                    continue
                if s.endswith(PIED):
                    s = s[:-len(PIED)].strip()
                    fini = True
                s = s.rstrip(",").strip()
                if not s:
                    continue
                try:
                    yield json.loads(s)
                except ValueError as e:
                    raise DcsErreur("édition : %s : une ligne n'est pas du JSON (%s)" % (nom, e))
    except (EOFError, OSError, zlib.error) as e:
        raise DcsErreur("édition : %s : lecture impossible (%s)" % (nom, e))
    if debut or not fini:
        raise DcsErreur("édition : %s : fichier tronqué (le pied %s manque)" % (nom, PIED))


def _identifiant(elem, nom, rang):
    i = elem.get("id")
    if i is None:
        i = (elem.get("properties") or {}).get("id")
    if isinstance(i, bool) or not isinstance(i, (int, str)):
        raise DcsErreur("édition : %s : l'élément %d n'a pas d'identifiant" % (nom, rang))
    return str(i)


def _anneau_merc(c, nom, ident):
    a = np.asarray(c, dtype="float64")
    if a.ndim != 2 or a.shape[1] < 2 or len(a) < 2 or not np.isfinite(a[:, :2]).all():
        raise DcsErreur("édition : %s : élément %s : coordonnées inutilisables" % (nom, ident))
    x, y = lonlat_vers_merc(a[:, 0], a[:, 1])
    return np.column_stack([x, y])


def geometrie(elem, nom, ident, genre):
    """La géométrie Mercator d'un élément ; `genre` : "LineString" ou "Polygon" ; un polygone invalide se rend valide."""
    g = elem.get("geometry")
    if not isinstance(g, dict) or g.get("type") != genre or not isinstance(g.get("coordinates"), list):
        raise DcsErreur("édition : %s : élément %s : une géométrie %s est attendue" % (nom, ident, genre))
    if genre == "LineString":
        return LineString(_anneau_merc(g["coordinates"], nom, ident))
    anneaux = [_anneau_merc(r, nom, ident) for r in g["coordinates"]]
    if not anneaux or any(len(a) < 4 for a in anneaux):
        raise DcsErreur("édition : %s : élément %s : un anneau de polygone a moins de 4 points" % (nom, ident))
    p = Polygon(anneaux[0], anneaux[1:])
    if not p.is_valid:
        p = make_valid(p)
        parts = [q for q in (p.geoms if hasattr(p, "geoms") else [p]) if q.geom_type == "Polygon" and not q.is_empty]
        if not parts:
            return None
        p = parts[0] if len(parts) == 1 else shapely.MultiPolygon(parts)
    return p


def couleur_claire(couleur, seuil=None):
    """Vrai si `couleur` (#rrggbb) donne min(R, G) >= S et B < G - 40 : une forêt claire, écartée. Une couleur qu'on ne
    sait pas lire n'écarte rien."""
    s = SEUIL_FORET_CLAIRE if seuil is None else seuil
    m = _COULEUR.match(couleur) if isinstance(couleur, str) else None
    if not m:
        return False
    r, g, b = (int(v, 16) for v in m.groups())
    return min(r, g) >= s and b < g - ECART_BLEU


# ---------------------------------------------------------------------- les noms
def surface_sol_km2(poly):
    """La surface au sol (km2) d'un polygone en Mercator : l'échelle de la latitude de son centre."""
    c = poly.centroid
    lat = float(merc.merc_vers_lonlat(c.x, c.y)[1])
    return poly.area * merc.echelle_sol(lat) ** 2 / 1e6


def nom_retenu(nom):
    """Un nom peut nommer une agglomération : il ne commence pas par un chiffre et ne contient, comme mot entier et sans
    tenir compte de la casse, aucun mot de `MOTS_EXCLUS`."""
    if not nom or nom[0].isdigit():
        return False
    return not ({m.casefold() for m in _MOT.findall(nom)} & set(MOTS_EXCLUS))


def barycentre_sommets(poly):
    """Le barycentre des sommets de l'anneau extérieur (le point de fermeture n'est compté qu'une fois)."""
    c = np.asarray(shapely.get_coordinates(poly.exterior))[:-1]
    return float(c[:, 0].mean()), float(c[:, 1].mean())


def noms_par_agglomeration(agglos, noms):
    """Un nom par agglomération. `agglos` : [(identifiant, polygone Mercator)] ; `noms` : [(nom, x, y)] en Mercator.
    Pour chaque agglomération, les noms qui tombent dedans ; on écarte `nom_retenu` faux ; parmi les restants le plus court
    (en caractères), à égalité le plus proche du barycentre des sommets de l'agglomération, puis l'ordre alphabétique ;
    aucun restant : aucun nom. Rend {identifiant: (nom, x, y, nombre de noms dedans)} (les agglomérations sans nom n'y sont pas)."""
    if not agglos or not noms:
        return {}
    arbre = STRtree([p for _, p in agglos])
    points = [Point(x, y) for _, x, y in noms]
    dedans = {}
    ip, ia = arbre.query(points, predicate="within")          # (les points, les agglomérations) qui se contiennent
    for k, i in zip(ip.tolist(), ia.tolist()):
        dedans.setdefault(i, []).append(k)
    out = {}
    for i, ks in dedans.items():
        ident, poly = agglos[i]
        bx, by = barycentre_sommets(poly)
        restants = [k for k in ks if nom_retenu(noms[k][0])]
        if not restants:
            continue
        k = min(restants, key=lambda k: (len(noms[k][0]), math.hypot(noms[k][1] - bx, noms[k][2] - by), noms[k][0]))
        out[ident] = (noms[k][0], noms[k][1], noms[k][2], len(ks))
    return out


def casse(nom):
    """Un nom tout en capitales prend une capitale par mot (`NAL'CHIK` : `Nal'chik`) ; un autre ne change pas."""
    if not nom.isupper():
        return nom
    return _MOT_CASSE.sub(lambda m: m.group().capitalize(), nom)


def noms_par_regle(regle, agglos, noms):
    """Les noms écrits selon la clé `noms` du descripteur. `agglos` et `noms` : comme `noms_par_agglomeration`.
    Rend [(identifiant, classe, nom, x, y)] : d'abord un point par ligne de `noms.csv` retenue (identifiant `N<rang>`,
    qui ne peut pas être celui d'une agglomération et se range avant eux : à la collision des étiquettes, ces noms passent
    avant ceux du repli), puis, avec `bourgs` = `capitales`, un nom pour chaque agglomération
    qui n'a aucun de ces points dedans ni à moins de `DISTANCE_NOM_PROCHE_M`. Les noms sont rendus à leur casse d'écriture."""
    villes, exclus = set(regle["villes"]), set(regle.get("exclus", ()))
    capitales = regle["bourgs"] == "capitales"
    out = []
    for rang, (nom, x, y) in enumerate(noms):
        if nom in villes:
            classe = "city"
        elif nom in exclus or not nom_retenu(nom) or (capitales and not (nom.isupper() and len(nom) > LONGUEUR_MAX_SIGLE)):
            continue
        else:
            classe = "town"
        out.append(("N%06d" % rang, classe, casse(nom), x, y))
    if not capitales or not agglos:
        return out
    arbre = STRtree([p for _, p in agglos])
    nommees = set()
    for _, _, _, x, y in out:
        lat = float(merc.merc_vers_lonlat(x, y)[1])
        d = DISTANCE_NOM_PROCHE_M / merc.echelle_sol(lat)
        nommees.update(arbre.query(Point(x, y), predicate="dwithin", distance=d).tolist())
    autres = [a for i, a in enumerate(agglos) if i not in nommees]
    choix = noms_par_agglomeration(autres, [n for n in noms if n[0] not in exclus])
    for ident in sorted(choix):
        nom, x, y, _ = choix[ident]
        out.append((ident, "town", casse(nom), x, y))
    return out


def noms_de_l_edition(regle, agglos, noms):
    """[(identifiant, classe, nom, x, y)] à écrire. Sans règle : un nom par agglomération, `city` à `SEUIL_VILLE_KM2` ou
    plus."""
    if regle is not None:
        return noms_par_regle(regle, agglos, noms)
    poly_de = dict(agglos)
    choix = noms_par_agglomeration(agglos, noms)
    out = []
    for ident in sorted(choix):
        nom, x, y, _ = choix[ident]
        classe = "city" if surface_sol_km2(poly_de[ident]) >= SEUIL_VILLE_KM2 else "town"
        out.append((ident, classe, nom, x, y))
    return out


def rang_du_nom(ident, classe, noms):
    """Le `rang` d'un nom (habit `tpc`) : 0 pour `city`, 1 pour un nom que noms.csv écrit en capitales, 2 pour un nom de
    repli (celui d'une agglomération, ou un autre nom de noms.csv)."""
    if classe == "city":
        return 0
    return 1 if ident.startswith("N") and noms[int(ident[1:])][0].isupper() else 2


def controler_noms_regle(regle, noms):
    """Chaque nom de `villes` et d'`exclus` est dans noms.csv (nom exact). Refus unique, qui les nomme tous."""
    presents = {n for n, _, _ in noms}
    msg = []
    for cle in ("villes", "exclus"):
        absents = [n for n in regle.get(cle, ()) if n not in presents]
        if absents:
            msg.append("`noms.%s` : %s" % (cle, ", ".join(absents)))
    if msg:
        raise DcsErreur("édition : noms.csv : nom absent : " + " ; ".join(msg))


def _lire_csv(chemin, colonnes):
    nom = os.path.basename(chemin)
    out = []
    try:
        with open(chemin, encoding="utf-8-sig", newline="") as f:
            lecteur = csv.DictReader(f)
            if not lecteur.fieldnames or not set(colonnes) <= set(lecteur.fieldnames):
                raise DcsErreur("édition : %s : colonnes attendues : %s" % (nom, ",".join(colonnes)))
            for rang, r in enumerate(lecteur, 1):
                if not any((v or "").strip() for v in r.values()):
                    continue
                out.append(r)
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        raise DcsErreur("édition : %s : lecture impossible (%s)" % (nom, e))
    return out


def _nombre(r, cle, nom, rang):
    try:
        v = float(r[cle])
    except (TypeError, ValueError):
        raise DcsErreur("édition : %s : ligne %d : `%s` n'est pas un nombre" % (nom, rang, cle))
    if not math.isfinite(v):
        raise DcsErreur("édition : %s : ligne %d : `%s` n'est pas un nombre" % (nom, rang, cle))
    return v


def lire_noms(dossier):
    """noms.csv : [(nom, x, y)] en Mercator, dans l'ordre du fichier ; les lignes sans nom sont comptées mais n'écrivent rien."""
    lignes = _lire_csv(os.path.join(dossier, "noms.csv"), ("nom", "lat", "lon"))
    out = []
    for rang, r in enumerate(lignes, 1):
        nom = (r["nom"] or "").strip()
        if not nom:
            continue
        x, y = lonlat_vers_merc(_nombre(r, "lon", "noms.csv", rang), _nombre(r, "lat", "noms.csv", rang))
        out.append((nom, float(x), float(y)))
    return len(lignes), out


# ---------------------------------------------------------------------- les contrôles de l'édition
def controler_aerodromes(dossier, aerodromes_pistes):
    """Chaque aérodrome de pistes.geojson.gz a sa ligne dans aerodromes.csv (colonne `nom`)."""
    lignes = _lire_csv(os.path.join(dossier, "aerodromes.csv"), ("nom", "lat", "lon"))
    noms = {(r["nom"] or "").strip() for r in lignes}
    for a in sorted(aerodromes_pistes):
        if a not in noms:
            raise DcsErreur("édition : pistes.geojson.gz : l'aérodrome %r n'a pas de ligne dans aerodromes.csv" % (a,))
    return len(lignes)


def controler_villes(villes, noms, agglos):
    """Chaque ville de contrôle est dans noms.csv (nom exact) et tombe dans une agglomération ou à moins d'1 km d'elle
    (distance en mètres de Mercator corrigés de la latitude : x cos(lat)). Un nom porté par plusieurs lignes : une
    seule suffit. Refus unique, qui les nomme toutes."""
    par_nom = {}
    for nom, x, y in noms:
        par_nom.setdefault(nom, []).append((x, y))
    absentes, loin = [], []
    polys = [p for _, p in agglos]
    arbre = STRtree(polys) if polys else None
    for v in villes:
        if v not in par_nom:
            absentes.append(v)
            continue
        ok = False
        for x, y in par_nom[v]:
            lat = float(merc.merc_vers_lonlat(x, y)[1])
            d = DISTANCE_CONTROLE_M / merc.echelle_sol(lat)
            if arbre is not None and len(arbre.query(Point(x, y), predicate="dwithin", distance=d)):
                ok = True
                break
        if not ok:
            loin.append(v)
    msg = []
    if absentes:
        msg.append("noms.csv : ville de contrôle absente : %s" % ", ".join(absentes))
    if loin:
        msg.append("agglomerations.geojson.gz : aucune agglomération à moins d'1 km de la ville de contrôle : %s" % ", ".join(loin))
    if msg:
        raise DcsErreur("édition : " + " ; ".join(msg))


# ---------------------------------------------------------------------- la lecture dans le magasin
class Edition:
    """Ce que la lecture de l'édition a vu : le manifeste, la mer, les comptes, les noms écrits et tus (même forme que
    `osm.Lecture.resume`), le nombre d'éléments coupés à l'emprise par fichier."""

    def __init__(self, manifeste):
        self.manifeste = manifeste
        self.nom = manifeste["edition"]
        self.mer = []                       # les polygones de l'élément `eau` de `type` `mer`, en Mercator
        self.coupes = {}                    # {fichier: éléments dont un sommet est hors de l'emprise}
        self.ecartes = {}                   # {fichier: éléments tout entiers hors de l'emprise (non rangés)}
        self.elements = {}                  # {fichier: éléments lus}
        self.forets_claires = 0
        self.absents = []                   # les fichiers facultatifs que l'édition ne porte pas
        self.noms = {"city": {"ecrits": [], "tus": []}, "town": {"ecrits": [], "tus": []}}
        self.extraits = []

    def resume(self):
        return {c: {"ecrits": sorted(v["ecrits"]), "tus": sorted(v["tus"])} for c, v in self.noms.items()}


def controler_frontieres(dossier):
    """Chaque élément de `frontieres.geojson.gz` est une LineString lisible. Rend leur nombre ; rien n'est rangé."""
    n = 0
    for elem in lire_elements(os.path.join(dossier, FRONTIERES)):
        n += 1
        if not isinstance(elem, dict) or elem.get("type") != "Feature":
            raise DcsErreur("édition : %s : l'élément %d n'est pas une Feature" % (FRONTIERES, n))
        geometrie(elem, FRONTIERES, elem.get("id", "de rang %d" % n), "LineString")
    return n


def lire_facultatif(dossier, nom, magasin, emprise_merc, ed, garder):
    """Un fichier facultatif d'une édition `couches-dcs-v1.5` : chaque élément est une Feature à la géométrie attendue, avec
    un identifiant. `garder` (habit `tpc`) : l'élément qui touche l'emprise se range au magasin, et les coupes se comptent."""
    couche, genre = FACULTATIFS[nom]
    n = 0
    if garder:
        ed.coupes[nom] = ed.ecartes[nom] = 0
    for elem in lire_elements(os.path.join(dossier, nom)):
        n += 1
        if not isinstance(elem, dict) or elem.get("type") != "Feature":
            raise DcsErreur("édition : %s : l'élément %d n'est pas une Feature" % (nom, n))
        ident = PREFIXE[couche] + _identifiant(elem, nom, n)
        g = geometrie(elem, nom, ident, genre)
        if g is None or not garder:
            continue
        if not shapely.contains(emprise_merc, g):
            ed.coupes[nom] += 1
            if not shapely.intersects(emprise_merc, g):
                ed.ecartes[nom] += 1
                continue
        if not magasin.ajouter(couche, ident, {}, g):
            raise DcsErreur("édition : %s : l'identifiant %s est en double" % (nom, ident[1:]))
    ed.elements[nom] = n


def lire_edition(dossier, magasin, emprise_merc, villes_controle, couvre=None, journal=print, seuil=None, regle_noms=None,
                 habit=None, nom_aerodrome=None):
    """Contrôle l'édition extraite dans `dossier` et la range dans `magasin` (couches eau, cours_eau, forets, localites,
    lieux, routes, rail, pistes). `regle_noms` : la clé `noms` du descripteur, ou None. Rend une `Edition`. Toute faute : `DcsErreur`, avant que rien ne se fabrique.
    `habit` = `tpc` : la mer va aussi au magasin, les lignes électriques et les bâtiments s'y rangent (couches `elec` et
    `batiments`), les pistes gardent leur aérodrome et leur longueur, les noms portent un `rang` et les villes s'écrivent en
    capitales ; `nom_aerodrome(nom)` rend le nom d'aérodrome tel qu'il s'écrira, ou None, et la lecture refuse. Sans `habit`,
    rien ne change."""
    tpc = habit == HABIT_TPC
    m = charger_manifeste(dossier)
    attendus = controler_fichiers(dossier, m)
    ed = Edition(m)
    shapely.prepare(emprise_merc)
    agglos = []                             # [(identifiant du magasin, polygone)] : toutes, pour les noms
    aerodromes_pistes = set()
    journal("édition %s : fichiers contrôlés (octets, sha256)" % ed.nom)
    for nom, (couche, genre) in GEOJSON.items():
        chemin = os.path.join(dossier, nom)
        n = 0
        ed.coupes[nom] = ed.ecartes[nom] = 0
        for elem in lire_elements(chemin):
            n += 1
            if not isinstance(elem, dict) or elem.get("type") != "Feature":
                raise DcsErreur("édition : %s : l'élément %d n'est pas une Feature" % (nom, n))
            props = elem.get("properties") or {}
            ident = PREFIXE[couche] + _identifiant(elem, nom, n)
            if nom == "forets.geojson.gz" and couleur_claire(props.get("couleur"), seuil):
                ed.forets_claires += 1
                continue
            if nom == "pistes.geojson.gz":
                if not isinstance(props.get("aerodrome"), str) or not props["aerodrome"].strip():
                    raise DcsErreur("édition : %s : élément %s : `aerodrome` absent" % (nom, ident))
                aerodromes_pistes.add(props["aerodrome"].strip())
            g = geometrie(elem, nom, ident, genre)
            if g is None:
                continue
            del elem
            if not shapely.contains(emprise_merc, g):
                ed.coupes[nom] += 1
                if not shapely.intersects(emprise_merc, g):
                    ed.ecartes[nom] += 1
                    if couche == "localites":
                        agglos.append((ident, g))
                    continue
            if couche == "eau":
                if props.get("type") == "mer":
                    ed.mer.append(g)
                    if tpc and not magasin.ajouter("eau", ident, {"t": "mer"}, g):
                        raise DcsErreur("édition : %s : l'identifiant %s est en double" % (nom, ident[1:]))
                    continue
                if props.get("type") != "lac":
                    raise DcsErreur("édition : eau.geojson.gz : élément %s : `type` %r (`lac` ou `mer` attendu)"
                                    % (ident, props.get("type")))
            if couche == "localites":
                agglos.append((ident, g))
            if couche == "cours_eau" or couche == "routes":
                p = {"classe": "inconnue"}
            else:
                p = {}
            if tpc and couche == "eau":
                p = {"t": "lac"}
            if tpc and couche == "pistes":
                p = {"aerodrome": props["aerodrome"].strip()}
                if nom_aerodrome is not None:
                    p["nom"] = nom_aerodrome(p["aerodrome"])
                    if p["nom"] is None:
                        raise DcsErreur("édition : pistes.geojson.gz : l'aérodrome %r : son nom porte un caractère que la "
                                        "police n'a pas, même sans son accent" % (p["aerodrome"],))
                longueur = props.get("longueur_m")
                if isinstance(longueur, (int, float)) and not isinstance(longueur, bool) and math.isfinite(longueur):
                    p["longueur_m"] = longueur
            if not magasin.ajouter(couche, ident, p, g):
                raise DcsErreur("édition : %s : l'identifiant %s est en double" % (nom, ident[1:]))
        ed.elements[nom] = n
    if FRONTIERES in attendus:
        ed.elements[FRONTIERES] = controler_frontieres(dossier)
    for nom in FACULTATIFS:
        if m["contrat"] == CONTRAT_V15 and nom in attendus:
            lire_facultatif(dossier, nom, magasin, emprise_merc, ed, tpc)
        else:
            ed.absents.append(nom)
            if tpc:
                journal("édition %s : %s absent : la carte se dessine sans lui" % (ed.nom, nom))
    # les noms
    n_noms, noms = lire_noms(dossier)
    ed.elements["noms.csv"] = n_noms
    n_aero = controler_aerodromes(dossier, aerodromes_pistes)
    ed.elements["aerodromes.csv"] = n_aero
    for nom, n in ed.elements.items():
        if n != attendus[nom]:
            raise DcsErreur("édition : %s : %d éléments lus, %d au manifeste" % (nom, n, attendus[nom]))
    controler_villes(villes_controle, noms, agglos)
    if regle_noms is not None:
        controler_noms_regle(regle_noms, noms)
    journal("édition %s : %s ; contrôle des %d villes : ok" % (
        ed.nom, ", ".join("%s=%d" % (c, magasin.compte(c)) for c in PREFIXE if magasin.compte(c)), len(villes_controle)))
    # les noms écrits
    for ident, classe, nom, x, y in noms_de_l_edition(regle_noms, agglos, noms):
        plus = {}
        if tpc:
            plus["rang"] = rang_du_nom(ident, classe, noms)
            if classe == "city":
                nom = nom.upper()
        p = Point(x, y)
        if not shapely.contains(emprise_merc, p):
            continue
        ecrit = couvre is None or (couvre(nom) and (couvre(nom.upper()) if classe == "city" else True))
        if not ecrit:
            ed.noms[classe]["tus"].append(ident)
            journal("nom tu : %s (%s) : un caractère manque aux deux polices" % (ident, classe))
            continue
        if magasin.ajouter("lieux", ident, dict(plus, place=classe, nom=nom), p):
            ed.noms[classe]["ecrits"].append((ident, nom))
    magasin.valider()
    return ed
