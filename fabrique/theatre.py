"""La commande `theatre` : fabriquer un théâtre entier, sans surveillance, dans un conteneur verrouillé.

    python -m fabrique theatre <nom> --sortie <dossier> --travail <dossier> --cache <dossier>

Le descripteur `theatres/<nom>.json` dit l'emprise (sous `zones/`), les extraits OpenStreetMap (adresses HTTPS) et, si
besoin, le zoom pivot et des exclusions (corrections de la carte d'aujourd'hui pour une époque antérieure). Trois
dossiers : `--sortie` (n'existe pas encore ; son parent, si), `--travail` (existe, vide ; on y laisse tout ce qui est
temporaire, et on le vide en partant, même sur une erreur), `--cache` (existe ; les extraits et
les dalles qu'on y range se gardent d'une fabrication à l'autre). Rien ne s'écrit ailleurs que sous ces trois dossiers
et `/tmp`. Le réseau : HTTPS, vers les adresses du descripteur et les seaux Copernicus ; jamais Overpass.

Le code de sortie est 0 si et seulement si le dossier est complet, vérifié (les contrôles de `verifier`) et placé.
"""
import errno
import hashlib
import json
import math
import os
import re
import shutil
import tempfile
import urllib.error
import urllib.parse
import urllib.request

import osmium

from . import dcs as dcsmod
from . import fabriquer as fab
from . import grille as mgrs
from . import manifeste, reliefdcs, verifier as ver
from .emprise import lire_emprise
from .progres import Progres
from .sources import USER_AGENT, preparer_dalles, sha256_fichier

RACINE = fab.RACINE
NOM = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
COMMIT = re.compile(r"^[0-9a-f]{40}$")
EXTENSIONS = (".osm.pbf", ".osm.gz", ".osm")
FICHIER_URL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
CLES = ("nom", "emprise", "osm", "bloc_zoom", "exclusions", "habit", "dcs")
HABITS = (dcsmod.HABIT_TPC,)                    # la seule valeur de la clé `habit` ; sans elle, la carte « papier »
CLES_OBLIGATOIRES = ("nom", "emprise", "osm")


class TheatreErreur(RuntimeError):
    pass


class Descripteur:
    def __init__(self, nom, emprise_relative, emprise, osm, bloc_zoom, em_wgs, exclusions=None, dcs=None, habit=None):
        self.nom, self.emprise_relative, self.emprise = nom, emprise_relative, emprise
        self.osm, self.bloc_zoom, self.em_wgs = osm, bloc_zoom, em_wgs
        self.exclusions = exclusions            # la clé `exclusions`, validée ; None si le descripteur n'en a pas
        self.dcs = dcs                          # la clé `dcs`, validée ; None si le théâtre se dessine depuis OpenStreetMap
        self.habit = habit                      # la clé `habit`, validée ; None : la carte « papier »


def nom_fichier_url(url):
    return url.rsplit("/", 1)[-1]


def _verifier_adresse(url):
    if not isinstance(url, str) or not url.startswith("https://"):
        raise TheatreErreur("adresse OSM refusée (HTTPS seulement) : %r" % (url,))
    p = urllib.parse.urlsplit(url)
    if not p.hostname or p.username is not None or p.password is not None or "@" in p.netloc:
        raise TheatreErreur("adresse OSM refusée (hôte absent, ou identifiants dans l'adresse) : %r" % (url,))
    if p.query or p.fragment or "?" in url or "#" in url:
        raise TheatreErreur("adresse OSM refusée (ni paramètres ni ancre) : %r" % (url,))
    if not url.endswith(EXTENSIONS):
        raise TheatreErreur("adresse OSM refusée (.osm.pbf, .osm.gz ou .osm attendu) : %r" % (url,))
    if not FICHIER_URL.fullmatch(nom_fichier_url(url)):
        raise TheatreErreur("adresse OSM refusée (nom de fichier inutilisable) : %r" % (url,))


PAYS = re.compile(r"^[A-Z]{2}$")
LISTES_EXCLUSIONS = {"autoroutes": ("ref", "zone"), "frontieres_effacees": ("pays",), "frontieres_ajoutees": ("a", "b", "zone")}
LISTES_OBLIGATOIRES = {"autoroutes": ("ref",), "frontieres_effacees": ("pays",), "frontieres_ajoutees": ("a", "b")}


def _texte(v):
    return isinstance(v, str) and bool(v.strip())


def _valider_zone(z, chemin):
    ok = isinstance(z, list) and len(z) == 4 and all(
        isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in z)
    if not ok:
        raise TheatreErreur("descripteur : `%s` doit être quatre nombres [lon_min, lat_min, lon_max, lat_max] : %r"
                            % (chemin, z))
    if not (z[0] < z[2] and z[1] < z[3]):
        raise TheatreErreur("descripteur : `%s` : lon_min < lon_max et lat_min < lat_max sont attendus : %r" % (chemin, z))


