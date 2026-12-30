import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, rmSync, symlinkSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { describe, test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { csvCell, toCsv } from '../scripts/lib/csv.mjs';
import { EXPORT_COLUMNS, isInsideRepository, isInsideSyncedFolder } from '../scripts/export.mjs';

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

  test('refuse un dossier synchronisé, même atteint par un lien', () => {
    const home = mkdtempSync(path.join(os.tmpdir(), 'export-'));
    try {
      mkdirSync(path.join(home, 'Library', 'CloudStorage', 'OneDrive-Ecole', 'Bureau'), {
        recursive: true,
      });
      mkdirSync(path.join(home, 'hako-listes'));
      // Comme sur un Mac où le Bureau est sauvegardé par OneDrive.
      symlinkSync(
        path.join(home, 'Library', 'CloudStorage', 'OneDrive-Ecole', 'Bureau'),
        path.join(home, 'Desktop'),
      );
      const synced = (folder: string) => isInsideSyncedFolder(path.join(home, folder), home);
      assert.equal(synced('Desktop/HAKO/liste'), true);
      assert.equal(synced('Library/Mobile Documents/com~apple~CloudDocs/liste'), true);
      assert.equal(synced('OneDrive - Ecole/liste'), true);
      assert.equal(synced('Dropbox/liste'), true);
      assert.equal(synced('hako-listes'), false);
      assert.equal(synced('hako-listes/2027'), false);
    } finally {
      rmSync(home, { recursive: true, force: true });
    }
  });
});
