"""Glyphes MapLibre (PBF, SDF 24 px) fabriqués depuis les polices TrueType du dépôt : sans Node, sans fontnik."""
import os
import unicodedata

import numpy as np
from PIL import ImageFont
from fontTools.ttLib import TTFont
from scipy import ndimage

TAILLE = 24            # pixels d'une em
TAMPON = 3             # marge du SDF autour du glyphe
RAYON = 8.0
COUPURE = 0.25
ASCENDANT = 26         # constante du décalage vertical (comme les piles de glyphes habituelles de MapLibre)
PLAGES = tuple((i, i + 255) for i in range(0, 1280, 256))          # 0-255 ... 1024-1279
POLICES = (("Special Elite", "SpecialElite-Regular.ttf"), ("JetBrains Mono", "JetBrainsMono-Regular.ttf"))
# la pile des noms : chaque glyphe vient de Special Elite s'il l'a, sinon de JetBrains Mono. Le dossier porte le nom exact
# que MapLibre demande pour "text-font": ["Special Elite", "JetBrains Mono"] (les noms de la pile joints par une virgule).
PILE_NOMS = ("Special Elite", "JetBrains Mono")
NOM_PILE = ",".join(PILE_NOMS)
# l'habit `tpc` : une pile par police, au SDF suréchantillonné (à 24 px, les grands chiffres sortent en escalier)
POLICES_TPC = (("Archivo SemiBold", "Archivo-SemiBold.ttf"), ("Archivo Medium", "Archivo-Medium.ttf"),
               ("Archivo Medium Italic", "Archivo-MediumItalic.ttf"), ("Jost SemiBold", "Jost-SemiBold.ttf"))
PILES_NOMS_TPC = ("Archivo SemiBold", "Archivo Medium")        # les piles des noms : un nom s'écrit si chacune le couvre
PILE_AERO_TPC = "Jost SemiBold"                                # la pile des noms d'aérodrome
SURECHANTILLON = 8


def _varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _zigzag(n):
    return (n << 1) ^ (n >> 63) if n < 0 else n << 1


def _champ_varint(num, val):
    return _varint(num << 3 | 0) + _varint(val)


def _champ_octets(num, data):
    return _varint(num << 3 | 2) + _varint(len(data)) + data


def _glyphe_pb(code, bitmap, larg, haut, gauche, haut_px, avance):
    g = _champ_varint(1, code)
    if bitmap is not None:
        g += _champ_octets(2, bitmap)
    g += _champ_varint(3, larg) + _champ_varint(4, haut) + _champ_varint(5, _zigzag(gauche))
    g += _champ_varint(6, _zigzag(haut_px)) + _champ_varint(7, avance)
    return g


def sdf(masque):
    """Distance signée (positive hors du glyphe) en pixels, puis octets comme fontnik."""
    dedans = masque > 127
    d_hors = ndimage.distance_transform_edt(~dedans)
    d_dans = ndimage.distance_transform_edt(dedans)
    d = np.where(dedans, -(d_dans - 0.5), d_hors - 0.5)
    v = 255.0 * (1.0 - (d / RAYON + COUPURE))
    return np.clip(np.rint(v), 0, 255).astype("uint8")


def glyphe(font, code):
    ch = chr(code)
    avance = int(round(font.getlength(ch)))
    masque = font.getmask(ch, mode="L")
    larg, haut = masque.size
    if larg == 0 or haut == 0:
        return _glyphe_pb(code, None, 0, 0, 0, 0, avance)
    gauche, haut_px, _, _ = font.getbbox(ch, anchor="ls")          # relatif à la ligne de base, y vers le bas
    arr = np.array(masque, dtype="uint8").reshape(haut, larg)
    pad = np.zeros((haut + 2 * TAMPON, larg + 2 * TAMPON), dtype="uint8")
    pad[TAMPON:TAMPON + haut, TAMPON:TAMPON + larg] = arr
    octets = sdf(pad)
    return _glyphe_pb(code, octets.tobytes(), larg, haut, gauche, -haut_px - ASCENDANT, avance)


def glyphe_surech(grande, font, code, s=SURECHANTILLON):
    """Comme `glyphe`, la distance signée calculée sur un dessin `s` fois plus grand puis moyennée."""
    ch = chr(code)
    avance = int(round(font.getlength(ch)))
    gauche, haut_px, droite, bas = grande.getbbox(ch, anchor="ls")
    if droite <= gauche or bas <= haut_px:
        return _glyphe_pb(code, None, 0, 0, 0, 0, avance)
    x0, y0, x1, y1 = gauche // s, haut_px // s, -(-droite // s), -(-bas // s)
    larg, haut = x1 - x0, y1 - y0
    m = grande.getmask(ch, mode="L")
    a = np.array(m, dtype="uint8").reshape(m.size[1], m.size[0])
    pad = np.zeros(((haut + 2 * TAMPON) * s, (larg + 2 * TAMPON) * s), dtype="uint8")
    oy, ox = TAMPON * s + (haut_px - y0 * s), TAMPON * s + (gauche - x0 * s)
    pad[oy:oy + a.shape[0], ox:ox + a.shape[1]] = a
    dedans = pad > 127
    d = np.where(dedans, -(ndimage.distance_transform_edt(dedans) - 0.5), ndimage.distance_transform_edt(~dedans) - 0.5) / s
    d = d.reshape(haut + 2 * TAMPON, s, larg + 2 * TAMPON, s).mean(axis=(1, 3))
    v = np.clip(np.rint(255.0 * (1.0 - (d / RAYON + COUPURE))), 0, 255).astype("uint8")
    return _glyphe_pb(code, v.tobytes(), larg, haut, x0, -y0 - ASCENDANT, avance)