def _valider_groupe(g, chemin):
    if not isinstance(g, list) or not g:
        raise TheatreErreur("descripteur : `%s` doit être une liste non vide de paires [admin_level, nom] : %r" % (chemin, g))
    for k, p in enumerate(g):
        if not (isinstance(p, list) and len(p) == 2 and _texte(p[0]) and _texte(p[1])):
            raise TheatreErreur("descripteur : `%s[%d]` doit être une paire de deux textes non vides [admin_level, nom] : %r"
                                % (chemin, k, p))


def valider_exclusions(x):
    """La clé `exclusions` d'un descripteur : trois listes facultatives (`autoroutes`, `frontieres_effacees`,
    `frontieres_ajoutees`), aucune vide, de règles qui n'ont que leurs clés. Toute clé inconnue, à tout niveau, et toute
    valeur mal formée : `TheatreErreur` qui nomme la clé."""
    if not isinstance(x, dict):
        raise TheatreErreur("descripteur : `exclusions` doit être un objet : %r" % (x,))
    inconnues = sorted(set(x) - set(LISTES_EXCLUSIONS))
    if inconnues:
        raise TheatreErreur("descripteur : `exclusions` : clé inconnue : %s" % ", ".join(inconnues))
    if not x:
        raise TheatreErreur("descripteur : `exclusions` doit porter au moins une liste (%s)" % ", ".join(LISTES_EXCLUSIONS))
    for liste, valeurs in x.items():
        chemin = "exclusions.%s" % liste
        if not isinstance(valeurs, list) or not valeurs:
            raise TheatreErreur("descripteur : `%s` doit être une liste non vide de règles : %r" % (chemin, valeurs))
        for i, r in enumerate(valeurs):
            c = "%s[%d]" % (chemin, i)
            if not isinstance(r, dict):
                raise TheatreErreur("descripteur : `%s` doit être un objet : %r" % (c, r))
            inconnues = sorted(set(r) - set(LISTES_EXCLUSIONS[liste]))
            if inconnues:
                raise TheatreErreur("descripteur : `%s` : clé inconnue : %s" % (c, ", ".join(inconnues)))
            manquantes = [k for k in LISTES_OBLIGATOIRES[liste] if k not in r]
            if manquantes:
                raise TheatreErreur("descripteur : `%s` : clé manquante : %s" % (c, ", ".join(manquantes)))
            if "ref" in r and not (_texte(r["ref"]) and "".join(r["ref"].split())):
                raise TheatreErreur("descripteur : `%s.ref` doit être un texte non vide : %r" % (c, r["ref"]))
            if "zone" in r:
                _valider_zone(r["zone"], c + ".zone")
            if "pays" in r:
                p = r["pays"]
                if not (isinstance(p, list) and len(p) >= 2 and all(isinstance(k, str) and PAYS.fullmatch(k) for k in p)):
                    raise TheatreErreur("descripteur : `%s.pays` doit porter au moins deux codes ISO 3166-1 alpha-2 "
                                        "(deux lettres capitales) : %r" % (c, p))
            for cote in ("a", "b"):
                if cote in r:
                    _valider_groupe(r[cote], "%s.%s" % (c, cote))
    return x


SHA256 = re.compile(r"^[0-9a-f]{64}$")
CLES_DCS = ("edition", "relief_sha256", "villes_controle")
CLES_DCS_FACULTATIVES = ("noms",)
CLES_NOMS = ("villes", "bourgs", "exclus")


def _valider_sha256(v, chemin):
    if not isinstance(v, str) or not SHA256.fullmatch(v):
        raise TheatreErreur("descripteur : `%s` doit être un sha256 de 64 hexadécimaux minuscules : %r" % (chemin, v))


def _valider_liste_noms(v, chemin, vide_admise):
    if not isinstance(v, list) or not all(_texte(n) for n in v) or not (v or vide_admise) or len(set(v)) != len(v):
        raise TheatreErreur("descripteur : `%s` doit être une liste %sde textes distincts, non vides : %r"
                            % (chemin, "" if vide_admise else "non vide ", v))


def valider_noms(x):
    """La clé `dcs.noms` : `villes` (liste non vide), `bourgs` (`capitales` ou `tous`), `exclus` (facultative, aucun nom
    commun avec `villes`)."""
    if not isinstance(x, dict):
        raise TheatreErreur("descripteur : `dcs.noms` doit être un objet : %r" % (x,))
    inconnues = sorted(set(x) - set(CLES_NOMS))
    if inconnues:
        raise TheatreErreur("descripteur : `dcs.noms` : clé inconnue : %s" % ", ".join(inconnues))
    manquantes = [c for c in ("villes", "bourgs") if c not in x]
    if manquantes:
        raise TheatreErreur("descripteur : `dcs.noms` : clé manquante : %s" % ", ".join(manquantes))
    _valider_liste_noms(x["villes"], "dcs.noms.villes", False)
    if x["bourgs"] not in dcsmod.BOURGS:
        raise TheatreErreur("descripteur : `dcs.noms.bourgs` doit valoir %s : %r"
                            % (" ou ".join('"%s"' % b for b in dcsmod.BOURGS), x["bourgs"]))
    if "exclus" in x:
        _valider_liste_noms(x["exclus"], "dcs.noms.exclus", True)
        communs = sorted(set(x["exclus"]) & set(x["villes"]))
        if communs:
            raise TheatreErreur("descripteur : `dcs.noms.exclus` porte des noms de `dcs.noms.villes` : %s" % ", ".join(communs))


