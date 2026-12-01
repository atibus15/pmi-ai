-- Runs once on first database initialisation.
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- Separate database for automated tests (make test).
SELECT 'CREATE DATABASE pmij_test'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'pmij_test')\gexec
\connect pmij_test
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
