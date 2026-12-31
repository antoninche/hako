/**
 * Tarifs et options : la seule source des prix du site. Rien n'est encore en
 * vente : ce sont les prix prévus au lancement (le site le dit, voir
 * launch.plannedPrice dans src/data/faits.ts).
 *
 * La page Offres, l'accueil et la FAQ lisent tous ce fichier.
 * Une valeur `null` veut dire « pas encore décidé » : le site affiche alors
 * automatiquement un repère jaune à la place, et `npm run todos` la recense
 * grâce au commentaire « // TODO: » écrit sur la même ligne.
 *
 * Pour fixer un prix, remplacez `null` par le nombre (en euros, sans espace ni
 * symbole) et supprimez le commentaire TODO de la ligne. Exemple :
 *   extraEur: null, // TODO: supplément de l'option 2 To
 * devient
 *   extraEur: 90,
 */

export type OfferId = 'home' | 'pro';
export type StorageId = '1to' | '2to' | '4to';

export interface Subscription {
  /** Montant mensuel en euros. */
  readonly monthlyEur: number;
  /** « TTC », « HT »… ; null = à confirmer. */
  readonly taxStatus: string | null;
  /** Durée d'engagement, en clair (ex. « 12 mois ») ; null = à décider. */
  readonly commitment: string | null;
  /** Délai de réponse garanti du support prioritaire ; null = à décider. */
  readonly responseTime: string | null;
  /** Ce que couvre le montant, en clair (ex. « par box, et non par personne »). */
  readonly scope?: string;
}

export interface Offer {
  readonly id: OfferId;
  /** Nom du produit, affiché tel quel. */
  readonly name: string;
  /** À qui s'adresse l'offre, en quelques mots. */
  readonly audience: string;
  /** Prix d'achat unique, en euros. */
  readonly priceEur: number;
  /** Stockage compris dans le prix d'achat. */
  readonly includedStorage: StorageId;
  /** Vrai si l'on peut choisir plus grand à l'achat (suppléments de pricing.storage). */
  readonly moreStorage: boolean;
  /** Disque de copie de secours fourni avec la box, capacité affichée ; absent = aucun. */
  readonly backupDisk?: string;
  /** « TTC », « HT »… ; null = à confirmer. */
  readonly taxStatus: string | null;
  /** Abonnement d'assistance, seulement pour les offres qui en ont un. */
  readonly subscription?: Subscription;
  /** Durée des mises à jour de sécurité du système incluses (offre sans abonnement). */
  readonly securityUpdates?: string | null;
  /** Tarif d'une intervention de service après-vente, en euros. */
  readonly afterSalesRateEur?: number | null;
  /** Statut de TVA de ce tarif : « TTC », « HT »… ; null = à confirmer. */
  readonly afterSalesTaxStatus?: string | null;
}

export interface StorageOption {
  readonly id: StorageId;
  /** Capacité affichée, par exemple « 1 To » (l'espace avant To est insécable : U+00A0). */
  readonly label: string;
  /** Supplément en euros (0 = inclus) ; null = prix à décider. */
  readonly extraEur: number | null;
}

export interface Pricing {
  readonly currency: 'EUR';
  readonly offers: Readonly<Record<OfferId, Offer>>;
  /** Capacités proposées à l'achat de Hako Home, et leur supplément sur son prix. */
  readonly storage: readonly StorageOption[];
  /** Stockage de la box de base, Hako Home (celui que décrivent La box et l'accueil). */
  readonly includedStorage: StorageId;
}

export const pricing: Pricing = {
  currency: 'EUR',
  offers: {
    home: {
      id: 'home',
      name: 'Hako Home',
      audience: 'Pour les familles',
      priceEur: 750,
      taxStatus: 'TTC',
      includedStorage: '1to',
      moreStorage: true,
      securityUpdates: '5 ans, renouvelables',
      afterSalesRateEur: 100,
      afterSalesTaxStatus: 'TTC',
    },
    pro: {
      id: 'pro',
      name: 'Hako Pro',
      audience: 'Pour les petites entreprises',
      // Prix adoptés par l'équipe le 30/12/2026 (rapport « Hako Pro et prix par stockage ») :
      // en hors taxes, un SSD de 2 To et un disque de secours de 2 To compris.
      priceEur: 1100,
      taxStatus: 'HT',
      includedStorage: '2to',
      moreStorage: false,
      backupDisk: '2 To',
      // Hors taxes comme le reste de la Pro (décision du 31/12/2026).
      afterSalesRateEur: 100,
      afterSalesTaxStatus: 'HT',
      subscription: {
        monthlyEur: 35,
        taxStatus: 'HT',
        commitment: '2 ans',
        scope: 'par box, et non par personne',
        // Affiché après « réponse garantie sous » : « sous 48 h ».
        responseTime: '48 h',
      },
    },
  },
  storage: [
    { id: '1to', label: '1 To', extraEur: 0 },
    { id: '2to', label: '2 To', extraEur: 200 },
    { id: '4to', label: '4 To', extraEur: 600 },
  ],
  includedStorage: '1to',
};
