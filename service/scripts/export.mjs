/**
 * Exporte une liste en CSV (Excel en français) dans un dossier HORS du dépôt,
 * par exemple ~/hako-listes/. Le dépôt est public : le script refuse d'écrire
 * dedans. Il refuse aussi un dossier synchronisé par un service en ligne
 * (OneDrive, iCloud Drive, Google Drive, Dropbox) : la liste contient des
 * données personnelles, qui partiraient alors chez ce service sans que la page
 * de confidentialité le dise. Les liens (Bureau, Documents vers OneDrive) sont
 * suivis. Ordre : date d'inscription (les premiers inscrits sont servis plus tôt).
 *
 * Utilisation :
 *   npm run export -- <dossier> [--liste hako|pro|tout] [--local]
 */
import { realpathSync } from 'node:fs';
import { mkdir, writeFile } from 'node:fs/promises';
import os from 'node:os';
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

/**
 * Chemin réel d'un dossier, liens suivis, même s'il n'existe pas encore : le
 * plus proche parent qui existe est résolu, le reste est ajouté tel quel.
 * @param {string} folder
 * @returns {string}
 */
export function realFolder(folder) {
  let existing = path.resolve(folder);
  const rest = [];
  for (;;) {
    try {
      return path.join(realpathSync(existing), ...rest);
    } catch {
      const parent = path.dirname(existing);
      if (parent === existing) return path.resolve(folder);
      rest.unshift(path.basename(existing));
      existing = parent;
    }
  }
}

/**
 * @param {string} target chemin réel
 * @param {string} folder chemin réel
 */
function isWithin(target, folder) {
  return target === folder || target.startsWith(folder + path.sep);
}

const REPOSITORY = realFolder(fileURLToPath(new URL('../../', import.meta.url)));

/**
 * @param {string} folder
 * @returns {boolean}
 */
export function isInsideRepository(folder) {
  return isWithin(realFolder(folder), REPOSITORY);
}

/**
 * Vrai pour un dossier que synchronise un service en ligne. macOS range
 * OneDrive, Google Drive et Dropbox récents dans ~/Library/CloudStorage, et
 * iCloud Drive dans ~/Library/Mobile Documents ; les anciennes versions
 * utilisent ~/OneDrive…, ~/Google Drive, ~/Dropbox.
 * @param {string} folder
 * @param {string} [home]
 * @returns {boolean}
 */
export function isInsideSyncedFolder(folder, home = os.homedir()) {
  const target = realFolder(folder);
  const real = realFolder(home);
  const roots = [
    path.join(real, 'Library', 'CloudStorage'),
    path.join(real, 'Library', 'Mobile Documents'),
    path.join(real, 'Dropbox'),
    path.join(real, 'Google Drive'),
  ];
  if (roots.some((root) => isWithin(target, root))) return true;
  const [first] = path.relative(real, target).split(path.sep);
  return isWithin(target, real) && /^onedrive/i.test(first ?? '');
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
  if (isInsideSyncedFolder(folder)) {
    console.error(
      'Refusé : ce dossier est synchronisé par un service en ligne (OneDrive, iCloud Drive, Google Drive ou Dropbox). La liste contient des données personnelles : choisissez un dossier qui reste sur cet ordinateur, par exemple ~/hako-listes.',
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
