/**
 * Faits partagés : ce que plusieurs pages disent, écrit une seule fois.
 *
 * Le lancement à venir, l'accès depuis l'extérieur de la maison, la copie
 * de secours, les offres qui comprennent le déménageur, le paiement, la
 * garantie, la phrase qui explique le nom, et ce qui s'affiche à la place
 * d'un prix pas encore fixé. L'accueil, les pages Offres, La box, Notre
 * engagement, Tutoriels et la FAQ lisent tous ce fichier : un même fait s'y lit de la même façon, et une information
 * manquante n'est recensée qu'une fois dans TODO.md.
 *
 * - Une information encore inconnue s'écrit todo('ce qui manque', '[texte
 *   provisoire]') : le site l'affiche surlignée en jaune. Pour la renseigner,
 *   remplacez tout l'appel todo(…) par le texte entre apostrophes droites.
 * - Dans la FAQ (src/content/faq/), ces repères s'écrivent <Detail of="…" />
 *   (liste dans src/components/faq/Detail.astro) ; les réponses reprennent
 *   les mêmes mots que les phrases ci-dessous.
 * - Les prix restent dans src/data/tarifs.ts. Ici, seulement ce qui
 *   s'affiche à leur place tant qu'ils valent null (missingPrice).
 *
 * Typographie : apostrophe ’, espaces insécables avant « : » et à l'intérieur
 * des guillemets « ». Un texte provisoire court (« [à confirmer] ») a une
 * espace insécable après « à », pour ne pas se couper en fin de ligne.
 */
import { missing } from '../lib/texte/inline.ts';
import { formatList } from '../lib/format.ts';
import { type TodoValue } from '../lib/todo.ts';
import { company } from './entreprise.ts';
import { pricing, type Offer, type OfferId, type StorageOption } from './tarifs.ts';

/** Morceaux d'une phrase mis bout à bout : du texte, ou une information manquante. */
export type FactText = readonly (string | TodoValue)[];

/* ---------- Lancement ---------- */

/**
 * Rien n'est encore en vente, ni Hako Home ni Hako Pro : on peut seulement
 * s'inscrire sur la liste d'attente (/bientot/ et /bientot/pro/). Les deux
 * offres portent l'étiquette « Bientôt » (src/components/SoonBadge.astro, la
 * même que celle des tutoriels à venir) : cartes de l'accueil et de la page
 * Offres, tableau comparatif. Le mot est « bientôt », jamais « bêta ».
 */
export const launch = {
  /** Étiquette écrite à côté du nom des offres. */
  label: 'Bientôt',
  sentence: 'HAKO n’est pas encore en vente. Inscrivez-vous : vous serez prévenu dès le lancement.',
  /** Les prix de src/data/tarifs.ts sont ceux prévus au lancement. */
  plannedPrice: 'Prix prévu au lancement : il peut encore changer.',
} as const;

/* ---------- Accès depuis l'extérieur de la maison ---------- */

/**
 * Hako Home : aucun port ouvert, donc pas d'accès depuis l'extérieur de la
 * maison. Ce n'est pas prévu : c'est un choix de sécurité de l'équipe. Les
 * pages écrivent ces phrases dans cet ordre : la raison, la contrepartie, puis
 * ce choix. Hako Pro seule aura un tunnel (décision du 30/12/2026, voir
 * proRemoteAccess).
 */
export const remoteAccess = {
  reason:
    'Aucun port n’est ouvert vers internet (un port, c’est une porte d’entrée vers la box) : vos données ne quittent pas la maison.',
  consequence:
    'La contrepartie : vous ne pouvez pas accéder à vos données depuis l’extérieur de la maison.',
  choice:
    'Pour Hako Home, ce n’est pas prévu : c’est un choix de sécurité. Seule Hako Pro proposera un accès depuis l’extérieur, par un tunnel chiffré réservé à l’équipe.',
} as const;

/**
 * Hako Pro : accès de l'équipe depuis l'extérieur par un tunnel WireGuard, si
 * le client le veut (décision du 30/12/2026). Au futur tant que HakOS ne
 * contient pas ce tunnel.
 */
