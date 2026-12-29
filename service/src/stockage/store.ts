/**
 * Stockage des listes : toutes les requêtes SQL du service sont ici.
 *
 * Elles passent par une petite interface Db, que fournissent D1 (d1.ts, en
 * ligne) et SQLite (sqlite.ts, pour les essais). Le SQL est le même partout :
 * D1 est du SQLite. Pour changer de base, il suffit d'écrire un autre Db.
 */
import {
  CONSENT_FIELD,
  FIELD_RULES,
  LISTS,
  type ListId,
} from '../../../site/src/lib/liste/regles.ts';

export type SqlValue = string | number | null;

/** Accès minimal à une base SQLite. */
export interface Db {
  /** Exécute une requête et renvoie le nombre de lignes modifiées. */
  run(sql: string, params?: readonly SqlValue[]): Promise<number>;
  first<T>(sql: string, params?: readonly SqlValue[]): Promise<T | null>;
  all<T>(sql: string, params?: readonly SqlValue[]): Promise<T[]>;
}

export type Status = 'a_confirmer' | 'confirme';

/** Colonnes des champs du formulaire : tous les champs des deux listes, sauf la case d'accord. */
export const FIELD_COLUMNS: readonly string[] = [
  ...new Set(LISTS.flatMap((list) => Object.keys(FIELD_RULES[list]))),
].filter((field) => field !== CONSENT_FIELD);

for (const column of FIELD_COLUMNS) {
  if (!/^[a-z_]+$/.test(column)) throw new Error(`Nom de colonne refusé : ${column}`);
}

export interface NewSubscription {
  readonly id: string;
  readonly list: ListId;
  /** Valeurs déjà vérifiées par checkSubmission (regles.ts). */
  readonly values: Readonly<Record<string, SqlValue>>;
  readonly textVersion: string;
  readonly page: string | null;
  readonly now: string;
  readonly tokenHash: string | null;
  readonly tokenExpiresAt: string | null;
}

export interface Subscription {
  readonly id: string;
  readonly liste: ListId;
  readonly email: string;
  readonly statut: Status;
  readonly jeton_expire_le: string | null;
  readonly courriel_le: string | null;
}

export interface PurgeLimits {
  /** Inscriptions à confirmer dont le dernier e-mail de confirmation est parti avant cette date. */
  readonly pendingBefore: string;
  /** Compteurs de l'anti-spam dont la fenêtre est avant ce jour (AAAA-MM-JJ). */
  readonly limitsBefore: string;
  /** Pages vues avant ce jour (AAAA-MM-JJ). */
  readonly viewsBefore: string;
  /** Oppositions plus anciennes que cette date. */
  readonly oppositionsBefore: string;
}

export interface Store {
  findByEmail(list: ListId, email: string): Promise<Subscription | null>;
  findById(id: string): Promise<Subscription | null>;
  findByTokenHash(tokenHash: string): Promise<Subscription | null>;
  /** Ajoute l'inscription ; false si l'adresse est déjà sur cette liste (rien n'est changé). */
  insert(subscription: NewSubscription): Promise<boolean>;
  /** Nouveau jeton de confirmation, pour une inscription encore à confirmer. */
  setToken(id: string, tokenHash: string, expiresAt: string, now: string): Promise<void>;
  confirm(id: string, now: string): Promise<void>;
  remove(id: string): Promise<void>;
  addOpposition(emailHash: string, now: string): Promise<void>;
  hasOpposition(emailHash: string): Promise<boolean>;
  removeOpposition(emailHash: string): Promise<void>;
  /** Ajoute 1 au compteur (clé, fenêtre) et renvoie sa nouvelle valeur. */
  bump(key: string, window: string): Promise<number>;
  viewsOfDay(day: string): Promise<number>;
  addView(day: string, path: string): Promise<void>;
  /** Nombre d'inscriptions confirmées de chaque liste. */
  confirmedCounts(): Promise<Record<ListId, number>>;
  purge(limits: PurgeLimits): Promise<void>;
}

const SUBSCRIPTION_COLUMNS = 'id, liste, email, statut, jeton_expire_le, courriel_le';