class Police:
    """Une police du dépôt : le dessin des glyphes et la table des caractères qu'elle porte."""

    def __init__(self, dossier_polices, fichier):
        self.chemin = os.path.join(dossier_polices, fichier)
        self.font = ImageFont.truetype(self.chemin, TAILLE, layout_engine=ImageFont.Layout.BASIC)
        self.cmap = TTFont(self.chemin).getBestCmap()
        self._cache = {}

    def glyphe(self, code):
        if code not in self._cache:
            self._cache[code] = glyphe(self.font, code)
        return self._cache[code]


def charger_polices(dossier_polices):
    return {nom: Police(dossier_polices, fichier) for nom, fichier in POLICES}


class PoliceSurech(Police):
    """Une police de l'habit `tpc` : le même dessin, au SDF suréchantillonné."""

    def __init__(self, dossier_polices, fichier):
        super().__init__(dossier_polices, fichier)
        self.grande = ImageFont.truetype(self.chemin, TAILLE * SURECHANTILLON, layout_engine=ImageFont.Layout.BASIC)

    def glyphe(self, code):
        if code not in self._cache:
            self._cache[code] = glyphe_surech(self.grande, self.font, code)
        return self._cache[code]


def charger_polices_tpc(dossier_polices):
    return {nom: PoliceSurech(dossier_polices, fichier) for nom, fichier in POLICES_TPC}


def nom_aerodrome_tpc(polices, nom):
    """Le nom d'un aérodrome tel que l'habit `tpc` l'écrit : en capitales ; un caractère que Jost n'a pas s'écrit sans son
    accent (décomposition NFKD, les signes diacritiques retirés). None s'il manque encore un caractère."""
    cmap = polices[PILE_AERO_TPC].cmap
    out = []
    for c in nom.upper():
        if ord(c) not in cmap:
            c = "".join(d for d in unicodedata.normalize("NFKD", c) if not unicodedata.combining(d))
            if any(ord(d) not in cmap for d in c):
                return None
        out.append(c)
    return "".join(out).strip() or None


def couvre_tpc(polices, texte):
    """Un nom s'écrit dans l'habit `tpc` si chacune des piles des noms a tous ses caractères."""
    return all(pile_couvre(polices, texte, (n,)) for n in PILES_NOMS_TPC)


def pile_couvre(polices, texte, pile=PILE_NOMS):
    """Un texte s'écrit avec la pile si chaque caractère est dans au moins une de ses polices."""
    return all(any(ord(c) in polices[n].cmap for n in pile) for c in texte)


def plages_de(polices, pile):
    """Les plages de 256 codes à écrire pour une pile : celles du cadrage (0-255 à 1024-1279) et toutes celles où
    une des polices a un glyphe : aucune plage demandée par MapLibre pour un texte écrit ne reste sans réponse."""
    blocs = {d // 256 for d, _ in PLAGES}
    for n in pile:
        blocs |= {code // 256 for code in polices[n].cmap}
    return tuple((b * 256, b * 256 + 255) for b in sorted(blocs))


def fabriquer_plage_pile(polices, pile, debut, fin):
    """Le contenu d'un fichier `<début>-<fin>.pbf` pour une pile : par code, le glyphe de la première police qui l'a."""
    corps = b""
    for code in range(debut, fin + 1):
        for n in pile:
            if code in polices[n].cmap:
                corps += _champ_octets(3, polices[n].glyphe(code))
                break
    nom = ",".join(pile)
    p = _champ_octets(1, nom.encode("utf-8")) + _champ_octets(2, ("%d-%d" % (debut, fin)).encode()) + corps
    return _champ_octets(1, p)


def fabriquer_plage(ttf, nom, debut, fin):
    """Le contenu d'un fichier `<début>-<fin>.pbf` d'une police seule (un fichier TrueType)."""
    font = ImageFont.truetype(ttf, TAILLE, layout_engine=ImageFont.Layout.BASIC)
    cmap = TTFont(ttf).getBestCmap()
    corps = b""
    for code in range(debut, fin + 1):
        if code in cmap:
            corps += _champ_octets(3, glyphe(font, code))
    pile = _champ_octets(1, nom.encode("utf-8")) + _champ_octets(2, ("%d-%d" % (debut, fin)).encode()) + corps
    return _champ_octets(1, pile)


def fabriquer_glyphes(dossier_polices, sortie, polices=None):
    """Écrit glyphs/<pile>/<début>-<fin>.pbf pour Special Elite, JetBrains Mono (la grille) et la pile composée des noms ;
    rend la liste des chemins écrits."""
    polices = polices or charger_polices(dossier_polices)
    ecrits = []
    piles = [(("Special Elite",), PLAGES), (("JetBrains Mono",), PLAGES), (PILE_NOMS, plages_de(polices, PILE_NOMS))]
    return _ecrire_piles(polices, piles, sortie, ecrits)


def fabriquer_glyphes_tpc(dossier_polices, sortie, polices=None):
    """Écrit glyphs/<police>/<début>-<fin>.pbf pour les quatre piles de l'habit `tpc`."""
    polices = polices or charger_polices_tpc(dossier_polices)
    return _ecrire_piles(polices, [((n,), plages_de(polices, (n,))) for n, _ in POLICES_TPC], sortie, [])


def _ecrire_piles(polices, piles, sortie, ecrits):
    for pile, plages in piles:
        d = os.path.join(sortie, "glyphs", ",".join(pile))
        os.makedirs(d, exist_ok=True)
        for debut, fin in plages:
            data = fabriquer_plage_pile(polices, pile, debut, fin)
            p = os.path.join(d, "%d-%d.pbf" % (debut, fin))
            with open(p, "wb") as f:
                f.write(data)
            ecrits.append(p)
    return ecrits
