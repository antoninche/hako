import assert from 'node:assert/strict';
import { describe, test } from 'node:test';
import { ORIGIN, setup } from './support.ts';

function beacon(body: string, origin: string | null = ORIGIN): Request {
  const headers = new Headers({ 'content-type': 'text/plain;charset=UTF-8' });
  if (origin) headers.set('origin', origin);
  return new Request(`${ORIGIN}/api/vue`, { method: 'POST', headers, body });
}

describe('POST /api/vue', () => {
  test('compte une page du site par jour, sans rien d’autre', async () => {
    const service = setup();
    for (const path of ['/', '/', '/offres/']) {
      assert.equal((await service.call(beacon(path))).status, 204);
    }
    const rows = service.rows('SELECT * FROM vues ORDER BY chemin').map((row) => ({ ...row }));
    assert.deepEqual(rows, [
      { jour: '2027-01-05', chemin: '/', compte: 2 },
      { jour: '2027-01-05', chemin: '/offres/', compte: 1 },
    ]);
    // Le compteur n'écrit jamais dans les limites de l'anti-spam.
    assert.equal(service.rows('SELECT * FROM limites').length, 0);
  });

  test('un chemin hors de la liste construite au build n’est pas compté', async () => {
    const service = setup();
    for (const path of ['/inconnu/', '/?utm=1', 'x'.repeat(300), ''])
      await service.call(beacon(path));
    assert.equal(service.rows('SELECT * FROM vues').length, 0);
  });

  test('Origin absent ou étranger : 403', async () => {
    const service = setup();
    assert.equal((await service.call(beacon('/', null))).status, 403);
    assert.equal((await service.call(beacon('/', 'https://ailleurs.example'))).status, 403);
    assert.equal(service.rows('SELECT * FROM vues').length, 0);
  });

  test('plafond du jour : au-delà, plus aucune écriture', async () => {
    const service = setup({ maxViewsPerDay: 3 });
    for (let index = 0; index < 5; index += 1) await service.call(beacon('/'));
    assert.equal(service.rows('SELECT compte FROM vues')[0]?.compte, 3);
  });
});
