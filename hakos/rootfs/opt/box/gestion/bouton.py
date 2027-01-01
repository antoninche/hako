"""Bouton de la box (décision 4 du lot 5) : un appui ouvre, pendant 10 minutes, un nouveau mot de passe
pour la personne responsable qui a oublié le sien, box en main.

Le Pi 5 a un bouton d'alimentation. Sous Raspberry Pi OS Lite, un appui lance l'arrêt (documentation
de Raspberry Pi). Le noyau le présente comme une touche KEY_POWER d'un périphérique d'entrée, que
systemd-logind transforme en arrêt : HakOS le lui retire (logind.conf.d/hakos-bouton.conf,
HandlePowerKey=ignore). Un appui long force toujours l'arrêt : c'est le circuit d'alimentation du Pi,
que le système ne voit pas. Pour éteindre proprement, « Ma HAKO » a « Éteindre ».

Ce fil lit les évènements de chaque périphérique d'entrée qui a la touche KEY_POWER (lue dans
/sys/class/input/event*/device/capabilities/key), sans bibliothèque en plus. Il revient voir toutes
les 30 s si un périphérique est apparu ou a disparu. L'appui est daté avec CLOCK_BOOTTIME : ni un
changement d'heure, ni une mise en veille ne prolongent la fenêtre. Rien n'est écrit sur le disque :
un redémarrage du service ou de la box referme la fenêtre.

Pas essayé sur un vrai Pi 5 : le nom du périphérique n'est pas cherché, seule compte la touche.
"""

import os
import select
import struct
import threading
import time
from pathlib import Path

KEY_POWER = 116                  # linux/input-event-codes.h
EV_KEY = 1
APPUI = 1                        # valeur d'un évènement EV_KEY : 1 appui, 0 relâché, 2 répétition
# struct input_event sur arm64 (et x86_64) : timeval (deux long de 8 octets), type, code (u16), value (s32).
EVENEMENT = struct.Struct('qqHHi')
FENETRE = 10 * 60                # secondes
REVUE = 30                       # secondes entre deux recherches des périphériques
ENTREES = Path('/sys/class/input')


def maintenant_boot():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def a_la_touche(masque, code=KEY_POWER):
    """Vrai si le masque de capabilities/key (mots hexadécimaux, le plus fort d'abord) contient code.

    Chaque mot fait la taille d'un long du noyau : 64 bits sur arm64. Un masque illisible rend Faux.
    """
    mots = masque.split()
    if not mots:
        return False
    try:
        valeurs = [int(mot, 16) for mot in reversed(mots)]
    except ValueError:
        return False
    rang, bit = divmod(code, 64)
    return rang < len(valeurs) and bool(valeurs[rang] >> bit & 1)


def peripheriques(racine=ENTREES):
    """Chemins /dev/input/eventN des périphériques qui ont KEY_POWER."""
    trouves = []
    try:
        entrees = sorted(racine.glob('event*'))
    except OSError:
        return trouves
    for entree in entrees:
        try:
            masque = (entree / 'device' / 'capabilities' / 'key').read_text(encoding='ascii')
        except (OSError, UnicodeDecodeError):
            continue
        if a_la_touche(masque):
            trouves.append(f'/dev/input/{entree.name}')
    return trouves


def appuis(donnees):
    """Nombre d'appuis sur KEY_POWER dans des octets lus (évènements entiers seulement)."""
    nombre = 0
    taille = EVENEMENT.size
    for debut in range(0, len(donnees) - len(donnees) % taille, taille):
        _, _, genre, code, valeur = EVENEMENT.unpack_from(donnees, debut)
        if genre == EV_KEY and code == KEY_POWER and valeur == APPUI:
            nombre += 1
    return nombre


class Bouton:
    """La fenêtre du nouveau mot de passe. ouverte(), reste(), consommer() : sûres entre les fils."""

    def __init__(self, journal, horloge=maintenant_boot, racine=ENTREES, fenetre=FENETRE):
        self.journal = journal
        self.horloge = horloge
        self.racine = racine
        self.fenetre = fenetre
        self._verrou = threading.Lock()
        self._appui = None              # heure (CLOCK_BOOTTIME) du dernier appui, None sans appui
        self._ouverts = {}              # chemin → descripteur

    # --- La fenêtre ---

    def appuyer(self):
        """Un appui : la fenêtre s'ouvre (ou repart pour 10 minutes)."""
        with self._verrou:
            self._appui = self.horloge()
        self.journal('bouton de la box : nouveau mot de passe de la personne responsable possible '
                     f'pendant {self.fenetre // 60} minutes')

    def reste(self):
        """Secondes restantes de la fenêtre, 0 si elle est fermée."""
        with self._verrou:
            if self._appui is None:
                return 0
            reste = self._appui + self.fenetre - self.horloge()
        return max(0, int(reste))

    def ouverte(self):
        return self.reste() > 0

    def consommer(self, appui_vu):
        """Referme la fenêtre si elle vient toujours de l'appui vu (un nouvel appui en rouvre une)."""
        with self._verrou:
            if self._appui == appui_vu:
                self._appui = None

    def appui(self):
        with self._verrou:
            return self._appui

    # --- Le fil qui lit le bouton ---

    def _revoir(self):
        voulus = set(peripheriques(self.racine))
        for chemin in set(self._ouverts) - voulus:
            self._fermer(chemin)
        for chemin in voulus - set(self._ouverts):
            try:
                self._ouverts[chemin] = os.open(chemin, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
            except OSError as erreur:
                self.journal(f'bouton de la box : {chemin} illisible ({type(erreur).__name__})')
            else:
                self.journal(f'bouton de la box : lu sur {chemin}')

    def _fermer(self, chemin):
        descripteur = self._ouverts.pop(chemin, None)
        if descripteur is not None:
            try:
                os.close(descripteur)
            except OSError:
                pass

    def boucle(self, fin):
        """Lit le bouton jusqu'à fin (threading.Event)."""
        prochaine = 0.0
        while not fin.is_set():
            if time.monotonic() >= prochaine:
                self._revoir()
                prochaine = time.monotonic() + REVUE
            descripteurs = list(self._ouverts.values())
            if not descripteurs:
                fin.wait(min(REVUE, max(0.1, prochaine - time.monotonic())))
                continue
            try:
                prets, _, _ = select.select(descripteurs, [], [], 1.0)
            except (OSError, ValueError):
                prets = []
                prochaine = 0.0
            for descripteur in prets:
                chemin = next((c for c, d in self._ouverts.items() if d == descripteur), None)
                try:
                    donnees = os.read(descripteur, EVENEMENT.size * 64)
                except BlockingIOError:
                    continue
                except OSError:
                    donnees = b''
                if not donnees:
                    # Périphérique parti : revu au prochain tour.
                    if chemin is not None:
                        self._fermer(chemin)
                    continue
                if appuis(donnees):
                    self.appuyer()
        for chemin in list(self._ouverts):
            self._fermer(chemin)

    def demarrer(self, fin):
        fil = threading.Thread(target=self.boucle, args=(fin,), name='bouton', daemon=True)
        fil.start()
        return fil
