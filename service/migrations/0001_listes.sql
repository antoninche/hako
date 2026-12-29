-- Listes d'attente HAKO et HAKO Pro.
-- Lancer à la main : npm run migrations:local, puis npm run migrations:en-ligne.

-- Une ligne par inscription, pour les deux listes. Les colonnes des champs
-- portent le nom des champs de site/src/lib/liste/regles.ts.
CREATE TABLE inscriptions (
  id TEXT PRIMARY KEY,
  liste TEXT NOT NULL CHECK (liste IN ('hako', 'pro')),
  email TEXT NOT NULL,
  prenom TEXT NOT NULL,
  code_postal TEXT,
  foyer TEXT,
  origine TEXT,
  entreprise TEXT,
  metier TEXT,
  postes INTEGER,
  telephone TEXT,
  offres INTEGER NOT NULL DEFAULT 0 CHECK (offres IN (0, 1)),
  statut TEXT NOT NULL CHECK (statut IN ('a_confirmer', 'confirme')),
  texte_version TEXT NOT NULL,
  page TEXT,
  cree_le TEXT NOT NULL,
  confirme_le TEXT,
  maj_le TEXT NOT NULL,
  -- Empreinte SHA-256 du jeton de confirmation : le jeton lui-même n'est pas gardé.
  jeton_hash TEXT,
  jeton_expire_le TEXT,
  -- Dernier e-mail de confirmation envoyé (au plus un toutes les 10 minutes).
  courriel_le TEXT,
  UNIQUE (liste, email)
);
CREATE INDEX inscriptions_jeton ON inscriptions (jeton_hash);
CREATE INDEX inscriptions_statut ON inscriptions (statut, cree_le);

-- Personnes désinscrites : HMAC de « liste:email » avec une clé dédiée, gardé 3 ans.
CREATE TABLE oppositions (
  email_hash TEXT PRIMARY KEY,
  le TEXT NOT NULL
);

-- Compteurs de l'anti-spam : la clé est l'IP brouillée (HMAC, sel du jour),
-- jamais l'IP en clair. Fenêtre : « AAAA-MM-JJ » ou « AAAA-MM-JJTHH ». Effacés chaque jour.
CREATE TABLE limites (
  cle TEXT NOT NULL,
  fenetre TEXT NOT NULL,
  compte INTEGER NOT NULL,
  PRIMARY KEY (cle, fenetre)
);

-- Pages vues par jour, sans cookie, sans IP, sans identifiant. Gardées 25 mois.
CREATE TABLE vues (
  jour TEXT NOT NULL,
  chemin TEXT NOT NULL,
  compte INTEGER NOT NULL,
  PRIMARY KEY (jour, chemin)
);
