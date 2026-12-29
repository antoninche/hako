/**
 * Textes de la page « Contact et équipe » (/contact/).
 *
 * Les coordonnées (e-mail, réseaux sociaux), la zone
 * d’intervention et l’équipe (noms, portraits, présentations) viennent de
 * src/data/entreprise.ts : elles se renseignent là-bas, une seule fois pour
 * tout le site. Ici, seulement les phrases propres à cette page.
 *
 * Une information encore inconnue s’écrit todo('ce qui manque', '[texte
 * provisoire]') : le site l’affiche surlignée en jaune et `npm run todos`
 * la recense dans TODO.md. Pour la renseigner, remplacez tout l’appel
 * todo(…) par la phrase entre apostrophes droites.
 */
import { routes, type NavLink } from '../data/navigation';

export interface ContactPageCopy {
  readonly title: string;
  /** Résumé pour les moteurs de recherche (150 caractères environ). */
  readonly description: string;
  readonly intro: string;
  readonly reach: {
    readonly title: string;
    readonly emailLabel: string;
    /** Renvoi vers la liste d’attente : rien n’est encore en vente. */
    readonly waitlist: {
      readonly title: string;
      readonly text: string;
      readonly link: NavLink;
    };
  };
  readonly team: {
    readonly title: string;
    readonly intro: string;
    /** Texte du lien vers le profil LinkedIn de chaque personne. */
    readonly linkedinLabel: string;
  };
  readonly area: {
    readonly title: string;
    /** Début de la phrase sur ce que nous proposons hors de la zone. */
    readonly outsideLabel: string;
    readonly remote: string;
  };
  readonly social: {
    readonly title: string;
    readonly text: string;
    readonly link: NavLink;
  };
}

export const contactPage: ContactPageCopy = {
  title: 'Contact et équipe',
  description:
    'Écrire à HAKO, et faire connaissance avec l’équipe : trois étudiants en Provence, qui installeront votre box chez vous.',
  intro:
    'Pour toute question sur la box ou sur la liste d’attente, écrivez-nous. Nous sommes trois étudiants, en Provence.',

  reach: {
    title: 'Nous joindre',
    emailLabel: 'Par e-mail',
    waitlist: {
      title: 'Être prévenu du lancement',
      text: 'HAKO n’est pas encore en vente. Inscrivez-vous sur la liste d’attente : nous vous écrirons au lancement.',
      link: { label: 'S’inscrire', href: routes.waitlist },
    },
  },

  team: {
    title: 'L’équipe',
    intro:
      'Trois étudiants, chacun responsable d’un domaine. C’est nous qui assemblerons votre box, l’installerons chez vous et répondrons à vos questions.',
    linkedinLabel: 'Profil LinkedIn',
  },

  area: {
    title: 'Où nous intervenons',
    outsideLabel: 'Hors de cette zone',
    remote: 'Une fois la box installée, nous pouvons aussi vous aider par appel vidéo.',
  },

  social: {
    title: 'Tutoriels vidéo',
    // Au futur tant qu’aucune vidéo n’est en ligne (voir src/content/tutoriels.ts),
    // au présent ensuite : « Nos tutoriels vidéo sont publiés sur… ».
    text: 'Nos tutoriels vidéo seront publiés sur YouTube.',
    link: { label: 'Voir les tutoriels', href: routes.tutorials },
  },
};
