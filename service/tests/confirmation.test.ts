import assert from 'node:assert/strict';
import { describe, test } from 'node:test';
import { HAKO, PRO, postForm, postJson, setup, tokenFrom } from './support.ts';

const MINUTE = 60_000;
const DAY = 24 * 60 * MINUTE;

describe('double opt-in', () => {
  test('l’e-mail de confirmation : texte brut, lien avec le jeton dans le fragment, désinscription en un clic', async () => {
    const service = setup({ confirmation: true, siteUrl: 'https://hako.example/' });
    await service.call(postJson('/api/inscription', HAKO));
    assert.equal(service.mailer.sent.length, 1);
    const [mail] = service.mailer.sent;
    assert.equal(mail?.to, 'camille@exemple.fr');
    assert.equal(mail?.subject, 'Confirmez votre inscription à la liste Hako Home');
    // Aucun texte saisi dans l'e-mail (pas même le prénom) : il part vers une adresse non vérifiée.
    assert.match(mail?.text ?? '', /^Bonjour,\n/);
    assert.doesNotMatch(mail?.text ?? '', /Camille/);
    assert.match(mail?.text ?? '', /https:\/\/hako\.example\/bientot\/confirmer\/#t=/);
    assert.match(mail?.text ?? '', /https:\/\/hako\.example\/bientot\/desinscription\/#t=/);
    assert.doesNotMatch(mail?.text ?? '', /<img|<a |https?:\/\/(?!hako\.example)/);
    // Espace insécable devant les deux-points (typographie du site).
    assert.match(mail?.text ?? '', /\u00a0:/);
    assert.match(
      mail?.headers?.['List-Unsubscribe'] ?? '',
      /^<https:\/\/hako\.example\/api\/desinscription\?t=[^>]+>$/,
    );
    assert.equal(mail?.headers?.['List-Unsubscribe-Post'], 'List-Unsubscribe=One-Click');
    // Le jeton n'est pas gardé, seulement son empreinte.
    const token = tokenFrom(mail?.text ?? '');
    const [row] = service.rows('SELECT jeton_hash, jeton_expire_le FROM inscriptions');
    assert.notEqual(row?.jeton_hash, token);
    assert.equal(row?.jeton_expire_le, '2027-01-12T10:00:00.000Z');
  });

  test('jeton valide : confirmé, puis un second clic répond encore « confirmé »', async () => {
    const service = setup({ confirmation: true });
    await service.call(postJson('/api/inscription', HAKO));
    const token = tokenFrom(service.mailer.sent[0]?.text ?? '');
    service.advance(5 * MINUTE);
    const response = await service.call(postJson('/api/confirmer', { t: token }));
    assert.equal(response.status, 200);
    assert.deepEqual(await response.json(), { status: 'confirmed' });
    const [row] = service.rows('SELECT statut, confirme_le FROM inscriptions');
    assert.deepEqual({ ...row }, { statut: 'confirme', confirme_le: '2027-01-05T10:05:00.000Z' });
    const again = await service.call(postJson('/api/confirmer', { t: token }));
    assert.equal(again.status, 200);
  });

  test('le lien du mail ne confirme pas tout seul : un GET ne fait rien', async () => {
    const service = setup({ confirmation: true });
    await service.call(postJson('/api/inscription', HAKO));
    const token = tokenFrom(service.mailer.sent[0]?.text ?? '');
    const response = await service.call(
      new Request(`https://hako.example/api/confirmer?t=${token}`),
    );
    assert.equal(response.status, 405);
    assert.equal(service.rows('SELECT statut FROM inscriptions')[0]?.statut, 'a_confirmer');
  });

  test('jeton expiré (plus de 7 jours) : 410', async () => {
    const service = setup({ confirmation: true });
    await service.call(postJson('/api/inscription', HAKO));
    const token = tokenFrom(service.mailer.sent[0]?.text ?? '');
    service.advance(7 * DAY + MINUTE);
    const response = await service.call(postJson('/api/confirmer', { t: token }));
    assert.equal(response.status, 410);
    assert.deepEqual(await response.json(), { status: 'expired' });
    assert.equal(service.rows('SELECT statut FROM inscriptions')[0]?.statut, 'a_confirmer');
  });

  test('jeton faux ou absent : 400', async () => {
    const service = setup({ confirmation: true });
    await service.call(postJson('/api/inscription', HAKO));
    for (const body of [{ t: 'faux' }, {}, { t: 12 }]) {
      const response = await service.call(postJson('/api/confirmer', body));
      assert.equal(response.status, 400);
      assert.deepEqual(await response.json(), { status: 'invalid' });
    }
  });

  test('confirmation par formulaire classique : 303 vers la page avec l’état', async () => {
    const service = setup({ confirmation: true });
    await service.call(postJson('/api/inscription', HAKO));
    const token = tokenFrom(service.mailer.sent[0]?.text ?? '');
    const response = await service.call(postForm('/api/confirmer', { t: token }, { origin: null }));
    assert.equal(response.status, 303);
    assert.equal(
      response.headers.get('location'),
      '/bientot/confirmer/?etat=confirmed#etat-confirmed',
    );
  });

  test('doublon à confirmer : au plus un e-mail toutes les 10 minutes, et l’ancien lien ne vaut plus', async () => {
    const service = setup({ confirmation: true });
    await service.call(postJson('/api/inscription', HAKO));
    const first = tokenFrom(service.mailer.sent[0]?.text ?? '');
    service.advance(5 * MINUTE);
    await service.call(postJson('/api/inscription', HAKO));
    assert.equal(service.mailer.sent.length, 1);
    service.advance(6 * MINUTE);
    await service.call(postJson('/api/inscription', { ...HAKO, prenom: 'Intrus' }));
    assert.equal(service.mailer.sent.length, 2);
    // Rien du nouvel envoi n'est repris, ni dans l'e-mail ni dans la base.
    assert.doesNotMatch(service.mailer.sent[1]?.text ?? '', /Intrus/);
    assert.equal(service.rows('SELECT prenom FROM inscriptions')[0]?.prenom, 'Camille');
    assert.equal((await service.call(postJson('/api/confirmer', { t: first }))).status, 400);
    const second = tokenFrom(service.mailer.sent[1]?.text ?? '');
    assert.equal((await service.call(postJson('/api/confirmer', { t: second }))).status, 200);
  });

  test('alerte à l’équipe à la confirmation, sans donnée personnelle', async () => {
    const service = setup({ confirmation: true, alertTo: 'alerte@exemple.fr' });
    await service.call(postJson('/api/inscription', PRO));
    const token = tokenFrom(service.mailer.sent[0]?.text ?? '');
    await service.call(postJson('/api/confirmer', { t: token }));
    const alert = service.mailer.sent.at(-1);
    assert.equal(alert?.to, 'alerte@exemple.fr');
    assert.equal(alert?.subject, 'Nouvelle inscription Hako Pro');
    assert.equal(alert?.text, 'Nouvelle inscription Hako Pro. Total\u00a0: 0 Home, 1 Pro.');
    assert.doesNotMatch(`${alert?.subject} ${alert?.text}`, /Sam|cabinet|Kiné/i);
  });

  test('sans confirmation : aucune alerte automatique', async () => {
    const service = setup({ confirmation: false, alertTo: 'alerte@exemple.fr' });
    await service.call(postJson('/api/inscription', PRO));
    assert.equal(service.mailer.sent.length, 0);
  });

  test('un échec d’envoi ne casse pas l’inscription et n’écrit pas l’adresse dans le journal', async () => {
    const service = setup({ confirmation: true });
    const logged: string[] = [];
    const original = console.error;
    console.error = (...args: unknown[]) => void logged.push(args.join(' '));
    service.mailer.send = async () => {
      throw new Error('550 camille@exemple.fr refusée');
    };
    try {
      const response = await service.call(postJson('/api/inscription', HAKO));
      assert.equal(response.status, 200);
    } finally {
      console.error = original;
    }
    assert.equal(logged.length, 1);
    assert.doesNotMatch(logged.join(''), /camille/i);
  });
});

describe('désinscription', () => {
  async function subscribed(confirmation = true) {
    const service = setup({ confirmation });
    await service.call(postJson('/api/inscription', HAKO));
    const mail = service.mailer.sent[0];
    const link = mail?.headers?.['List-Unsubscribe'] ?? '';
    const token = decodeURIComponent(link.slice(link.indexOf('?t=') + 3, -1));
    return { service, token };
  }

  test('jeton valide : la ligne est supprimée, une empreinte (pas l’adresse) va dans les oppositions', async () => {
    const { service, token } = await subscribed();
    const response = await service.call(
      postJson('/api/desinscription', { t: token }, { origin: null }),
    );
    assert.equal(response.status, 200);
    assert.deepEqual(await response.json(), { status: 'unsubscribed' });
    assert.equal(service.rows('SELECT * FROM inscriptions').length, 0);
    const oppositions = service.rows('SELECT * FROM oppositions');
    assert.equal(oppositions.length, 1);
    assert.doesNotMatch(JSON.stringify(oppositions), /camille|exemple/i);
    // Deuxième fois : même réponse.
    const again = await service.call(postJson('/api/desinscription', { t: token }));
    assert.equal(again.status, 200);
  });

  test('lien List-Unsubscribe ouvert dans un navigateur : vers la page, sans rien effacer', async () => {
    const { service, token } = await subscribed();
    const response = await service.call(
      new Request(`https://hako.example/api/desinscription?t=${encodeURIComponent(token)}`),
    );
    assert.equal(response.status, 303);
    assert.equal(response.headers.get('location'), `/bientot/desinscription/#t=${token}`);
    assert.equal(service.rows('SELECT * FROM inscriptions').length, 1);
  });

  test('en un clic depuis la messagerie (RFC 8058) : jeton dans l’adresse, sans Origin', async () => {
    const { service, token } = await subscribed();
    const request = new Request(
      `https://hako.example/api/desinscription?t=${encodeURIComponent(token)}`,
      {
        method: 'POST',
        headers: { 'content-type': 'application/x-www-form-urlencoded' },
        body: 'List-Unsubscribe=One-Click',
      },
    );
    const response = await service.call(request);
    assert.equal(response.status, 200);
    assert.equal(await response.text(), 'Désinscription faite.');
    assert.equal(service.rows('SELECT * FROM inscriptions').length, 0);
  });

  test('jeton faux : 400, rien n’est supprimé', async () => {
    const { service, token } = await subscribed();
    const id = token.split('.')[0];
    for (const t of [`${id}.faux`, 'faux', '']) {
      const response = await service.call(postJson('/api/desinscription', { t }));
      assert.equal(response.status, 400);
    }
    assert.equal(service.rows('SELECT * FROM inscriptions').length, 1);
  });

  test('formulaire de la page : 303 avec l’état', async () => {
    const { service, token } = await subscribed();
    const response = await service.call(postForm('/api/desinscription', { t: token }));
    assert.equal(
      response.headers.get('location'),
      '/bientot/desinscription/?etat=unsubscribed#etat-unsubscribed',
    );
  });

  test('sans confirmation, une réinscription après opposition n’enregistre rien (même réponse)', async () => {
    const service = setup({ confirmation: false });
    await service.call(postJson('/api/inscription', HAKO));
    const [row] = service.rows('SELECT id FROM inscriptions');
    const { unsubscribeTokenOf } = await import('../src/app.ts');
    const token = await unsubscribeTokenOf(
      { tokenSecret: 'secret-des-essais-0123456789' } as never,
      String(row?.id),
    );
    await service.call(postJson('/api/desinscription', { t: token }));
    const again = await service.call(postJson('/api/inscription', HAKO));
    assert.deepEqual(await again.json(), { status: 'received', confirmation: false });
    assert.equal(service.rows('SELECT * FROM inscriptions').length, 0);
  });

  test('avec confirmation, la réinscription exige le clic : l’opposition reste jusqu’à la confirmation', async () => {
    const { service, token } = await subscribed(true);
    await service.call(postJson('/api/desinscription', { t: token }));
    service.advance(60 * MINUTE);
    await service.call(postJson('/api/inscription', HAKO));
    assert.equal(service.rows('SELECT * FROM inscriptions').length, 1);
    assert.equal(service.rows('SELECT * FROM oppositions').length, 1);
    const confirmToken = tokenFrom(service.mailer.sent.at(-1)?.text ?? '');
    await service.call(postJson('/api/confirmer', { t: confirmToken }));
    assert.equal(service.rows('SELECT * FROM oppositions').length, 0);
  });
});