def valider_dcs(x):
    """La clé `dcs` d'un descripteur : l'édition des couches du jeu (`edition` : `url` et `sha256`), le sha256 du
    `relief.json` des tuiles du relief du jeu, les villes de contrôle (au moins dix, distinctes) et, facultative, la règle
    des noms (`noms`, voir `valider_noms`). Toute clé inconnue, à
    tout niveau, et toute valeur mal formée : `TheatreErreur` qui nomme la clé."""
    if not isinstance(x, dict):
        raise TheatreErreur("descripteur : `dcs` doit être un objet : %r" % (x,))
    inconnues = sorted(set(x) - set(CLES_DCS) - set(CLES_DCS_FACULTATIVES))
    if inconnues:
        raise TheatreErreur("descripteur : `dcs` : clé inconnue : %s" % ", ".join(inconnues))
    manquantes = [c for c in CLES_DCS if c not in x]
    if manquantes:
        raise TheatreErreur("descripteur : `dcs` : clé manquante : %s" % ", ".join(manquantes))
    ed = x["edition"]
    if not isinstance(ed, dict):
        raise TheatreErreur("descripteur : `dcs.edition` doit être un objet : %r" % (ed,))
    inconnues = sorted(set(ed) - {"url", "sha256"})
    if inconnues:
        raise TheatreErreur("descripteur : `dcs.edition` : clé inconnue : %s" % ", ".join(inconnues))
    manquantes = [c for c in ("url", "sha256") if c not in ed]
    if manquantes:
        raise TheatreErreur("descripteur : `dcs.edition` : clé manquante : %s" % ", ".join(manquantes))
    url = ed["url"]
    if not isinstance(url, str) or not url.startswith("https://github.com/") or not url.endswith(".zip"):
        raise TheatreErreur("descripteur : `dcs.edition.url` doit être une adresse https://github.com/ qui finit en .zip : %r" % (url,))
    p = urllib.parse.urlsplit(url)
    if p.username is not None or p.password is not None or "@" in p.netloc or p.query or p.fragment or "?" in url or "#" in url \
            or re.search(r"\s", url) or not FICHIER_URL.fullmatch(nom_fichier_url(url)):
        raise TheatreErreur("descripteur : `dcs.edition.url` refusée (ni identifiants, ni paramètres, ni ancre, nom de fichier "
                            "utilisable) : %r" % (url,))
    _valider_sha256(ed["sha256"], "dcs.edition.sha256")
    _valider_sha256(x["relief_sha256"], "dcs.relief_sha256")
    v = x["villes_controle"]
    if not isinstance(v, list) or not all(isinstance(n, str) and n.strip() for n in v):
        raise TheatreErreur("descripteur : `dcs.villes_controle` doit être une liste de textes non vides : %r" % (v,))
    if len(set(v)) != len(v):
        raise TheatreErreur("descripteur : `dcs.villes_controle` porte deux fois la même ville")
    if len(v) < dcsmod.VILLES_CONTROLE_MIN:
        raise TheatreErreur("descripteur : `dcs.villes_controle` doit porter au moins %d villes distinctes (%d données)"
                            % (dcsmod.VILLES_CONTROLE_MIN, len(v)))
    if "noms" in x:
        valider_noms(x["noms"])
    return x


