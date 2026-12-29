/**
 * Nombre d'inscrits de chaque liste, par statut. Aucune donnée personnelle
 * n'est affichée.
 *
 * Utilisation : npm run liste:compte [-- --local]
 */
import { parseArgs } from 'node:util';
import { query } from './lib/d1.mjs';

const { values } = parseArgs({ options: { local: { type: 'boolean', default: false } } });
const rows = await query(
  'SELECT liste, statut, COUNT(*) AS nombre FROM inscriptions GROUP BY liste, statut ORDER BY liste, statut',
  { local: values.local },
);
if (rows.length === 0) console.log('Aucune inscription.');
for (const row of rows) console.log(`${row.liste}\t${row.statut}\t${row.nombre}`);