export function createStore(db: Db): Store {
  return {
    findByEmail: (list, email) =>
      db.first<Subscription>(
        `SELECT ${SUBSCRIPTION_COLUMNS} FROM inscriptions WHERE liste = ? AND email = ?`,
        [list, email],
      ),

    findById: (id) =>
      db.first<Subscription>(`SELECT ${SUBSCRIPTION_COLUMNS} FROM inscriptions WHERE id = ?`, [id]),

    findByTokenHash: (tokenHash) =>
      db.first<Subscription>(
        `SELECT ${SUBSCRIPTION_COLUMNS} FROM inscriptions WHERE jeton_hash = ?`,
        [tokenHash],
      ),

    async insert(subscription) {
      const columns = [
        'id',
        'liste',
        'statut',
        ...FIELD_COLUMNS,
        'texte_version',
        'page',
        'cree_le',
        'maj_le',
        'jeton_hash',
        'jeton_expire_le',
        'courriel_le',
      ];
      const params: SqlValue[] = [
        subscription.id,
        subscription.list,
        'a_confirmer',
        ...FIELD_COLUMNS.map((column) => subscription.values[column] ?? null),
        subscription.textVersion,
        subscription.page,
        subscription.now,
        subscription.now,
        subscription.tokenHash,
        subscription.tokenExpiresAt,
        subscription.tokenHash ? subscription.now : null,
      ];
      const changes = await db.run(
        `INSERT INTO inscriptions (${columns.join(', ')}) VALUES (${columns.map(() => '?').join(', ')})
         ON CONFLICT (liste, email) DO NOTHING`,
        params,
      );
      return changes > 0;
    },

    async setToken(id, tokenHash, expiresAt, now) {
      await db.run(
        `UPDATE inscriptions SET jeton_hash = ?, jeton_expire_le = ?, courriel_le = ?, maj_le = ?
         WHERE id = ? AND statut = 'a_confirmer'`,
        [tokenHash, expiresAt, now, now, id],
      );
    },

    async confirm(id, now) {
      await db.run(
        `UPDATE inscriptions SET statut = 'confirme', confirme_le = ?, maj_le = ?
         WHERE id = ? AND statut = 'a_confirmer'`,
        [now, now, id],
      );
    },

    async remove(id) {
      await db.run('DELETE FROM inscriptions WHERE id = ?', [id]);
    },

    async addOpposition(emailHash, now) {
      await db.run(
        `INSERT INTO oppositions (email_hash, le) VALUES (?, ?)
         ON CONFLICT (email_hash) DO UPDATE SET le = excluded.le`,
        [emailHash, now],
      );
    },

    async hasOpposition(emailHash) {
      const row = await db.first('SELECT 1 AS trouve FROM oppositions WHERE email_hash = ?', [
        emailHash,
      ]);
      return row !== null;
    },

    async removeOpposition(emailHash) {
      await db.run('DELETE FROM oppositions WHERE email_hash = ?', [emailHash]);
    },

    async bump(key, window) {
      const row = await db.first<{ compte: number }>(
        `INSERT INTO limites (cle, fenetre, compte) VALUES (?, ?, 1)
         ON CONFLICT (cle, fenetre) DO UPDATE SET compte = compte + 1
         RETURNING compte`,
        [key, window],
      );
      return row?.compte ?? 1;
    },

    async viewsOfDay(day) {
      const row = await db.first<{ total: number }>(
        'SELECT COALESCE(SUM(compte), 0) AS total FROM vues WHERE jour = ?',
        [day],
      );
      return row?.total ?? 0;
    },

    async addView(day, path) {
      await db.run(
        `INSERT INTO vues (jour, chemin, compte) VALUES (?, ?, 1)
         ON CONFLICT (jour, chemin) DO UPDATE SET compte = compte + 1`,
        [day, path],
      );
    },

    async confirmedCounts() {
      const rows = await db.all<{ liste: ListId; nombre: number }>(
        `SELECT liste, COUNT(*) AS nombre FROM inscriptions WHERE statut = 'confirme' GROUP BY liste`,
      );
      const counts: Record<ListId, number> = { hako: 0, pro: 0 };
      for (const row of rows) counts[row.liste] = row.nombre;
      return counts;
    },

    async purge(limits) {
      // Une inscription qui n'a jamais reçu d'e-mail (courriel_le vide) n'est pas touchée.
      await db.run(
        `DELETE FROM inscriptions
         WHERE statut = 'a_confirmer' AND courriel_le IS NOT NULL AND courriel_le < ?`,
        [limits.pendingBefore],
      );
      await db.run('DELETE FROM limites WHERE fenetre < ?', [limits.limitsBefore]);
      await db.run('DELETE FROM vues WHERE jour < ?', [limits.viewsBefore]);
      await db.run('DELETE FROM oppositions WHERE le < ?', [limits.oppositionsBefore]);
    },
  };
}