def charger_descripteur(nom, racine=RACINE):
    """Lit et valide `theatres/<nom>.json` (clés exactes, adresses HTTPS, emprise sous `zones/` lisible, hémisphère nord).
    Rend un `Descripteur`. Toute faute : `TheatreErreur`, avant que rien ne soit écrit."""
    if not isinstance(nom, str) or not NOM.fullmatch(nom):
        raise TheatreErreur("nom de théâtre invalide : %r (attendu : %s)" % (nom, NOM.pattern))
    chemin = os.path.join(racine, "theatres", nom + ".json")
    if not os.path.isfile(chemin):
        raise TheatreErreur("théâtre inconnu : %s (pas de theatres/%s.json)" % (nom, nom))
    try:
        with open(chemin, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError) as e:
        raise TheatreErreur("descripteur illisible : theatres/%s.json (%s)" % (nom, e))
    if not isinstance(d, dict):
        raise TheatreErreur("descripteur : un objet JSON est attendu")
    inconnues = sorted(set(d) - set(CLES))
    if inconnues:
        raise TheatreErreur("descripteur : clé inconnue : %s" % ", ".join(inconnues))
    manquantes = [c for c in CLES_OBLIGATOIRES if c not in d]
    if manquantes:
        raise TheatreErreur("descripteur : clé manquante : %s" % ", ".join(manquantes))
    if d["nom"] != nom:
        raise TheatreErreur("descripteur : `nom` (%r) n'égale pas le nom du fichier (%r)" % (d["nom"], nom))
    rel = d["emprise"]
    if not isinstance(rel, str) or not rel or os.path.isabs(rel) or "\\" in rel:
        raise TheatreErreur("descripteur : `emprise` doit être un chemin relatif sous zones/ : %r" % (rel,))
    norm = os.path.normpath(rel)
    if norm.split(os.sep)[0] != "zones" or len(norm.split(os.sep)) < 2 or ".." in norm.split(os.sep):
        raise TheatreErreur("descripteur : `emprise` doit être sous zones/ : %r" % (rel,))
    emprise = os.path.join(racine, norm)
    zones = os.path.realpath(os.path.join(racine, "zones"))
    if not os.path.realpath(emprise).startswith(zones + os.sep) or not os.path.isfile(emprise):
        raise TheatreErreur("descripteur : emprise introuvable sous zones/ : %r" % (rel,))
    osm = d["osm"]
    if not isinstance(osm, list) or not osm:
        raise TheatreErreur("descripteur : `osm` doit être une liste non vide d'adresses")
    for u in osm:
        _verifier_adresse(u)
    bz = d.get("bloc_zoom", fab.BLOC_ZOOM_DEFAUT)
    if isinstance(bz, bool) or not isinstance(bz, int) or not fab.BLOC_ZOOM_MIN <= bz <= fab.BLOC_ZOOM_MAX:
        raise TheatreErreur("descripteur : `bloc_zoom` doit être un entier de %d à %d : %r"
                            % (fab.BLOC_ZOOM_MIN, fab.BLOC_ZOOM_MAX, bz))
    exclusions = valider_exclusions(d["exclusions"]) if "exclusions" in d else None
    dcs = valider_dcs(d["dcs"]) if "dcs" in d else None
    habit = d.get("habit")
    if "habit" in d:
        if habit not in HABITS:
            raise TheatreErreur("descripteur : `habit` doit valoir %s : %r" % (" ou ".join('"%s"' % h for h in HABITS), habit))
        if dcs is None:
            raise TheatreErreur("descripteur : `habit` exige la clé `dcs` (un théâtre dessiné depuis les données de DCS World)")
    try:
        em_wgs = lire_emprise(emprise)
        mgrs.verifier_hemisphere(em_wgs)
    except Exception as e:
        raise TheatreErreur("descripteur : emprise inutilisable (%s)" % e)
    return Descripteur(nom, rel, emprise, list(osm), bz, em_wgs, exclusions, dcs, habit)


def lister_descripteurs(racine=RACINE):
    """Les noms de tous les descripteurs de `theatres/`."""
    dossier = os.path.join(racine, "theatres")
    return sorted(f[:-5] for f in os.listdir(dossier) if f.endswith(".json"))


def commit_donne(environ):
    """`FABRIQUE_COMMIT` s'il est posé : 40 hexadécimaux minuscules, sinon refus. Rend {commit, modifie} ou None."""
    if "FABRIQUE_COMMIT" not in environ:
        return None
    v = environ["FABRIQUE_COMMIT"]
    if not COMMIT.fullmatch(v):
        raise TheatreErreur("FABRIQUE_COMMIT doit être 40 hexadécimaux minuscules")
    return {"commit": v, "modifie": False}


# ---------------------------------------------------------------------- les extraits OSM
def _hote(url):
    p = urllib.parse.urlsplit(url)
    return (p.hostname or "").lower(), p.port or 443


class _RedirectionMemeHoteHttps(urllib.request.HTTPRedirectHandler):
    """Ne suit une redirection que vers HTTPS et vers le même hôte (et le même port) que la requête qui la reçoit ; comme
    chaque redirection suivie garde l'hôte, toute la chaîne reste chez l'hôte de l'adresse demandée."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        nouvelle = urllib.parse.urljoin(req.full_url, newurl)
        if not nouvelle.startswith("https://"):
            raise urllib.error.URLError("redirection vers une adresse qui n'est pas en HTTPS : refusée")
        if _hote(nouvelle) != _hote(req.full_url):
            raise urllib.error.URLError("redirection vers un autre hôte (%s) : refusée" % _hote(nouvelle)[0])
        return super().redirect_request(req, fp, code, msg, headers, nouvelle)


def ouvrir_https(req, timeout=None):
    """`urlopen`, qui ne suit aucune redirection hors de HTTPS ni vers un autre hôte que celui de l'adresse demandée."""
    return urllib.request.build_opener(_RedirectionMemeHoteHttps).open(req, timeout=timeout)


