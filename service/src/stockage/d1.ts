/** Base D1 de Cloudflare (en ligne et avec « wrangler dev »). */
import type { Db, SqlValue } from './store.ts';

export function d1Db(database: D1Database): Db {
  return {
    async run(sql, params = []) {
      const result = await database
        .prepare(sql)
        .bind(...params)
        .run();
      return result.meta.changes ?? 0;
    },
    first: <T>(sql: string, params: readonly SqlValue[] = []) =>
      database
        .prepare(sql)
        .bind(...params)
        .first<T>(),
    async all<T>(sql: string, params: readonly SqlValue[] = []) {
      const result = await database
        .prepare(sql)
        .bind(...params)
        .all<T>();
      return result.results;
    },
  };
}
