/**
 * Exporte une liste en CSV (Excel en français) dans un dossier HORS du dépôt,
 * par exemple ~/hako-listes/. Le dépôt est public :
 * le script refuse d'écrire dedans. Ordre : date d'inscription (les premiers
 * inscrits sont servis plus tôt).
 *
 * Utilisation :
 *   npm run export -- <dossier> [--liste hako|pro|tout] [--local]
 */
import { mkdir, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { FIELD_COLUMNS } from '../src/stockage/store.ts';
import { toCsv } from './lib/csv.mjs';
import { query } from './lib/d1.mjs';

export const EXPORT_COLUMNS = Object.freeze([
  'liste',
  'statut',
  ...FIELD_COLUMNS,
  'texte_version',
  'page',
  'cree_le',
  'confirme_le',
]);

const REPOSITORY = path.resolve(fileURLToPath(new URL('../../', import.meta.url)));

/**
 * @param {string} folder
 * @returns {boolean}
 */
export function isInsideRepository(folder) {
  const target = path.resolve(folder);
  return target === REPOSITORY || target.startsWith(REPOSITORY + path.sep);
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const { values, positionals } = parseArgs({
    allowPositionals: true,
    options: {
      liste: { type: 'string', default: 'tout' },
      local: { type: 'boolean', default: false },
    },
  });
  const [folder] = positionals;
  const list = values.liste;
  if (!folder || !['hako', 'pro', 'tout'].includes(list)) {
    console.error(
      'Utilisation : npm run export -- <dossier hors du dépôt> [--liste hako|pro|tout] [--local]',
    );
    process.exit(1);
  }
  if (isInsideRepository(folder)) {
    console.error(
      'Refusé : ce dossier est dans le dépôt, qui est public. Choisissez un dossier ailleurs.',
    );
    process.exit(1);
  }
  const where = list === 'tout' ? '' : `WHERE liste = '${list}'`;
  const rows = await query(
    `SELECT ${EXPORT_COLUMNS.join(', ')} FROM inscriptions ${where} ORDER BY cree_le`,
    { local: values.local },
  );
  await mkdir(folder, { recursive: true });
  const day = new Date().toISOString().slice(0, 10);
  const file = path.join(folder, `liste-${list}-${day}.csv`);
  await writeFile(file, toCsv(rows, EXPORT_COLUMNS), { mode: 0o600 });
  console.log(`${rows.length} inscriptions écrites dans ${file}`);
}