class _RedirectionExtraitHttps(urllib.request.HTTPRedirectHandler):
    """Pour les extraits OSM : suit une redirection vers un autre hôte (un miroir), à condition qu'elle soit en HTTPS, sans
    identifiants dans l'adresse et sur le port 443. Une redirection vers `http://<hôte>/<chemin>` est retentée en
    `https://<hôte>/<chemin>` (l'hôte est retenu dans `reecrits`). Toute autre redirection est refusée, et le message la nomme."""

    def __init__(self):
        super().__init__()
        self.reecrits = []

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        nouvelle = urllib.parse.urljoin(req.full_url, newurl)
        reecrit = None
        if nouvelle.startswith("http://"):
            h = urllib.parse.urlsplit(nouvelle)
            if "@" in h.netloc or h.username is not None or h.password is not None:
                raise urllib.error.URLError("redirection vers une adresse avec identifiants (%s) : refusée" % (h.hostname or "?"))
            if h.hostname:
                reecrit = h.hostname
                nouvelle = "https://%s%s%s" % (h.netloc.rpartition(":")[0] if h.port is not None else h.netloc, h.path,
                                              "?" + h.query if h.query else "")
        if not nouvelle.startswith("https://"):
            raise urllib.error.URLError("redirection vers une adresse qui n'est pas en HTTPS (%s) : refusée"
                                        % (urllib.parse.urlsplit(nouvelle).hostname or "?"))
        p = urllib.parse.urlsplit(nouvelle)
        try:
            port = p.port
        except ValueError:
            port = -1
        if "@" in p.netloc or p.username is not None or p.password is not None:
            raise urllib.error.URLError("redirection vers une adresse avec identifiants (%s) : refusée" % (p.hostname or "?"))
        if port not in (None, 443):
            raise urllib.error.URLError("redirection vers un autre port (%s) : refusée" % (p.hostname or "?"))
        if not p.hostname:
            raise urllib.error.URLError("redirection vers une adresse sans hôte : refusée")
        suite = super().redirect_request(req, fp, code, msg, headers, nouvelle)
        if reecrit is not None:
            self.reecrits.append(reecrit)
        return suite


def ouvrir_extrait(req, timeout=None):
    """`urlopen` des extraits OSM : suit une redirection vers un autre hôte en HTTPS (port 443, sans identifiants) ; une
    redirection vers un miroir en HTTP est retentée en HTTPS chez lui, et s'il n'y répond pas, l'erreur le nomme."""
    gestionnaire = _RedirectionExtraitHttps()
    try:
        return urllib.request.build_opener(gestionnaire).open(req, timeout=timeout)
    except Exception as e:
        if gestionnaire.reecrits:
            raise urllib.error.URLError("le miroir %s ne répond pas en HTTPS (%s : %s)"
                                        % (gestionnaire.reecrits[-1], type(e).__name__, e)) from e
        raise


def chemin_osm(cache, url):
    """`osm/<16 premiers hexadécimaux du sha256 de l'adresse>-<nom de fichier de l'adresse>` sous le cache."""
    return os.path.join(cache, "osm", "%s-%s" % (hashlib.sha256(url.encode("utf-8")).hexdigest()[:16],
                                                 nom_fichier_url(url)))


def _format_osmium(nom):
    for ext in EXTENSIONS:
        if nom.endswith(ext):
            return ext[1:]
    raise TheatreErreur("format OSM inconnu : %s" % nom)


def en_tete_lisible(chemin, nom):
    """L'en-tête de l'extrait se lit avec pyosmium (le format vient du nom `nom`, pas de `chemin` : un `.part`)."""
    lecteur = osmium.io.Reader(osmium.io.File(chemin, _format_osmium(nom)), osmium.osm.osm_entity_bits.NOTHING)
    try:
        lecteur.header()
    finally:
        lecteur.close()


def obtenir_osm(url, cache, ouvrir=ouvrir_https, signaler=None):
    """Le fichier de l'extrait dans le cache. Présent : rendu sans toucher le réseau. Absent : téléchargé en HTTPS dans un
    `.part` du même dossier (code 200, taille égale à Content-Length s'il y en a une, en-tête lisible), puis placé par
    `os.replace`. Toute erreur efface le `.part` et fait échouer la fabrication.

    Avec l'ouvreur par défaut, l'extrait suit une redirection vers un miroir d'un autre hôte (HTTPS, port 443, sans
    identifiants) ; un extrait ainsi servi est gardé sans autre contrôle que ceux ci-dessus. Un `ouvrir` donné est celui
    de l'extrait. `signaler(nom, hote)` est appelé quand un extrait a été servi par un autre hôte."""
    destination = chemin_osm(cache, url)
    if os.path.isfile(destination):
        return destination
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    part = destination + ".part"
    nom = nom_fichier_url(url)
    ouvrir_donnees = ouvrir_extrait if ouvrir is ouvrir_https else ouvrir
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with ouvrir_donnees(req, timeout=300) as r:
            code = getattr(r, "status", 200)
            if code != 200:
                raise TheatreErreur("extrait %s : HTTP %s" % (nom, code))
            attendu = r.headers.get("Content-Length")
            finale = r.geturl() if hasattr(r, "geturl") else None
            with open(part, "wb") as f:
                shutil.copyfileobj(r, f, 1 << 20)
        if attendu is not None and os.path.getsize(part) != int(attendu):
            raise TheatreErreur("extrait %s : réponse tronquée (%d octets sur %s)" % (nom, os.path.getsize(part), attendu))
        try:
            en_tete_lisible(part, nom)
        except RuntimeError as e:
            raise TheatreErreur("extrait %s : en-tête illisible (%s)" % (nom, e))
        miroir = _hote(finale)[0] if finale else None
        if miroir and miroir != _hote(url)[0]:
            if signaler is not None:
                signaler(nom, miroir)
        os.replace(part, destination)
    except TheatreErreur:
        raise
    except Exception as e:
        raise TheatreErreur("extrait %s : téléchargement impossible (%s : %s)" % (nom, type(e).__name__, e))
    finally:
        if os.path.exists(part):
            os.remove(part)
    return destination


