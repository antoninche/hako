/**
 * Images du prototype de la box et leurs textes : la galerie de la page
 * « La box » et l'image d'ouverture de l'accueil.
 *
 * Ce sont des images du modèle 3D du prototype, dessiné par l'équipe : des
 * images de synthèse, jamais des photos. Chaque légende le dit.
 * Les fichiers PNG viennent de scripts/prototype/prepare.mjs (captures
 * nettoyées et cadrées) ; Astro en tire des versions AVIF et WebP.
 *
 * Pour chaque vue :
 * - alt : ce que montre l'image, pour les personnes qui ne la voient pas
 *   (les lecteurs d'écran le lisent à sa place). Seulement ce qui se voit, et
 *   sans redire la légende : elle est lue juste après ;
 * - title : le nom de la vue, en tête de légende ;
 * - caption : la suite de la légende, sous l'image. Comme sur la page
 *   « La box », un paragraphe est une liste de morceaux : du texte, une
 *   information manquante ou un mot japonais.
 * Une information encore inconnue s'écrit todo('ce qui manque', '[texte
 * provisoire]') : elle s'affiche surlignée en jaune et `npm run todos` la
 * recense dans TODO.md.
 * Typographie : apostrophe ’, espaces insécables avant « : » et à l'intérieur
 * des guillemets « ».
 */
import type { ImageMetadata } from 'astro';

import arriere from '../assets/prototype/vue-arriere.png';
import interieur from '../assets/prototype/vue-interieur.png';
import troisQuarts from '../assets/prototype/vue-trois-quarts.png';
import { company } from '../data/entreprise';
import { pricing } from '../data/tarifs';
import { findStorage } from '../lib/tarifs/pricing';
import type { Maybe } from '../lib/todo';
import type { Paragraph } from './la-box';

export interface PrototypeView {
  readonly image: ImageMetadata;
  readonly alt: string;
  readonly title: string;
  readonly caption: Paragraph;
  /**
   * true : le haut et le bas de l'image ne montrent que le fond de studio.
   * L'image peut alors se poser dans un panneau plus haut qu'elle (voir
   * PrototypeFigure, option float). Sur la vue de dessus, l'ombre touche le
   * bord haut : false. scripts/prototype/prepare.mjs affiche ces bandes de fond.
   */
  readonly backdropAtTopAndBottom: boolean;
}

/** Une finition de la box, affichée sous la galerie. */
export interface PrototypeDetail {
  readonly label: string;
  readonly value: Maybe<string>;
}

/**
 * Fin commune à toutes les légendes : ce sont des images de synthèse, pas des
 * photos. Les images viennent du modèle 3D de la box, sur le fond crème du
 * site : recadrées sur la box, leurs bords fondus dans ce crème.
 */
const synthesis = ' Visuel non contractuel.';

/** Capacité de stockage incluse (src/data/tarifs.ts). */
const includedStorageLabel = findStorage(pricing, pricing.includedStorage).label;

export const prototypeViews = {
  troisQuarts: {
    image: troisQuarts,
    backdropAtTopAndBottom: true,
    alt: 'Un boîtier crème aux angles arrondis, vu de trois quarts, posé sur un socle brun. Sur le dessus, le kanji 箱 en relief ; sur la face avant, le mot HAKO ; sur le côté, des fentes d’aération et un bouton.',
    title: 'De trois quarts',
    caption: [
      'Le kanji ',
      { ja: company.kanji },
      ' sur le dessus, le mot HAKO sur la face avant.',
      synthesis,
    ],
  },
  arriere: {
    image: arriere,
    backdropAtTopAndBottom: true,
    alt: 'Le boîtier vu de dos. Sur la petite face, trois grandes ouvertures pour les prises ; sur la grande face, des fentes d’aération et de petites ouvertures.',
    title: 'De dos',
    caption: ['Les prises et les fentes d’aération.', synthesis],
  },
  interieur: {
    image: interieur,
    backdropAtTopAndBottom: true,
    alt: 'Le boîtier ouvert sur le côté : à l’intérieur, une carte verte surmontée d’un refroidisseur, posée au-dessus d’une carte noire, sur le socle brun.',
    title: 'À l’intérieur',
    caption: [
      `Le petit ordinateur et son ventilateur, au-dessus du disque de ${includedStorageLabel}.`,
      synthesis,
    ],
  },
} as const satisfies Record<string, PrototypeView>;

export const prototype = {
  /** Section de la page « La box ». */
  gallery: {
    id: 'en-images',
    title: 'La box, sous tous les angles',
    intro:
      'Une coque crème aux angles doux, posée sur un socle brun. Discrète à côté de votre box internet.',
    views: [prototypeViews.troisQuarts, prototypeViews.arriere, prototypeViews.interieur],
    /** Les finitions choisies par l'équipe. */
    details: [
      { label: 'Teinte du boîtier', value: 'Blanc perlé (référence de couleur RAL 1013)' },
      { label: 'Socle', value: 'Brun foncé, imprimé en 3D dans une matière qui contient du bois' },
    ] satisfies readonly PrototypeDetail[],
  },

  /**
   * Image d'ouverture de l'accueil, sur toute la largeur. Sa légende dit
   * seulement que c'est un visuel : le texte de remplacement (alt) dit tout
   * ce qui se voit.
   */
  hero: {
    view: prototypeViews.troisQuarts,
    alt: 'La box HAKO : un boîtier crème aux angles arrondis, posé sur un socle brun, avec le kanji 箱 en relief sur le dessus et le mot HAKO sur la face avant.',
    caption: ['Visuel non contractuel.'] satisfies Paragraph,
  },
} as const;
