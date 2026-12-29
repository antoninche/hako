/**
 * Requête SQL sur la base D1 par « wrangler d1 execute », déjà authentifié
 * par « wrangler login » : aucun jeton dans le dépôt, aucune route d'export
 * sur internet. Le résultat n'est jamais affiché ni écrit dans un journal.
 */
import { execFile } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';

const run = promisify(execFile);
const SERVICE_DIR = fileURLToPath(new URL('../../', import.meta.url));

/**
 * @param {string} sql
 * @param {{ local: boolean }} options local : la base de « wrangler dev » ; sinon celle en ligne
 * @returns {Promise<Record<string, unknown>[]>}
 */
export async function query(sql, { local }) {
  const { stdout } = await run(
    'npx',
    ['wrangler', 'd1', 'execute', 'DB', local ? '--local' : '--remote', '--json', '--command', sql],
    { cwd: SERVICE_DIR, maxBuffer: 64 * 1024 * 1024 },
  );
  const results = JSON.parse(stdout);
  return results.flatMap(
    (/** @type {{ results?: Record<string, unknown>[] }} */ result) => result.results ?? [],
  );
}
