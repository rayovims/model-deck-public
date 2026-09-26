import { test } from 'node:test';
import assert from 'node:assert/strict';
import { sourceUrl } from '../lib/chat-media';
import { permittedPath } from '../lib/proxy-policy';
void test('source links allow web URLs and reject executable or credential-bearing URLs', () => {
  for (const value of [
    'javascript:alert(1)',
    'data:text/html,x',
    'file:///etc/passwd',
    'https://user:secret@example.org',
    'not a URL',
  ])
    assert.equal(sourceUrl(value), null);
  assert.equal(
    sourceUrl('https://example.org/source'),
    'https://example.org/source',
  );
});
void test('source links refuse loopback, LAN and intranet addresses', () => {
  for (const value of [
    'http://localhost:4310/api/deck/state',
    'http://127.0.0.1:8080',
    'http://0x7f.1/',
    'http://2130706433/',
    'http://192.168.1.1/admin',
    'http://10.0.0.2',
    'http://172.20.1.1',
    'http://169.254.169.254/latest',
    'http://100.100.1.1',
    'http://[::1]/',
    'http://[fd00::1]/',
    'http://[::ffff:192.168.1.1]/',
    'http://router/',
    'http://spark.local/',
    'http://models.localhost./',
  ])
    assert.equal(sourceUrl(value), null, value);
  for (const value of [
    'http://93.184.215.14/',
    'https://[2606:4700::1111]/',
    'https://huggingface.co/Qwen',
  ])
    assert.equal(sourceUrl(value), value, value);
});
void test('storage and search settings use exact owner routes', () => {
  for (const [method, path] of [
    ['GET', 'storage'],
    ['POST', 'storage/preview-delete'],
    ['POST', 'storage/delete'],
    ['PUT', 'settings/brave'],
  ])
    assert.equal(permittedPath(method, path), true);
  for (const [method, path] of [
    ['DELETE', 'storage'],
    ['POST', 'storage/delete-all'],
    ['GET', 'settings/brave'],
    ['POST', 'web/fetch'],
    ['POST', 'storage/../../shell'],
  ])
    assert.equal(permittedPath(method, path), false);
});