def chemin_edition(cache, url, sha256):
    """`dcs/<16 premiers hexadécimaux du sha256 de l'édition>-<nom de fichier de l'adresse>` sous le cache."""
    return os.path.join(cache, "dcs", "%s-%s" % (sha256[:16], nom_fichier_url(url)))


def obtenir_edition(url, sha256, cache, ouvrir=ouvrir_https):
    """L'archive de l'édition des couches du jeu dans le cache, dont le sha256 est celui du descripteur. Présente au bon
    sha256 : rendue sans toucher le réseau (au mauvais : retirée, et retéléchargée). Absente : téléchargée en HTTPS dans un
    `.part` du même dossier (code 200, taille égale à Content-Length s'il y en a une), son sha256 comparé AVANT tout usage
    (refus sinon, et le `.part` effacé), puis placée par `os.replace`. Une redirection vers un autre hôte (le stockage de
    GitHub) se suit comme pour les extraits : le sha256 tient lieu de contrôle. `file://` passe de même (essais)."""
    destination = chemin_edition(cache, url, sha256)
    nom = nom_fichier_url(url)
    if os.path.isfile(destination):
        if dcsmod.sha256_fichier(destination) == sha256:
            return destination
        os.remove(destination)
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    part = destination + ".part"
    ouvrir_donnees = ouvrir_extrait if ouvrir is ouvrir_https else ouvrir
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        h = hashlib.sha256()
        with ouvrir_donnees(req, timeout=300) as r:
            code = getattr(r, "status", None)
            if code not in (None, 200):
                raise TheatreErreur("édition %s : HTTP %s" % (nom, code))
            attendu = r.headers.get("Content-Length")
            with open(part, "wb") as f:
                for bloc in iter(lambda: r.read(1 << 20), b""):
                    f.write(bloc)
                    h.update(bloc)
        if attendu is not None and os.path.getsize(part) != int(attendu):
            raise TheatreErreur("édition %s : réponse tronquée (%d octets sur %s)" % (nom, os.path.getsize(part), attendu))
        if h.hexdigest() != sha256:
            raise TheatreErreur("édition %s : sha256 %s, celui du descripteur est %s : refusée" % (nom, h.hexdigest(), sha256))
        os.replace(part, destination)
    except TheatreErreur:
        raise
    except Exception as e:
        raise TheatreErreur("édition %s : téléchargement impossible (%s : %s)" % (nom, type(e).__name__, e))
    finally:
        if os.path.exists(part):
            os.remove(part)
    return destination


# ---------------------------------------------------------------------- la fabrication
def vider(dossier):
    """Vide le dossier (le dossier lui-même reste) ; ne suit aucun lien."""
    for e in os.scandir(dossier):
        if e.is_dir(follow_symlinks=False):
            shutil.rmtree(e.path, ignore_errors=True)
        else:
            try:
                os.unlink(e.path)
            except OSError:
                pass


def _sous(a, b):
    """`a` est `b` ou se trouve sous `b` (chemins réels)."""
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep)


def commit_a_ecrire(environ):
    """Le commit du manifeste : `FABRIQUE_COMMIT` s'il est posé, sinon celui que Git donne. Dans les deux cas : 40
    hexadécimaux minuscules, sinon refus (un théâtre ne se fabrique pas sans commit nommé). Rend {commit, modifie}."""
    commit = commit_donne(environ)
    if commit is None:
        commit = manifeste.commit_fabrique(RACINE)
        if not isinstance(commit.get("commit"), str) or not COMMIT.fullmatch(commit["commit"]):
            raise TheatreErreur("pas de commit nommé : FABRIQUE_COMMIT n'est pas posée et Git ne donne pas un commit de 40 "
                                "hexadécimaux (%r)" % (commit.get("commit"),))
    return commit


