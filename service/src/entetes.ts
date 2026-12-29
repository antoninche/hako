/**
 * En-têtes de sécurité des réponses du Worker. Cloudflare n'applique pas le
 * fichier _headers aux réponses produites par un Worker : on y ajoute donc les
 * mêmes en-têtes, pris à la même source (site/scripts/securite/entetes.mjs).
 */
import { securityHeaders } from '../../site/scripts/securite/entetes.mjs';

export function withSecurityHeaders(response: Response, https: boolean): Response {
  const copy = new Response(response.body, response);
  for (const [name, value] of Object.entries(securityHeaders({ https }))) {
    if (!copy.headers.has(name)) copy.headers.set(name, value);
  }
  return copy;
}
