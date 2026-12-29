/**
 * Base SQLite de Node (node:sqlite), pour les essais : même schéma et mêmes
 * requêtes que D1. Les migrations de ../../migrations/ sont appliquées dans
 * l'ordre de leur nom.
 */
import { readdirSync, readFileSync } from 'node:fs';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { fileURLToPath } from 'node:url';
import type { Db, SqlValue } from './store.ts';

const MIGRATIONS = path.join(path.dirname(fileURLToPath(import.meta.url)), '../../migrations');

export function applyMigrations(database: DatabaseSync): void {
  const files = readdirSync(MIGRATIONS)
    .filter((name) => name.endsWith('.sql'))
    .sort();
  for (const file of files) database.exec(readFileSync(path.join(MIGRATIONS, file), 'utf8'));
}

/** Base neuve, en mémoire par défaut. */
export function sqliteDb(path = ':memory:'): { db: Db; database: DatabaseSync } {
  const database = new DatabaseSync(path);
  applyMigrations(database);
  const db: Db = {
    async run(sql, params = []) {
      return Number(database.prepare(sql).run(...params).changes);
    },
    async first<T>(sql: string, params: readonly SqlValue[] = []) {
      return (database.prepare(sql).get(...params) as T | undefined) ?? null;
    },
    async all<T>(sql: string, params: readonly SqlValue[] = []) {
      return database.prepare(sql).all(...params) as T[];
    },
  };
  return { db, database };
}