def verifier_relief_dcs(desc, relief_dcs):
    """`--relief-dcs` : obligatoire si le descripteur porte `dcs`, refusée sinon ; le dossier porte un `relief.json` valide
    dont le sha256 est `relief_sha256` du descripteur."""
    if desc.dcs is None:
        if relief_dcs is not None:
            raise TheatreErreur("--relief-dcs est refusée : le descripteur ne porte pas `dcs`")
        return
    if relief_dcs is None:
        raise TheatreErreur("--relief-dcs est obligatoire : le descripteur porte `dcs`")
    if not os.path.isdir(relief_dcs):
        raise TheatreErreur("--relief-dcs n'existe pas (ou n'est pas un dossier) : %s" % relief_dcs)
    try:
        reliefdcs.lire_relief_json(relief_dcs)
        sha = reliefdcs.sha256_relief(relief_dcs)
    except reliefdcs.ReliefErreur as e:
        raise TheatreErreur(str(e))
    if sha != desc.dcs["relief_sha256"]:
        raise TheatreErreur("--relief-dcs : le sha256 de relief.json (%s) n'est pas celui du descripteur (%s)"
                            % (sha, desc.dcs["relief_sha256"]))


def verifier_avant_d_ecrire(desc_nom, sortie, travail, cache, environ, racine, relief_dcs=None):
    """Tous les refus d'avant écriture. Rend (descripteur, commit à écrire)."""
    desc = charger_descripteur(desc_nom, racine)
    verifier_relief_dcs(desc, relief_dcs)
    commit = commit_a_ecrire(environ)
    if os.path.lexists(sortie):
        raise TheatreErreur("--sortie existe déjà : %s" % sortie)
    parent = os.path.dirname(sortie)
    if not os.path.isdir(parent):
        raise TheatreErreur("le parent de --sortie n'existe pas : %s" % parent)
    if not os.path.isdir(travail):
        raise TheatreErreur("--travail n'existe pas (ou n'est pas un dossier) : %s" % travail)
    if not os.path.isdir(cache):
        raise TheatreErreur("--cache n'existe pas (ou n'est pas un dossier) : %s" % cache)
    # les trois dossiers ne se recouvrent pas (chemins réels : un lien ne contourne rien)
    r_sortie = os.path.join(os.path.realpath(parent), os.path.basename(sortie))
    r_travail, r_cache = os.path.realpath(travail), os.path.realpath(cache)
    if _sous(r_sortie, r_travail):
        raise TheatreErreur("--sortie est sous --travail (%s) : la sortie serait vidée avec le travail" % r_sortie)
    if _sous(r_sortie, r_cache):
        raise TheatreErreur("--sortie est sous --cache (%s)" % r_sortie)
    if _sous(r_travail, r_cache) or _sous(r_cache, r_travail):
        raise TheatreErreur("--travail et --cache se recouvrent (%s, %s) : le travail vidé emporterait le cache"
                            % (r_travail, r_cache))
    if os.listdir(travail):
        raise TheatreErreur("--travail n'est pas vide : %s" % travail)
    if os.stat(travail).st_dev != os.stat(parent).st_dev:
        raise TheatreErreur("--travail et le parent de --sortie ne sont pas sur le même système de fichiers : la sortie "
                            "ne peut pas apparaître d'un seul `os.replace`")
    return desc, commit


CACHE_GDAL_MIO = "64"       # le cache de blocs de GDAL : 5 % de la mémoire de la machine par défaut, ici borné et fixe


class _Temporaires:
    """Tout ce qui est temporaire passe sous `--travail` : `tempfile`, SQLite, GDAL. Le cache de blocs de GDAL est borné
    (sauf si `GDAL_CACHEMAX` est posée) : la mémoire ne dépend pas de celle de la machine. Remis comme avant en sortant."""
    VARIABLES = ("TMPDIR", "SQLITE_TMPDIR", "CPL_TMPDIR", "GDAL_CACHEMAX")

    def __init__(self, dossier):
        self.dossier = dossier

    def __enter__(self):
        os.makedirs(self.dossier, exist_ok=True)
        self.avant = (tempfile.tempdir, {v: os.environ.get(v) for v in self.VARIABLES})
        tempfile.tempdir = self.dossier
        for v in self.VARIABLES:
            if v == "GDAL_CACHEMAX":
                os.environ.setdefault(v, CACHE_GDAL_MIO)
            else:
                os.environ[v] = self.dossier
        return self

    def __exit__(self, *exc):
        tempfile.tempdir = self.avant[0]
        for v, val in self.avant[1].items():
            if val is None:
                os.environ.pop(v, None)
            else:
                os.environ[v] = val
        return False


