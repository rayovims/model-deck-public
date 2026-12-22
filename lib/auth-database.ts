import { mkdirSync } from 'node:fs';
import { dirname } from 'node:path';
import { DatabaseSync } from 'node:sqlite';

// Sign-in links, sessions and rate limits. Nothing else is stored here, so
// losing the file only signs the owner out.
const TABLES = `
CREATE TABLE IF NOT EXISTS auth_limits (key TEXT PRIMARY KEY NOT NULL, count INTEGER NOT NULL, expiresAt INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS auth_links (hash TEXT PRIMARY KEY NOT NULL, email TEXT NOT NULL, returnTo TEXT NOT NULL, expiresAt INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS auth_oauth (hash TEXT PRIMARY KEY NOT NULL, verifier TEXT NOT NULL, nonce TEXT NOT NULL, returnTo TEXT NOT NULL, expiresAt INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS auth_sessions (hash TEXT PRIMARY KEY NOT NULL, email TEXT NOT NULL, expiresAt INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS auth_limits_expiry ON auth_limits (expiresAt);
CREATE INDEX IF NOT EXISTS auth_links_expiry ON auth_links (expiresAt);
CREATE INDEX IF NOT EXISTS auth_oauth_expiry ON auth_oauth (expiresAt);
CREATE INDEX IF NOT EXISTS auth_sessions_expiry ON auth_sessions (expiresAt);
`;

export function openAuthDatabase(path: string) {
  if (path !== ':memory:') mkdirSync(dirname(path), { recursive: true });
  const db = new DatabaseSync(path);
  db.exec('PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000;');
  db.exec(TABLES);
  return db;
}