export const proRemoteAccess =
  'Avec Hako Pro, si vous le voulez, votre équipe pourra ouvrir ses fichiers depuis l’extérieur, par un tunnel chiffré avec le logiciel libre WireGuard. Un seul port sera ouvert, et il ne répondra qu’aux téléphones et aux ordinateurs que vous aurez ajoutés. Quand quelqu’un quitte l’équipe, vous retirez son accès.';

/* ---------- Maintenance de Hako Pro ---------- */

/**
 * La maintenance à distance de Hako Pro : un tunnel WireGuard, ouvert par le
 * client (13 novembre 2026), qui donne à l'équipe la gestion de la box sans
 * les fichiers (30 décembre 2026). Repris par Notre engagement (« Zéro
 * accès »), la page Offres et la FAQ. Au futur tant que HakOS ne contient pas
 * ce tunnel.
 */
export const proMaintenance =
  'Pour Hako Pro, la maintenance à distance passera par un tunnel chiffré entre votre box et nous, avec le logiciel libre WireGuard. C’est vous qui l’ouvrirez, depuis la page de gestion de votre box, pour la durée de votre choix. Nous verrons l’état de la box, jamais vos photos ni vos fichiers, et tout ce que nous ferons sera écrit dans l’historique de la box. Sans votre accord, nous n’aurons aucun accès.';

/* ---------- Ouverture de Hako Pro ---------- */

/**
 * Hako Pro ouvrira après Hako Home (décision de l'équipe, 13 novembre 2026).
 * La carte de Hako Pro (accueil et page Offres) affiche cette phrase.
 */
export const proOpening = {
  /** L'offre qui ouvrira plus tard. */
  offer: 'pro',
  sentence: 'Hako Pro ouvrira après Hako Home.',
} as const satisfies { offer: OfferId; sentence: string };

/* ---------- Logiciels de la box ---------- */

/**
 * Page d'accueil de la box (http://hako.local) : licence GPL-3.0-or-later,
 * celle de tout le dépôt antoninche/hako, site et HakOS (décision des
 * fondateurs du 14/11). Page La box.
 */
export const homePageLicense = 'GNU GPL v3 ou version ultérieure';

/* ---------- Copie de secours ---------- */

/**
 * La copie sur un disque USB existe dans « Gérer ma HAKO », mais elle n'a été
 * essayée que dans une machine virtuelle et n'est pas dans HakOS 1.0.0 :
 * jamais présentée comme prête pour Hako Home. Hako Pro, qui ouvrira plus
 * tard, sera livrée avec un disque de secours (décision du 30/12/2026).
 */
const proBackupDisk = pricing.offers.pro.backupDisk ?? '';

export const backupCopy = {
  sentence: [
    'Avec Hako Home, la copie de secours sur un disque USB ne fait pas partie de la première version.',
  ] satisfies FactText,
  /** Conseil écrit juste après la phrase, là où l’on présente la box. */
  advice: 'En attendant, gardez une autre copie de vos photos les plus précieuses.',
  /** Hako Pro : le disque de secours fourni. */
  pro: `Hako Pro sera livrée avec un disque de secours de ${proBackupDisk}\u00a0: la box y recopiera vos fichiers, et vous rappellera de le brancher s’il reste trop longtemps débranché.`,
} as const;

/* ---------- Le déménageur ---------- */

/**
 * D'où le déménageur rapatrie les photos et les fichiers (déménageurs de
 * HakOS, 29/12/2026). Les plus connus seulement : peu de noms, faciles à lire.
 */
export const moverSources = {
  photos: 'Google Photos ou iCloud',
  files: 'Google Drive, iCloud Drive, OneDrive, Dropbox ou un ancien disque dur',
} as const;

/**
 * Le déménageur : notre aide pour rapatrier vos photos et vos fichiers depuis
 * Google, Apple, Microsoft, Dropbox ou un ancien disque. Les offres qui le comprennent sont écrites ici, une
 * seule fois : les deux, l'équipe l'a confirmé. L'étiquette de l'accueil, les
 * cartes des offres (accueil et page Offres), le tableau comparatif, les
 * Tutoriels et la FAQ en découlent.
 */
const offersWithMover: readonly OfferId[] = ['home', 'pro'];

