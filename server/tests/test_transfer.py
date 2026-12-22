import errno
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import support
import deck_transfer as d


class Response(io.BytesIO):
    def __init__(self, body, status=200, headers=None):
        super().__init__(body); self.status = status; self.headers = headers or {}


class TransferTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.root = Path(self.tmp.name).resolve() / 'models'
        self.content = b'diagnostic model bytes'; self.events = []; self.calls = []
        self.spec = {'id': 'a'*24, 'repo': 'test/diagnostic', 'revision': 'b'*40,
                     'files': [self.item('model.gguf', self.content)]}
        self.disk = patch.object(d.shutil, 'disk_usage', return_value=SimpleNamespace(free=100*1024**3)); self.disk.start()
    def tearDown(self): self.disk.stop(); self.tmp.cleanup()
    def item(self, name, content): return {'name': name, 'size': len(content), 'sha256': hashlib.sha256(content).hexdigest()}
    def opener(self, body=None, status=200, headers=None):
        def opened(request, timeout):
            self.calls.append(request)
            return Response(self.content if body is None else body, status, headers)
        return SimpleNamespace(open=opened)
    def run_transfer(self, **kwargs): d.transfer(self.spec, self.root, d.Control(), report=lambda **event:self.events.append(event), opener=kwargs.pop('opener', self.opener()), **kwargs)
    def stage(self, name, data):
        path = self.root/'.partial'/self.spec['id']/name; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(data)
    def test_verifies_and_publishes_atomically_and_idempotently(self):
        self.run_transfer(); final=self.root/self.spec['id']
        self.assertEqual((final/'model.gguf').read_bytes(), self.content)
        self.assertEqual(json.loads((final/'.model-deck.json').read_text())['revision'], self.spec['revision'])
        self.assertFalse((self.root/'.partial'/self.spec['id']).exists())
        self.run_transfer(); self.assertEqual(len(self.calls),1); self.assertEqual(self.events[-1]['status'],'completed')
    def test_range_resume(self):
        self.stage('model.gguf', self.content[:7])
        self.run_transfer(opener=self.opener(self.content[7:],206,{'Content-Range':f'bytes 7-{len(self.content)-1}/{len(self.content)}'}))
        self.assertEqual(self.calls[0].get_header('Range'),'bytes=7-')
    def test_range_ignored_restarts_file(self):
        self.stage('model.gguf',self.content[:7]); self.run_transfer()
        self.assertEqual((self.root/self.spec['id']/'model.gguf').read_bytes(),self.content)
    def test_wrong_range_is_rejected(self):
        self.stage('model.gguf',self.content[:7])
        with self.assertRaises(ValueError): self.run_transfer(opener=self.opener(self.content[7:],206,{'Content-Range':f'bytes 7-999/{len(self.content)}'}))
        self.assertFalse((self.root/self.spec['id']).exists())
    def test_corrupt_content_is_not_published_and_can_retry(self):
        with self.assertRaises(ValueError): self.run_transfer(opener=self.opener(b'x'*len(self.content)))
        self.assertFalse((self.root/self.spec['id']).exists()); self.run_transfer()
    def test_resume_counts_all_existing_shards(self):
        self.spec['files']=[self.item('one.gguf',self.content),self.item('two.gguf',self.content)]
        for name in ['one.gguf','two.gguf']:self.stage(name,self.content)
        with patch.object(d.shutil,'disk_usage',return_value=SimpleNamespace(free=d.RESERVE+1)):self.run_transfer()
        self.assertFalse(self.calls)
    def test_git_blob_hash_and_empty_file(self):
        self.spec['files']=[{'name':'config.json','size':0,'oid':hashlib.sha1(b'blob 0\0').hexdigest()}]
        self.run_transfer();self.assertEqual((self.root/self.spec['id']/'config.json').read_bytes(),b'')
    def test_cancel_keeps_partial_without_publication(self):
        self.stage('model.gguf',self.content[:7]); control=d.Control();control.cancelled.set()
        with self.assertRaises(d.Cancelled):d.transfer(self.spec,self.root,control,opener=self.opener())
        self.assertFalse((self.root/self.spec['id']).exists());self.assertTrue((self.root/'.partial'/self.spec['id']/'model.gguf').exists())
    def test_eof_cancels_worker(self):
        control=d.Control();control.read(io.StringIO(''));self.assertTrue(control.cancelled.is_set())
    def test_untrusted_manifest_paths_and_reserved_names(self):
        for name in ['../escape','/absolute','a/../b','a\\b','.model-deck.json','a//b']:
            with self.subTest(name=name),self.assertRaises(ValueError):d.validate_spec({**self.spec,'files':[self.item(name,self.content)]})
        with self.assertRaises(ValueError):d.validate_spec({**self.spec,'files':[self.item('a',b''),self.item('a/b',b'')]})
    def test_symlink_cannot_escape_storage(self):
        self.root.mkdir();(self.root/'.partial').symlink_to(Path(self.tmp.name),target_is_directory=True)
        with self.assertRaises(ValueError):self.run_transfer()
    def test_redirect_restrictions_and_token_stripping(self):
        import urllib.request
        request=urllib.request.Request('https://huggingface.co/test',headers={'Authorization':'Bearer private-token'})
        redirect=d.HubRedirect()
        for url in ['http://huggingface.co/a','https://evil.test/a','https://huggingface.co.evil.test/a','https://user@huggingface.co/a']:
            with self.subTest(url=url),self.assertRaises(ValueError):redirect.redirect_request(request,None,302,'',{},url)
        target=redirect.redirect_request(request,None,302,'',{},'https://cdn-lfs.hf.co/a')
        self.assertIsNone(target.get_header('Authorization'))
    def test_a_disk_that_fills_mid_download_fails_at_once_as_disk_full(self):
        real_open = d.Path.open
        class Full(io.BytesIO):
            def write(self, block): raise OSError(errno.ENOSPC, 'No space left on device')
        def opening(path, mode='r', *args, **kwargs):
            return Full() if 'w' in mode or 'a' in mode else real_open(path, mode, *args, **kwargs)
        with patch.object(d.Path, 'open', opening), patch.object(d.time, 'sleep') as retried, self.assertRaises(d.DiskFull):
            self.run_transfer()
        retried.assert_not_called()
    def test_disk_reserve_prevents_download(self):
        with patch.object(d.shutil,'disk_usage',return_value=SimpleNamespace(free=d.RESERVE)),self.assertRaises(ValueError):self.run_transfer()
        self.assertFalse(self.calls)


if __name__ == '__main__': unittest.main()
