import { index, integer, sqliteTable, text } from 'drizzle-orm/sqlite-core';

export const authLinks = sqliteTable(
  'auth_links',
  {
    hash: text('hash').primaryKey(),
    email: text('email').notNull(),
    returnTo: text('returnTo').notNull(),
    expiresAt: integer('expiresAt').notNull(),
  },
  (table) => [index('auth_links_expiry').on(table.expiresAt)],
);

export const authSessions = sqliteTable(
  'auth_sessions',
  {
    hash: text('hash').primaryKey(),
    email: text('email').notNull(),
    expiresAt: integer('expiresAt').notNull(),
  },
  (table) => [index('auth_sessions_expiry').on(table.expiresAt)],
);

export const authOAuth = sqliteTable(
  'auth_oauth',
  {
    hash: text('hash').primaryKey(),
    verifier: text('verifier').notNull(),
    nonce: text('nonce').notNull(),
    returnTo: text('returnTo').notNull(),
    expiresAt: integer('expiresAt').notNull(),
  },
  (table) => [index('auth_oauth_expiry').on(table.expiresAt)],
);

export const authLimits = sqliteTable(
  'auth_limits',
  {
    key: text('key').primaryKey(),
    count: integer('count').notNull(),
    expiresAt: integer('expiresAt').notNull(),
  },
  (table) => [index('auth_limits_expiry').on(table.expiresAt)],
);
