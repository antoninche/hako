/**
 * Jetons et empreintes, avec l'API Web standard (crypto.subtle) seulement.
 */

const encoder = new TextEncoder();

/** Base64 sans « + », « / » ni « = » : utilisable tel quel dans une adresse. */
export function base64url(bytes: Uint8Array): string {
  let binary = '';
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

/** Jeton au hasard de 32 octets (256 bits). */
export function randomToken(): string {
  return base64url(crypto.getRandomValues(new Uint8Array(32)));
}

/** Empreinte SHA-256 d'un texte. */
export async function sha256(text: string): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', encoder.encode(text));
  return base64url(new Uint8Array(digest));
}

/** HMAC-SHA-256 d'un texte avec une clé secrète. */
export async function hmac(key: string, text: string): Promise<string> {
  const cryptoKey = await crypto.subtle.importKey(
    'raw',
    encoder.encode(key),
    { name: 'HMAC', hash: 'SHA-256' },
    false,
    ['sign'],
  );
  const signature = await crypto.subtle.sign('HMAC', cryptoKey, encoder.encode(text));
  return base64url(new Uint8Array(signature));
}

/** Compare deux textes en un temps qui ne dépend pas de l'endroit où ils diffèrent. */
export function sameText(a: string, b: string): boolean {
  const left = encoder.encode(a);
  const right = encoder.encode(b);
  let difference = left.length ^ right.length;
  for (let index = 0; index < left.length; index += 1) {
    difference |= (left[index] ?? 0) ^ (right[index % (right.length || 1)] ?? 0);
  }
  return difference === 0;
}
