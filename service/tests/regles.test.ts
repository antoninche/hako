import assert from 'node:assert/strict';
import { describe, test } from 'node:test';
import {
  FIELD_RULES,
  checkSubmission,
  isChecked,
  validateField,
} from '../../site/src/lib/liste/regles.ts';
import { FIELD_COLUMNS } from '../src/stockage/store.ts';
import { sqliteDb } from '../src/stockage/sqlite.ts';

describe('règles partagées (site/src/lib/liste/regles.ts)', () => {
  test('chaque champ stocké a sa colonne dans les migrations', () => {
    const { database } = sqliteDb();
    const columns = (
      database.prepare('PRAGMA table_info(inscriptions)').all() as { name: string }[]
    ).map((column) => column.name);
    for (const field of FIELD_COLUMNS) assert.ok(columns.includes(field), field);
  });

  test('valeurs nettoyées', () => {
    const { values, errors } = checkSubmission('pro', {
      prenom: '  Sam ',
      email: ' Sam@Cabinet.Example ',
      entreprise: 'Cabinet',
      metier: 'Notaire',
      postes: ' 12 ',
      code_postal: '83 000',
      accord: 'on',
      inconnu: 'ignoré',
    });
    assert.deepEqual(errors, []);
    assert.deepEqual(values, {
      prenom: 'Sam',
      email: 'sam@cabinet.example',
      entreprise: 'Cabinet',
      metier: 'Notaire',
      postes: 12,
      telephone: null,
      code_postal: '83000',
      origine: null,
      offres: 0,
      accord: 1,
    });
  });

  test('choix fermés : foyer et origine', () => {
    assert.equal(validateField(FIELD_RULES.hako.foyer, '5+'), null);
    assert.equal(validateField(FIELD_RULES.hako.foyer, '6'), 'invalid');
    assert.equal(validateField(FIELD_RULES.hako.origine, 'bouche-a-oreille'), null);
    assert.equal(validateField(FIELD_RULES.hako.origine, 'un ami'), 'invalid');
    assert.equal(validateField(FIELD_RULES.hako.origine, ''), null);
  });

  test('cases : « on », true ; décochée : absente, vide, « false »', () => {
    assert.equal(isChecked('on'), true);
    assert.equal(isChecked(true), true);
    for (const value of [undefined, '', 'false', '0', false, 1])
      assert.equal(isChecked(value), false);
    assert.equal(validateField(FIELD_RULES.hako.accord, undefined), 'unchecked');
    assert.equal(validateField(FIELD_RULES.hako.offres, undefined), null);
  });

  test('un objet à la place d’un texte est refusé', () => {
    assert.equal(validateField(FIELD_RULES.hako.prenom, { a: 1 }), 'invalid');
    assert.equal(validateField(FIELD_RULES.pro.postes, 3), null);
  });
});
