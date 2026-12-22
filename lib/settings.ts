import type { DatabaseSync } from 'node:sqlite';
import { openAuthDatabase } from './auth-database';
import { modelDeckEnvironment } from './environment';

const values = modelDeckEnvironment(process.env);

export const setting = (name: string) => values[name] ?? '';

let opened: DatabaseSync | undefined;
export const authDatabase = () =>
  (opened ??= openAuthDatabase(
    setting('DATABASE_PATH') || './data/auth.sqlite',
  ));
