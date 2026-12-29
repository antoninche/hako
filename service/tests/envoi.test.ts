import assert from 'node:assert/strict';
import { describe, test } from 'node:test';
import { GMAIL, smtpMailer, type SmtpConnection, type SmtpEmail } from '../src/envoi/smtp.ts';

describe('envoi SMTP', () => {
  const settings = {
    ...GMAIL,
    user: 'projet@gmail.example',
    password: 'mot-de-passe-application',
    fromName: 'HAKO',
    clientName: 'hako.example',
  };

  test('Gmail : port 465, TLS dès la connexion, identifiants, texte brut et en-têtes', async () => {
    const calls: [SmtpConnection, SmtpEmail][] = [];
    const mailer = smtpMailer(
      settings,
      async (connection, email) => void calls.push([connection, email]),
    );
    await mailer.send({
      to: 'camille@exemple.fr',
      subject: 'Confirmez votre inscription à la liste Hako Home',
      text: 'Bonjour Camille,\n. ligne qui commence par un point',
      headers: { 'List-Unsubscribe-Post': 'List-Unsubscribe=One-Click' },
    });
    const [[connection, email] = []] = calls;
    assert.equal(connection?.host, 'smtp.gmail.com');
    assert.equal(connection?.port, 465);
    assert.equal(connection?.secure, true);
    assert.equal(connection?.startTls, false);
    assert.deepEqual(connection?.credentials, {
      username: 'projet@gmail.example',
      password: 'mot-de-passe-application',
    });
    assert.deepEqual(email?.from, { name: 'HAKO', email: 'projet@gmail.example' });
    assert.equal(email?.to, 'camille@exemple.fr');
    assert.equal(email?.headers['List-Unsubscribe-Post'], 'List-Unsubscribe=One-Click');
    assert.equal('html' in (email ?? {}), false);
  });

  test('un retour à la ligne dans un en-tête est refusé', async () => {
    const mailer = smtpMailer(settings, async () => {});
    await assert.rejects(
      mailer.send({ to: 'a@exemple.fr\r\nBcc: b@exemple.fr', subject: 'x', text: 'x' }),
      /Retour à la ligne/,
    );
    await assert.rejects(mailer.send({ to: 'a@exemple.fr', subject: 'x\ny', text: 'x' }));
  });
});
