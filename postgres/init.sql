-- Extensions activées au démarrage du conteneur PostgreSQL
-- pg_trgm  : recherche full-text par trigrammes (recherche produits)
-- unaccent : ignore les accents dans les recherches (café = cafe)
-- uuid-ossp: génération UUID v4 pour les PKs

CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS unaccent;
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