def theatre(nom, sortie, travail, cache, racine=RACINE, environ=None, journal=None, progres=None, ouvrir=ouvrir_https,
            entrees_relief=None, relief_dcs=None):
    """Fabrique le théâtre `nom`. `progres` : un `Progres` (par défaut, sur la sortie standard) ; `ouvrir`,
    `entrees_relief` : pour les essais (réseau, dalles). `relief_dcs` : le dossier des tuiles du relief du jeu, obligatoire
    si le descripteur porte `dcs`, refusé sinon."""
    environ = os.environ if environ is None else environ
    journal = journal if journal is not None else (lambda *a: print(*a, flush=True))
    sortie, travail, cache = (os.path.abspath(p) for p in (sortie, travail, cache))
    relief_dcs = os.path.abspath(relief_dcs) if relief_dcs is not None else None
    desc, commit = verifier_avant_d_ecrire(nom, sortie, travail, cache, environ, racine, relief_dcs)
    progres = progres if progres is not None else Progres()
    try:
        with progres, _Temporaires(os.path.join(travail, "tmp")):
            en_cours = os.path.join(travail, "en-cours")
            os.makedirs(en_cours)
            os.makedirs(os.path.join(travail, "travail"))
            fichiers = []
            for k, url in enumerate(desc.osm, 1):
                progres.etape("extraits OpenStreetMap : %s" % nom_fichier_url(url), k, len(desc.osm))
                fichiers.append(obtenir_osm(url, cache, ouvrir, signaler=lambda n, h: progres.etape(
                    "extraits OpenStreetMap : %s servi par %s" % (n, h))))
            progres.etape("empreintes des extraits OpenStreetMap")
            entrees_osm = []
            for url, f in zip(desc.osm, fichiers):
                entrees_osm.append({"adresse": url, "fichier": nom_fichier_url(url), "taille": os.path.getsize(f),
                                    "sha256": sha256_fichier(f)})
            plus = {} if desc.exclusions is None else {"exclusions": desc.exclusions}
            if desc.dcs is not None:
                # un théâtre dessiné depuis les données de DCS World : l'édition (sha256 contrôlé avant tout usage), puis le
                # relief du jeu ; aucune dalle Copernicus
                ed = desc.dcs["edition"]
                progres.etape("édition des couches de DCS World : %s" % nom_fichier_url(ed["url"]))
                archive = obtenir_edition(ed["url"], ed["sha256"], cache, ouvrir)
                dossier_edition = os.path.join(travail, "edition")
                os.makedirs(dossier_edition)
                try:
                    dcsmod.extraire(archive, dossier_edition)
                except dcsmod.DcsErreur as e:
                    raise TheatreErreur(str(e))
                entrees_relief = []
                plus["dcs"] = {"edition_dossier": dossier_edition, "relief_dossier": relief_dcs,
                               "villes_controle": desc.dcs["villes_controle"], "url": ed["url"], "sha256": ed["sha256"],
                               "relief_sha256": desc.dcs["relief_sha256"], "noms": desc.dcs.get("noms"),
                               "habit": desc.habit}
            elif entrees_relief is None:
                # les dalles passent par `ouvrir` (le strict, par défaut) : aucune redirection hors HTTPS ni vers un autre
                # hôte (`fabriquer` et `sources.py` ne changent pas : on leur donne les dalles prêtes)
                progres.etape("dalles du relief")
                entrees_relief = preparer_dalles(desc.em_wgs.bounds, os.path.join(cache, "relief"), ouvrir)
            try:
                res = fab._fabriquer(desc.emprise, desc.em_wgs, fichiers, os.path.join(cache, "relief"), en_cours,
                                     os.path.join(travail, "travail"), journal, entrees_relief, desc.bloc_zoom,
                                     progres=progres, entrees_osm=entrees_osm, commit=commit, theatre=nom, **plus)
            except (dcsmod.DcsErreur, reliefdcs.ReliefErreur) as e:
                raise TheatreErreur(str(e))
            fab.poser_droits(en_cours)
            progres.etape("vérification du dossier")
            ok, r = ver.controles(en_cours, journal)
            if not ok:
                raise TheatreErreur("la vérification du dossier échoue (%d) : %s"
                                    % (len(r["echecs"]), " ; ".join(r["echecs"][:5])))
            with open(os.path.join(en_cours, "manifeste.json"), encoding="utf-8") as f:
                nomme = json.load(f).get("fabrique", {}).get("commit")
            if not isinstance(nomme, str) or not COMMIT.fullmatch(nomme):
                raise TheatreErreur("le manifeste ne porte pas un fabrique.commit de 40 hexadécimaux minuscules : %r" % (nomme,))
            progres.etape("placement de la sortie")
            try:
                os.replace(en_cours, sortie)
            except OSError as e:
                if e.errno == errno.EXDEV:
                    raise TheatreErreur("--travail et --sortie ne sont pas sur le même système de fichiers : %s" % e)
                raise
            progres.etape("terminé")
            return res
    finally:
        vider(travail)
        restes = sorted(os.listdir(travail))
        if restes:
            # même après un placement réussi : un dossier de travail qui garde des restes est un échec
            raise TheatreErreur("--travail n'est pas vide après le nettoyage (%d entrées : %s)"
                                % (len(restes), ", ".join(restes[:5])))
