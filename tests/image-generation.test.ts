import assert from 'node:assert/strict';
import { test } from 'node:test';
import { imagePath, imageUrl } from '../lib/image-generation';
import { permittedPath } from '../lib/proxy-policy';
void test('image routes expose only scoped owner operations and generated files', () => {
  for (const [method, path] of [
    ['GET', 'images'],
    ['POST', 'images/jobs'],
    ['POST', 'images/instances/fixture-comfy/free'],
    ['POST', 'images/instances/fixture-comfy/start'],
    ['POST', 'images/instances/fixture-comfy/stop'],
    ['GET', `images/jobs/${'a'.repeat(24)}/files/0`],
  ]) {
    assert(imagePath(method, path));
    assert(permittedPath(method, path));
  }
  for (const path of [
    'images/instances/fixture-comfy/submit',
    'images/instances/fixture-comfy/prompt',
    'images/jobs/bad/files/0',
    `images/jobs/${'a'.repeat(24)}/files/../0`,
    `images/jobs/${'a'.repeat(24)}/files/0?filename=secret`,
    'https://example.com/image.png',
  ]) {
    assert(!imagePath('GET', path));
    assert(!imagePath('POST', path));
    assert.equal(imageUrl(path), undefined);
  }
});
