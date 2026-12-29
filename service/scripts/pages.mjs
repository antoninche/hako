/**
 * Liste des pages du site, seules comptées par le compteur de visites
 * (/api/vue). Lue dans ../site/dist (le site construit) et écrite dans
 * genere/pages.json, que le Worker embarque.
 *
 * Utilisation : npm run pages (lancé aussi par npm run dev)
 */
import { mkdir, readdir, writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';

/**
 * Chemins « /…/ » de chaque index.html d'un dossier construit.
 *
 * @param {string} dist
 * @returns {Promise<string[]>}
 */
export async function listPages(dist) {
  const entries = await readdir(dist, { recursive: true });
  return entries
    .map((entry) => entry.split('\\').join('/'))
    .filter((entry) => entry === 'index.html' || entry.endsWith('/index.html'))
    .map((entry) => `/${entry.slice(0, -'index.html'.length)}`)
    .sort();
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const dist = fileURLToPath(new URL('../../site/dist/', import.meta.url));
  const target = new URL('../genere/pages.json', import.meta.url);
  let pages;
  try {
    pages = await listPages(dist);
  } catch {
    console.error("Site introuvable : construisez-le d'abord (cd ../site && npm run build).");
    process.exit(1);
  }
  await mkdir(new URL('../genere/', import.meta.url), { recursive: true });
  await writeFile(target, `${JSON.stringify(pages, null, 2)}\n`);
  console.log(`${pages.length} pages écrites dans genere/pages.json`);
}
