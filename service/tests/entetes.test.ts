import assert from 'node:assert/strict';
import { describe, test } from 'node:test';
import { headersFile, securityHeaders } from '../../site/scripts/securite/entetes.mjs';
import { withSecurityHeaders } from '../src/entetes.ts';
import { listPages } from '../scripts/pages.mjs';
import { mkdtemp, mkdir, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';

describe('en-têtes de sécurité, source unique', () => {
  test('les réponses du Worker reçoivent les mêmes en-têtes que _headers', () => {
    const response = withSecurityHeaders(Response.json({ status: 'received' }), true);
    for (const [name, value] of Object.entries(securityHeaders({ https: true }))) {
      assert.equal(response.headers.get(name), value);
      assert.ok(headersFile().includes(`  ${name}: ${value}\n`), name);
    }
    assert.match(response.headers.get('content-security-policy') ?? '', /form-action 'self'/);
    assert.match(
      response.headers.get('content-security-policy') ?? '',
      /upgrade-insecure-requests/,
    );
  });

  test('en HTTP local, pas de upgrade-insecure-requests ; une redirection garde Location', () => {
    const redirect = new Response(null, { status: 303, headers: { Location: '/bientot/merci/' } });
    const response = withSecurityHeaders(redirect, false);
    assert.equal(response.status, 303);
    assert.equal(response.headers.get('location'), '/bientot/merci/');
    assert.doesNotMatch(response.headers.get('content-security-policy') ?? '', /upgrade/);
    assert.equal(response.headers.get('x-content-type-options'), 'nosniff');
  });

  test('_headers : toutes les adresses, et cache long pour /_astro/ et /fonts/', () => {
    const file = headersFile();
    assert.match(file, /^# .*\n\/\*\n/);
    assert.match(file, /\/_astro\/\*\n {2}Cache-Control: public, max-age=31536000, immutable/);
  });
});

describe('liste des pages comptées', () => {
  test('chaque index.html du site construit donne un chemin terminé par « / »', async () => {
    const dist = await mkdtemp(path.join(os.tmpdir(), 'pages-'));
    await mkdir(path.join(dist, 'bientot', 'pro'), { recursive: true });
    await mkdir(path.join(dist, '_astro'), { recursive: true });
    for (const file of [
      'index.html',
      'bientot/index.html',
      'bientot/pro/index.html',
      '404.html',
      '_astro/a.js',
    ]) {
      await writeFile(path.join(dist, file), '');
    }
    assert.deepEqual(await listPages(dist), ['/', '/bientot/', '/bientot/pro/']);
  });
});
