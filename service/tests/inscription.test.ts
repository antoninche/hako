import assert from 'node:assert/strict';
import { describe, test } from 'node:test';
import { HAKO, PRO, postForm, postJson, setup } from './support.ts';

describe('POST /api/inscription', () => {
  test('JSON : inscription HAKO enregistrée, nettoyée, à confirmer', async () => {
    const service = setup();
    const response = await service.call(
      postJson('/api/inscription', { ...HAKO, page: '/bientot/' }),
    );
    assert.equal(response.status, 200);
    assert.deepEqual(await response.json(), { status: 'received', confirmation: false });
    const [row] = service.rows('SELECT * FROM inscriptions');
    assert.equal(row?.email, 'camille@exemple.fr');
    assert.equal(row?.code_postal, '13100');
    assert.equal(row?.foyer, '3-4');
    assert.equal(row?.statut, 'a_confirmer');
    assert.equal(row?.offres, 0);
    assert.equal(row?.texte_version, '2026-12-29');
    assert.equal(row?.page, '/bientot/');
    assert.equal(row?.cree_le, '2027-01-05T10:00:00.000Z');
    assert.equal(row?.jeton_hash, null);
    // Sans confirmation : aucun e-mail.
    assert.equal(service.mailer.sent.length, 0);
  });

  test('formulaire sans JavaScript : 303 vers la page de remerciement de chaque liste', async () => {
    const service = setup();
    const hako = await service.call(postForm('/api/inscription', HAKO));
    assert.equal(hako.status, 303);
    assert.equal(hako.headers.get('location'), '/bientot/merci/');
    const pro = await service.call(postForm('/api/inscription', PRO));
    assert.equal(pro.headers.get('location'), '/bientot/pro/merci/');
  });

  test('avec confirmation : 303 vers « Vérifiez votre boîte », JSON confirmation: true', async () => {
    const service = setup({ confirmation: true });
    const form = await service.call(postForm('/api/inscription', HAKO));
    assert.equal(form.headers.get('location'), '/bientot/verifier/');
    const json = await service.call(postJson('/api/inscription', PRO));
    assert.deepEqual(await json.json(), { status: 'received', confirmation: true });
  });

  test('multipart/form-data est accepté', async () => {
    const service = setup();
    const body = new FormData();
    for (const [name, value] of Object.entries(HAKO)) body.set(name, value);
    const request = new Request('https://hako.example/api/inscription', {
      method: 'POST',
      headers: { origin: 'https://hako.example' },
      body,
    });
    const response = await service.call(request);
    assert.equal(response.status, 303);
    assert.equal(service.rows('SELECT * FROM inscriptions').length, 1);
  });

  test('doublon muet : même réponse, et rien n’est modifié', async () => {
    const service = setup();
    await service.call(postJson('/api/inscription', HAKO));
    const again = await service.call(
      postJson('/api/inscription', { ...HAKO, prenom: 'Autre', foyer: '1', offres: 'on' }),
    );
    assert.equal(again.status, 200);
    assert.deepEqual(await again.json(), { status: 'received', confirmation: false });
    const rows = service.rows('SELECT prenom, foyer, offres FROM inscriptions');
    assert.deepEqual(
      rows.map((row) => ({ ...row })),
      [{ prenom: 'Camille', foyer: '3-4', offres: 0 }],
    );
  });

  test('doublon d’une inscription confirmée : rien n’est modifié, aucun e-mail', async () => {
    const service = setup({ confirmation: true });
    await service.call(postJson('/api/inscription', HAKO));
    service.database.exec("UPDATE inscriptions SET statut = 'confirme'");
    service.advance(60 * 60_000);
    await service.call(postJson('/api/inscription', { ...HAKO, offres: true }));
    assert.equal(service.mailer.sent.length, 1);
    assert.equal(service.rows('SELECT offres FROM inscriptions')[0]?.offres, 0);
  });

  test('la même adresse peut être sur les deux listes', async () => {
    const service = setup();
    await service.call(postJson('/api/inscription', HAKO));
    await service.call(postJson('/api/inscription', { ...PRO, email: HAKO.email }));
    assert.equal(service.rows('SELECT * FROM inscriptions').length, 2);
  });

  test('Pro : entreprise, métier et postes obligatoires, téléphone facultatif', async () => {
    const service = setup();
    const missing = await service.call(
      postJson('/api/inscription', {
        liste: 'pro',
        prenom: 'Sam',
        email: 'sam@cabinet.example',
        accord: true,
      }),
    );
    assert.equal(missing.status, 400);
    assert.deepEqual(await missing.json(), {
      status: 'invalid',
      errors: { entreprise: 'required', metier: 'required', postes: 'required' },
    });
    const zero = await service.call(
      postJson('/api/inscription', { ...PRO, postes: '0', telephone: '12' }),
    );
    assert.deepEqual(((await zero.json()) as { errors: unknown }).errors, {
      postes: 'invalid',
      telephone: 'invalid',
    });
    const ok = await service.call(
      postJson('/api/inscription', { ...PRO, telephone: '04 91 00 00 00', foyer: '2' }),
    );
    assert.equal(ok.status, 200);
    const [row] = service.rows(
      'SELECT entreprise, metier, postes, telephone, foyer FROM inscriptions',
    );
    assert.deepEqual(
      { ...row },
      {
        entreprise: 'Cabinet Exemple',
        metier: 'Kinésithérapeute',
        postes: 4,
        telephone: '04 91 00 00 00',
        // Le foyer n'est pas un champ Pro : ignoré.
        foyer: null,
      },
    );
  });

  test('erreurs en JSON : codes required / invalid / tooLong / unchecked', async () => {
    const service = setup();
    const response = await service.call(
      postJson('/api/inscription', {
        liste: 'hako',
        prenom: 'x'.repeat(101),
        email: 'pas-une-adresse',
        foyer: '7',
      }),
    );
    assert.equal(response.status, 400);
    assert.deepEqual(await response.json(), {
      status: 'invalid',
      errors: { prenom: 'tooLong', email: 'invalid', foyer: 'invalid', accord: 'unchecked' },
    });
    assert.equal(service.rows('SELECT * FROM inscriptions').length, 0);
  });

  test('un retour à la ligne dans un texte est refusé', async () => {
    const service = setup();
    const response = await service.call(
      postJson('/api/inscription', { ...HAKO, prenom: 'A\nBcc: x' }),
    );
    assert.deepEqual(((await response.json()) as { errors: unknown }).errors, {
      prenom: 'invalid',
    });
  });

  test('erreurs sans JavaScript : 303 vers le formulaire, sans aucune valeur saisie dans l’adresse', async () => {
    const service = setup();
    const hako = await service.call(postForm('/api/inscription', { ...HAKO, email: 'faux' }));
    assert.equal(hako.status, 303);
    assert.equal(
      hako.headers.get('location'),
      '/bientot/?erreur=email.invalid#erreur-email-invalid',
    );
    const pro = await service.call(postForm('/api/inscription', { ...PRO, accord: '' }));
    assert.equal(
      pro.headers.get('location'),
      '/bientot/pro/?erreur=accord.unchecked#erreur-accord-unchecked',
    );
    assert.doesNotMatch(String(hako.headers.get('location')), /faux/);
  });

  test('panne de la base : sans JavaScript, retour au formulaire de la bonne liste', async () => {
    const service = setup();
    const broken = service.store as { findByEmail: unknown };
    broken.findByEmail = () => Promise.reject(new Error('base indisponible'));
    const errors: unknown[] = [];
    const original = console.error;
    console.error = (...args: unknown[]) => void errors.push(args);
    try {
      const pro = await service.call(postForm('/api/inscription', PRO));
      assert.equal(pro.status, 303);
      assert.equal(
        pro.headers.get('location'),
        '/bientot/pro/?erreur=envoi.server#erreur-envoi-server',
      );
      const json = await service.call(postJson('/api/inscription', PRO));
      assert.equal(json.status, 500);
    } finally {
      console.error = original;
    }
    // Le journal ne dit que le type de l'erreur, jamais son texte.
    assert.doesNotMatch(JSON.stringify(errors), /indisponible|sam@/);
  });

  test('liste inconnue : refusée', async () => {
    const service = setup();
    const response = await service.call(postJson('/api/inscription', { ...HAKO, liste: 'autre' }));
    assert.deepEqual(await response.json(), { status: 'invalid', errors: { liste: 'invalid' } });
  });

  test('case « offres » cochée : 1 ; page étrangère : non gardée', async () => {
    const service = setup();
    await service.call(
      postJson('/api/inscription', { ...HAKO, offres: true, page: 'https://ailleurs.example/' }),
    );
    const [row] = service.rows('SELECT offres, page FROM inscriptions');
    assert.deepEqual({ ...row }, { offres: 1, page: null });
  });

  test('corps illisible ou d’un autre type', async () => {
    const service = setup();
    const broken = new Request('https://hako.example/api/inscription', {
      method: 'POST',
      headers: { origin: 'https://hako.example', 'content-type': 'application/json' },
      body: '{',
    });
    assert.equal((await service.call(broken)).status, 400);
    const text = new Request('https://hako.example/api/inscription', {
      method: 'POST',
      headers: { origin: 'https://hako.example', 'content-type': 'text/plain' },
      body: 'bonjour',
    });
    assert.equal((await service.call(text)).status, 415);
  });

  test('GET : 405', async () => {
    const service = setup();
    const response = await service.call(new Request('https://hako.example/api/inscription'));
    assert.equal(response.status, 405);
    assert.equal(response.headers.get('allow'), 'POST');
  });
});

describe('autres routes', () => {
  test('GET /api/sante : ok', async () => {
    const service = setup();
    const response = await service.call(new Request('https://hako.example/api/sante'));
    assert.equal(response.status, 200);
    assert.equal(await response.text(), 'ok');
  });

  test('route inconnue : 404 ; aucune route d’export', async () => {
    const service = setup();
    for (const path of ['/api/rien', '/api/export.csv']) {
      const response = await service.call(new Request(`https://hako.example${path}`));
      assert.equal(response.status, 404);
    }
  });

  test('les réponses de l’API ne sont jamais gardées en cache', async () => {
    const service = setup();
    const response = await service.call(postJson('/api/inscription', HAKO));
    assert.equal(response.headers.get('cache-control'), 'no-store');
  });
});
