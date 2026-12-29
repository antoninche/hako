# Service des listes d'attente

Un seul Worker Cloudflare : il sert les pages du site (`../site/dist`) et le
service `/api/*` des listes d'attente HAKO et HAKO Pro. Base D1 (SQLite) créée
en Union européenne. Rien ici n'est secret ; les secrets se tapent avec
`npx wrangler secret put NOM`.

- `src/app.ts` : le service, en API Web standard (`handle(request, deps)`).
- `src/stockage/` : toutes les requêtes SQL (`store.ts`), D1 en ligne, SQLite pour les essais.
- `src/envoi/` : envoi des e-mails, `journal` (rien ne part) ou `smtp` (Gmail, port 465).
- `src/textes.ts` : textes des e-mails.
- `migrations/` : schéma de la base, appliqué à la main.
- Règles des champs : `../site/src/lib/liste/regles.ts`, partagées avec le site.
- En-têtes de sécurité : `../site/scripts/securite/entetes.mjs`, source unique.

## Commandes

```sh
npm test                         # essais (Node, SQLite en mémoire)
npm run check                    # types
cp .dev.vars.exemple .dev.vars   # une fois, puis remplacer les valeurs
npm run migrations:local         # base locale
npm run dev                      # site et service sur http://localhost:8787
npm run liste:compte             # nombre d'inscrits (ajouter -- --local pour la base locale)
npm run export -- ~/hako-listes   # CSV, dans un dossier hors du dépôt
npm run migrations:en-ligne      # base en ligne, après relecture de la migration
```

Le site doit être construit avant `npm run dev` (`cd ../site && npm run build`).
`npm run entetes` réécrit `../site/public/_headers`.

## Mise en ligne

1. `npx wrangler login`, puis `npx wrangler d1 create hako-liste --jurisdiction eu`,
   et recopier l'identifiant dans `wrangler.toml` (`database_id`).
2. `npx wrangler secret put SECRET_JETONS`, puis `CLE_OPPOSITIONS` : deux longues
   suites au hasard, différentes.
3. `npm run migrations:en-ligne`, puis `npx wrangler deploy`.
4. Après l'essai d'envoi par Gmail : `ENVOI = "smtp"`, `SMTP_UTILISATEUR`,
   `npx wrangler secret put SMTP_MOT_DE_PASSE` (mot de passe d'application),
   `ALERTE_A`, puis `CONFIRMATION = "oui"`. La purge de chaque nuit n'efface
   que les inscriptions non confirmées 30 jours après leur dernier e-mail de
   confirmation : celles d'avant, qui n'en ont reçu aucun, restent.

Les 3 ans de conservation ne sont appliqués par aucune purge : c'est une tâche
à faire à la main chaque année.
