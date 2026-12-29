import assert from 'node:assert/strict';
import { describe, test } from 'node:test';
import { purge } from '../src/app.ts';
import { HAKO, PRO, postJson, setup } from './support.ts';

const DAY = 24 * 60 * 60_000;

async function filled(confirmation: boolean) {
  const service = setup({ confirmation });
  await service.call(postJson('/api/inscription', HAKO));
  await service.call(postJson('/api/inscription', PRO));
  service.database.exec("UPDATE inscriptions SET statut = 'confirme' WHERE liste = 'pro'");
  service.database.exec(`
    INSERT INTO vues VALUES ('2025-01-04', '/', 4), ('2025-01-05', '/', 2);
    INSERT INTO oppositions VALUES ('ancienne', '2023-12-01T00:00:00.000Z'), ('recente', '2026-01-01T00:00:00.000Z');
  `);
  service.advance(31 * DAY);
  return service;
}

describe('purge quotidienne', () => {
  test('30 jours après l’e-mail de confirmation : les « à confirmer » sont effacés, les confirmés restent', async () => {
    const service = await filled(true);
    await purge(service.store, service.clock.now);
    const rows = service.rows('SELECT liste FROM inscriptions').map((row) => row.liste);
    assert.deepEqual(rows, ['pro']);
  });

  test('sans e-mail de confirmation, rien n’est effacé', async () => {
    const service = await filled(false);
    await purge(service.store, service.clock.now);
    assert.equal(service.rows('SELECT * FROM inscriptions').length, 2);
  });

  test('passer à CONFIRMATION = oui n’efface pas les inscriptions qui n’ont jamais reçu d’e-mail', async () => {
    const service = setup({ confirmation: false });
    await service.call(postJson('/api/inscription', HAKO));
    service.advance(400 * DAY);
    // La purge ne dépend plus du mode : celle qui suit le passage à « oui » garde l'inscription.
    await purge(service.store, service.clock.now);
    assert.equal(service.rows('SELECT * FROM inscriptions').length, 1);
  });

  test('le délai court depuis le dernier e-mail envoyé, pas depuis l’inscription', async () => {
    const service = setup({ confirmation: false });
    await service.call(postJson('/api/inscription', HAKO));
    service.advance(60 * DAY);
    // 60 jours après l'inscription, un premier e-mail de confirmation part.
    service.database
      .prepare('UPDATE inscriptions SET courriel_le = ?')
      .run(service.clock.now.toISOString());
    service.advance(29 * DAY);
    await purge(service.store, service.clock.now);
    assert.equal(service.rows('SELECT * FROM inscriptions').length, 1);
    service.advance(2 * DAY);
    await purge(service.store, service.clock.now);
    assert.equal(service.rows('SELECT * FROM inscriptions').length, 0);
  });

  test('limites de la veille, vues de plus de 25 mois, oppositions de plus de 3 ans', async () => {
    const service = await filled(false);
    // Le 5 février 2027 : vues gardées à partir du 5 janvier 2025.
    await purge(service.store, service.clock.now);
    assert.equal(service.rows('SELECT * FROM limites').length, 0);
    assert.deepEqual(
      service.rows('SELECT jour FROM vues').map((row) => row.jour),
      ['2025-01-05'],
    );
    assert.deepEqual(
      service.rows('SELECT email_hash FROM oppositions').map((row) => row.email_hash),
      ['recente'],
    );
  });

  test('un « à confirmer » de moins de 30 jours reste', async () => {
    const service = setup({ confirmation: true });
    await service.call(postJson('/api/inscription', HAKO));
    service.advance(29 * DAY);
    await purge(service.store, service.clock.now);
    assert.equal(service.rows('SELECT * FROM inscriptions').length, 1);
  });
});
