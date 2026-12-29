import assert from 'node:assert/strict';
import { describe, test } from 'node:test';
import { ipBlock } from '../src/app.ts';
import { HAKO, postForm, postJson, setup } from './support.ts';

const HOUR = 60 * 60_000;

function variant(index: number) {
  return { ...HAKO, email: `personne${index}@exemple.fr` };
}

describe('anti-spam', () => {
  test('champ piège rempli : « reçu », rien n’est enregistré ni compté', async () => {
    const service = setup();
    const json = await service.call(
      postJson('/api/inscription', { ...HAKO, site_web: 'http://spam.example' }),
    );
    assert.deepEqual(await json.json(), { status: 'received', confirmation: false });
    const form = await service.call(postForm('/api/inscription', { ...HAKO, site_web: 'x' }));
    assert.equal(form.headers.get('location'), '/bientot/merci/');
    assert.equal(service.rows('SELECT * FROM inscriptions').length, 0);
    assert.equal(service.rows('SELECT * FROM limites').length, 0);
  });

  test('délai souple : t0 absent ou ≥ 3 s accepté, t0 < 3 s refusé', async () => {
    const service = setup();
    const fast = await service.call(postJson('/api/inscription', { ...HAKO, t0: 1200 }));
    assert.equal(fast.status, 400);
    assert.deepEqual(await fast.json(), { status: 'tooFast' });
    const fastForm = await service.call(postForm('/api/inscription', { ...HAKO, t0: '800' }));
    assert.equal(
      fastForm.headers.get('location'),
      '/bientot/?erreur=envoi.tooFast#erreur-envoi-tooFast',
    );
    assert.equal(service.rows('SELECT * FROM inscriptions').length, 0);
    assert.equal(
      (await service.call(postJson('/api/inscription', { ...variant(1), t0: 3000 }))).status,
      200,
    );
    assert.equal((await service.call(postJson('/api/inscription', variant(2)))).status, 200);
    assert.equal(
      (await service.call(postJson('/api/inscription', { ...variant(3), t0: 'abc' }))).status,
      200,
    );
  });

  test('Origin absent ou étranger : 403 ; l’adresse publique du site est acceptée', async () => {
    const service = setup({ siteUrl: 'https://www.hako.example' });
    assert.equal(
      (await service.call(postJson('/api/inscription', HAKO, { origin: null }))).status,
      403,
    );
    assert.equal(
      (
        await service.call(
          postJson('/api/inscription', HAKO, { origin: 'https://ailleurs.example' }),
        )
      ).status,
      403,
    );
    assert.equal(
      (
        await service.call(
          postJson('/api/inscription', HAKO, { origin: 'https://www.hako.example' }),
        )
      ).status,
      200,
    );
  });

  test('corps de plus de 4 Ko : 413', async () => {
    const service = setup();
    const response = await service.call(
      postJson('/api/inscription', { ...HAKO, bourrage: 'x'.repeat(5000) }),
    );
    assert.equal(response.status, 413);
  });

  test('au plus 5 envois par heure pour une même IP, puis 429 ; une autre IP passe', async () => {
    const service = setup();
    for (let index = 0; index < 5; index += 1) {
      assert.equal((await service.call(postJson('/api/inscription', variant(index)))).status, 200);
    }
    const blocked = await service.call(postJson('/api/inscription', variant(5)));
    assert.equal(blocked.status, 429);
    assert.deepEqual(await blocked.json(), { status: 'tooMany' });
    const form = await service.call(postForm('/api/inscription', variant(6)));
    assert.equal(
      form.headers.get('location'),
      '/bientot/?erreur=envoi.tooMany#erreur-envoi-tooMany',
    );
    assert.equal(
      (await service.call(postJson('/api/inscription', variant(7), { ip: '198.51.100.2' }))).status,
      200,
    );
    // Une heure plus tard, la même IP repasse.
    service.advance(HOUR);
    assert.equal((await service.call(postJson('/api/inscription', variant(8)))).status, 200);
  });

  test('une rafale refusée dans l’heure ne bloque pas l’IP pour le reste du jour', async () => {
    const service = setup();
    for (let index = 0; index < 20; index += 1) {
      await service.call(postJson('/api/inscription', variant(index)));
    }
    service.advance(HOUR);
    assert.equal((await service.call(postJson('/api/inscription', variant(20)))).status, 200);
  });

  test('un envoi refusé (champ invalide, trop rapide) ne compte pas dans les limites', async () => {
    const service = setup();
    for (let index = 0; index < 4; index += 1) {
      await service.call(postJson('/api/inscription', { ...variant(index), email: 'faux' }));
    }
    await service.call(postJson('/api/inscription', { ...variant(9), t0: 500 }));
    assert.equal(service.rows('SELECT * FROM limites').length, 0);
    for (let index = 0; index < 5; index += 1) {
      assert.equal((await service.call(postJson('/api/inscription', variant(index)))).status, 200);
    }
  });

  test('IPv6 : une même connexion (préfixe /64) partage ses limites', async () => {
    assert.equal(ipBlock('2001:db8:1:2:aaaa::1'), '2001:db8:1:2');
    assert.equal(ipBlock('2001:0DB8:0001:0002:0:0:0:9'), '2001:db8:1:2');
    assert.equal(ipBlock('2001:db8::1'), '2001:db8:0:0');
    assert.equal(ipBlock('::1'), '0:0:0:0');
    assert.equal(ipBlock('203.0.113.7'), '203.0.113.7');
    assert.equal(ipBlock('::ffff:203.0.113.7'), '::ffff:203.0.113.7');
    const service = setup();
    for (let index = 0; index < 5; index += 1) {
      const ip = `2001:db8:1:2:${index + 1}::${index + 1}`;
      assert.equal(
        (await service.call(postJson('/api/inscription', variant(index), { ip }))).status,
        200,
      );
    }
    const blocked = await service.call(
      postJson('/api/inscription', variant(5), { ip: '2001:db8:1:2:ffff::9' }),
    );
    assert.equal(blocked.status, 429);
    const other = await service.call(
      postJson('/api/inscription', variant(6), { ip: '2001:db8:1:3::1' }),
    );
    assert.equal(other.status, 200);
  });

  test('au plus 20 envois par jour pour une même IP', async () => {
    const service = setup();
    let accepted = 0;
    for (let index = 0; index < 30; index += 1) {
      const response = await service.call(postJson('/api/inscription', variant(index)));
      if (response.status === 200) accepted += 1;
      if (index % 4 === 3) service.advance(HOUR);
    }
    assert.equal(accepted, 20);
  });

  test('l’IP n’est jamais écrite en clair', async () => {
    const service = setup();
    await service.call(postJson('/api/inscription', HAKO, { ip: '203.0.113.99' }));
    const everything = JSON.stringify([
      service.rows('SELECT * FROM limites'),
      service.rows('SELECT * FROM inscriptions'),
    ]);
    assert.doesNotMatch(everything, /203\.0\.113/);
  });

  test('plafond global de 300 par jour, puis une alerte (quand l’envoi est actif)', async () => {
    const service = setup({ confirmation: true, alertTo: 'alerte@exemple.fr' });
    service.database.exec(
      "INSERT INTO limites (cle, fenetre, compte) VALUES ('tout', '2027-01-05', 300)",
    );
    const response = await service.call(postJson('/api/inscription', HAKO));
    assert.equal(response.status, 429);
    const alert = service.mailer.sent.at(-1);
    assert.equal(alert?.to, 'alerte@exemple.fr');
    assert.equal(alert?.subject, 'Plafond du jour atteint');
    // Une seule alerte.
    await service.call(postJson('/api/inscription', variant(1), { ip: '198.51.100.3' }));
    assert.equal(service.mailer.sent.length, 1);
  });
});