export const moverOffers = {
  /** Vrai si l'offre comprend le déménageur. */
  includes: (offer: OfferId): boolean => offersWithMover.includes(offer),
  /** Les offres qui le comprennent, en toutes lettres : « Hako Home et Hako Pro ». */
  names: formatList(offersWithMover.map((id) => pricing.offers[id].name)),
} as const;

/* ---------- Paiement ---------- */

/**
 * Rien n'est en vente : l'inscription sur la liste d'attente ne coûte rien.
 * La façon de payer sera décidée pour le lancement. Pages Offres et FAQ.
 */
export const noPayment = 'Rien à payer pour l’instant : le paiement arrivera au lancement.';

/* ---------- Garantie ---------- */

/**
 * Garantie commerciale d'un an (confirmée par l'équipe), au futur tant que
 * rien n'est vendu. Elle s'ajoutera à la garantie légale de conformité,
 * qu'elle ne remplace jamais : deux ans pour les particuliers, réparation ou
 * remplacement sans frais (Code de la consommation, articles L217-3 à
 * L217-12). Page Offres et FAQ.
 */
export const warranty = {
  sentence:
    'La box sera garantie un an par HAKO, en plus de la garantie légale de conformité : pour les particuliers, si la box a un défaut, deux ans de réparation ou de remplacement sans frais.',
} as const;

/* ---------- Prix pas encore fixés (null dans src/data/tarifs.ts) ---------- */

/**
 * Ce qui s'affiche à la place d'un prix ou d'une condition pas encore fixés.
 * Ces manques sont déjà recensés dans TODO.md grâce au commentaire
 * « // TODO: » de tarifs.ts : missing(…) ne les compte pas une seconde fois.
 */
export const missingPrice = {
  offerPrice: (offer: Offer): TodoValue => missing(`Prix de ${offer.name}`, '[prix]'),
  taxStatus: (offer: Offer): TodoValue =>
    missing(`Préciser si le prix de ${offer.name} est TTC ou HT`, '[TTC ou HT]'),
  subscriptionPrice: (offer: Offer): TodoValue =>
    missing(`Prix mensuel de l’abonnement ${offer.name}`, '[prix]'),
  subscriptionTax: (offer: Offer): TodoValue =>
    missing(`Préciser si l’abonnement de ${offer.name} est TTC ou HT`, '[TTC ou HT]'),
  commitment: (offer: Offer): TodoValue =>
    missing(`Durée d’engagement de l’abonnement ${offer.name}`, '[durée]'),
  responseTime: (offer: Offer): TodoValue =>
    missing(`Délai de réponse garanti du support prioritaire de ${offer.name}`, '[délai]'),
  securityUpdates: (offer: Offer): TodoValue =>
    missing(
      `Durée des mises à jour de sécurité du système comprises dans ${offer.name}`,
      '[durée]',
    ),
  afterSalesRate: (offer: Offer): TodoValue =>
    missing(`Tarif d’une intervention du service après-vente (${offer.name})`, '[tarif]'),
  afterSalesTax: (offer: Offer): TodoValue =>
    missing(`Préciser si le tarif d’intervention de ${offer.name} est TTC ou HT`, '[TTC ou HT]'),
  storageExtra: (option: StorageOption): TodoValue =>
    missing(`Supplément de l’option de stockage ${option.label}`, '[à confirmer]'),
} as const;

/* ---------- Le nom ---------- */

/**
 * La phrase qui explique le nom (company.nameMeaning, dans
 * src/data/entreprise.ts), coupée autour du kanji : l'accueil et la page
 * Notre engagement l'affichent avec le kanji lu en japonais (lang="ja").
 */
export const nameSentence = splitAroundKanji(company.nameMeaning, company.kanji);

function splitAroundKanji(sentence: string, kanji: string) {
  const at = sentence.indexOf(kanji);
  if (at === -1 || sentence.indexOf(kanji, at + kanji.length) !== -1) {
    throw new Error(
      `La phrase qui explique le nom (company.nameMeaning) doit contenir le kanji ${kanji} une seule fois.`,
    );
  }
  return {
    before: sentence.slice(0, at),
    kanji,
    after: sentence.slice(at + kanji.length),
  } as const;
}
