import assert from 'node:assert/strict';
import os from 'node:os';
import path from 'node:path';
import { describe, test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { csvCell, toCsv } from '../scripts/lib/csv.mjs';
import { EXPORT_COLUMNS, isInsideRepository } from '../scripts/export.mjs';

describe('export CSV', () => {
  test('BOM, séparateur « ; », fins de ligne CRLF', () => {
    const csv = toCsv([{ prenom: 'Zoé', email: 'zoe@exemple.fr' }], ['prenom', 'email']);
    assert.equal(csv, '\uFEFFprenom;email\r\nZoé;zoe@exemple.fr\r\n');
  });

  test('une cellule « =1+1 » est neutralisée, comme + - @', () => {
    assert.equal(csvCell('=1+1'), "'=1+1");
    assert.equal(csvCell('+33 6'), "'+33 6");
    assert.equal(csvCell('-2'), "'-2");
    assert.equal(csvCell('@SOMME(A1)'), "'@SOMME(A1)");
    assert.equal(csvCell('\t=1'), "'\t=1");
    assert.equal(csvCell('Camille'), 'Camille');
  });

  test('« ; », guillemets et retours à la ligne entre guillemets ; vide pour null', () => {
    assert.equal(csvCell('a;b'), '"a;b"');
    assert.equal(csvCell('dit "oui"'), '"dit ""oui"""');
    assert.equal(csvCell('=a;b'), `"'=a;b"`);
    assert.equal(csvCell(null), '');
    assert.equal(csvCell(4), '4');
  });

  test('colonnes exportées : jamais les jetons', () => {
    assert.ok(EXPORT_COLUMNS.includes('email'));
    assert.ok(EXPORT_COLUMNS.includes('offres'));
    assert.ok(!EXPORT_COLUMNS.some((column) => column.startsWith('jeton')));
    assert.ok(!EXPORT_COLUMNS.includes('accord'));
  });

  test('refuse un dossier dans le dépôt public', () => {
    const repository = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
    assert.equal(isInsideRepository(repository), true);
    assert.equal(isInsideRepository(path.join(repository, 'service', 'export')), true);
    assert.equal(isInsideRepository(path.join(os.homedir(), 'Desktop', 'liste')), false);
  });
});
