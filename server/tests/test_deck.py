import asyncio
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, call, patch
import httpx
import support
from support import s, MODEL, Chunks, sse, Conflict, API_KEY
from model_deck_server.deck import repository_id
from model_deck_server.tasks import OwnedTask


class DeckGuardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name).resolve();self.key=API_KEY
        support.configure(self.root)
        self.patches=[patch.object(s,'RT',s.Runtime())]
        for p in self.patches:p.start()
        self.parts=sse({'choices':[{'delta':{'content':'OK'},'finish_reason':None}]},b'data: [DONE]\n\n');self.payloads=[]
        def upstream(req):
            if req.url.path=='/v1/models':return httpx.Response(200,json={'data':[{'id':MODEL,'name':MODEL}]})
            if req.url.path=='/running':return httpx.Response(200,json={'running':[{'model':MODEL,'state':'ready'}]})
            if req.url.path=='/api/ps':return httpx.Response(200,json={'models':[]})
            if req.url.path=='/v1/chat/completions':
                self.payloads.append(json.loads(req.content));return httpx.Response(200,stream=Chunks(list(self.parts),delay=.001),headers={'content-type':'text/event-stream'})
            if req.url.path.endswith('/metrics'):return httpx.Response(404)
            raise AssertionError((req.method,req.url.path))
        s.RT.http=httpx.AsyncClient(transport=httpx.MockTransport(upstream));self.deck=s.deck_runtime()
        self.client=httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app),base_url='http://fixture:9410',headers={'Authorization':'Bearer '+self.key})
    async def asyncTearDown(self):
        await self.deck.close();await self.client.aclose();await s.RT.http.aclose()
        for p in reversed(self.patches):p.stop()
        self.tmp.cleanup()
    async def finish(self,ident,data):
        await asyncio.wait_for(self.deck.send_chat(ident,data),2)
        task=self.deck.chat_tasks.get(ident)
        if task:await asyncio.wait_for(asyncio.shield(task),2)
        return self.deck.chat_public(self.deck.db.get('chats',ident))
    async def test_stop_before_worker_start_releases_all_ownership(self):
        ident=self.deck.new_chat(MODEL)['id'];original=self.deck.db.put;stops=[]
        def put(table,key,value):
            original(table,key,value)
            if table=='chats' and key==ident and value.get('activeRequest') and not stops:stops.append(asyncio.create_task(self.deck.stop_chat(ident)))
        with patch.object(self.deck.db,'put',side_effect=put):
            await asyncio.wait_for(self.deck.send_chat(ident,{'content':'cancel'}),2);await asyncio.wait_for(stops[0],2)
        row=self.deck.chat_public(self.deck.db.get('chats',ident))
        self.assertIsNone(row['activeRequest']);self.assertEqual(row['messages'][-1]['status'],'cancelled');self.assertFalse(s.RT.requests);self.assertFalse(self.deck.chat_tasks)
    async def test_retry_replaces_last_exchange_with_exact_payload(self):
        ident=self.deck.new_chat(MODEL)['id'];await self.finish(ident,{'content':'Earlier context'})
        await self.finish(ident,{'content':'Exact question','system':'system canary','temperature':.23,'top_p':.81,'max_tokens':64,'seed':37})
        original=self.payloads[-1]
        row=await self.finish(ident,{'retry':True,'content':'Ignore this replacement'})
        self.assertEqual(self.payloads[-1],original);self.assertEqual(len(row['messages']),4);self.assertEqual(row['messages'][-2]['content'],'Exact question')
    async def test_truncated_utf8_stream_preserves_partial_and_fails(self):
        ident=self.deck.new_chat(MODEL)['id'];raw=('data: '+json.dumps({'choices':[{'delta':{'content':'partial ☃'}}]},ensure_ascii=False)+'\n\n').encode();cut=raw.index('☃'.encode())+1
        self.parts=[raw[:cut],raw[cut:cut+1],raw[cut+1:]];row=await self.finish(ident,{'content':'fixture'});reply=row['messages'][-1]
        self.assertEqual(reply['content'],'partial ☃');self.assertEqual(reply['status'],'failed');self.assertIn('interrupted',reply['error']);self.assertIsNone(row['activeRequest']);self.assertFalse(s.RT.requests);self.assertEqual(self.deck.traces[reply['id']].data['status'],'failed')
    def state_bytes(self):
        return b''.join(p.read_bytes() for p in self.deck.db.path.parent.glob(self.deck.db.path.name+'*'))
    async def test_deleted_chat_leaves_no_trace_in_the_state_files(self):
        # Another open connection keeps the write-ahead log file from being removed when the server's connections close.
        other=sqlite3.connect(self.deck.db.path);self.addCleanup(other.close);other.execute('SELECT 1 FROM chats').fetchall()
        ident=self.deck.new_chat(MODEL)['id'];chat=await self.finish(ident,{'content':'DELETE_TITLE_CANARY'});legacy='d'*24
        self.deck.db.put('requests',legacy,{'id':legacy,'chatId':ident,'startedAt':1});self.deck.db.put('request_details',legacy,{'sealed':s.seal({'rounds':[]})})
        self.assertFalse(b'DELETE_TITLE_CANARY' in self.state_bytes());self.assertTrue(self.deck.db.get('chats',ident)['sealed'].encode() in self.state_bytes())
        self.assertEqual((await self.client.delete('/bridge/model-deck/chats/'+ident)).json(),{'deleted':True})
        self.assertIsNone(self.deck.db.get('chats',ident));self.assertIsNone(self.deck.db.get('requests',legacy));self.assertIsNone(self.deck.db.get('request_details',legacy))
        self.assertNotIn(chat['messages'][-1]['id'],self.deck.traces);self.assertEqual((await self.client.get('/bridge/model-deck/requests')).json()['requests'],[])
        # Every sealed value starts with the Fernet version prefix; none may survive in the database or its log.
        self.assertFalse(b'gAAAAA' in self.state_bytes())
    async def test_restart_seals_old_titles_and_removes_recorded_chat_requests(self):
        db=self.deck.db
        with db.connect() as c:c.execute('PRAGMA user_version=0')
        db.put('chats','c'*24,{'id':'c'*24,'title':'OLD_TITLE_CANARY','model':MODEL,'createdAt':1,'updatedAt':1,'activeRequest':None,'sealed':s.seal([]),'options':s.seal({'system':''})})
        db.put('requests','a'*24,{'id':'a'*24,'chatId':'c'*24,'startedAt':1});db.put('request_details','a'*24,{'sealed':s.seal({'rounds':[]})})
        db.put('requests','b'*24,{'id':'b'*24,'source':'personal','startedAt':2})
        # A long chat an earlier server deleted without secure_delete stays readable in the file's free pages.
        earlier=sqlite3.connect(db.path);earlier.execute('PRAGMA secure_delete=OFF')
        with earlier:earlier.execute('INSERT INTO chats VALUES(?,?,?)',('e'*24,json.dumps({'title':'DELETED_EARLIER_CANARY'*2000}),1))
        with earlier:earlier.execute('DELETE FROM chats WHERE id=?',('e'*24,))
        earlier.close();self.assertTrue(b'DELETED_EARLIER_CANARY' in self.state_bytes())
        await self.deck.close();s.RT.deck=None;self.deck=s.deck_runtime()
        self.assertEqual([c['title'] for c in self.deck.chats()],['OLD_TITLE_CANARY'])
        for canary in (b'OLD_TITLE_CANARY',b'DELETED_EARLIER_CANARY'):self.assertFalse(canary in self.state_bytes(),canary)
        self.assertIsNone(self.deck.db.get('requests','a'*24));self.assertIsNone(self.deck.db.get('request_details','a'*24));self.assertIsNotNone(self.deck.db.get('requests','b'*24))
    async def test_settings_and_token_survive_restart_encrypted(self):
        ident=self.deck.new_chat(MODEL)['id'];options={'system':'SETTINGS_SECRET_CANARY','temperature':.31,'top_p':.87,'max_tokens':73,'seed':17}
        response=await self.client.put(f'/bridge/model-deck/chats/{ident}/settings',json=options);self.assertEqual(response.status_code,200,response.text);self.assertEqual(response.json()['parameters'],options)
        token='hf_'+'T'*32;response=await self.client.put('/bridge/model-deck/settings/huggingface',json={'token':token});self.assertEqual(response.json(),{'hasHubToken':True})
        self.assertNotIn(options['system'],json.dumps(self.deck.db.get('chats',ident)));self.assertNotIn(token,json.dumps(self.deck.db.get('settings','huggingface')))
        await self.deck.close();s.RT.deck=None;self.deck=s.deck_runtime();self.assertEqual(self.deck.token(),token)
        await self.finish(ident,{'content':'Use saved settings'});self.assertEqual(self.payloads[-1]['messages'][0],{'role':'system','content':options['system']})
        for key in ('temperature','max_tokens','top_p','seed'):self.assertEqual(self.payloads[-1][key],options[key])
    async def test_one_key_and_listeners_are_isolated(self):
        path='/bridge/model-deck/requests'
        self.assertEqual((await self.client.get(path)).status_code,200);self.assertEqual((await self.client.get(path,headers={'Authorization':'Bearer other-'+'x'*40})).status_code,401)
        self.assertEqual((await self.client.get('/bridge/audit')).status_code,404)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app),base_url='http://fixture:9292') as lan:self.assertEqual((await lan.get(path,headers={'Authorization':'Bearer '+self.key})).status_code,404)
    async def test_quarantine_blocks_controls_and_chat(self):
        await s.quarantine('fixture')
        with self.assertRaises(Conflict):await self.deck.start_control('unload',{})
        ident=self.deck.new_chat(MODEL)['id']
        with self.assertRaises(Conflict):await self.deck.send_chat(ident,{'content':'Should never reach runtime'})
        self.assertFalse(self.payloads);self.assertFalse(s.RT.requests)
    async def test_unknown_models_rejected_before_guard_admission(self):
        ident=self.deck.new_chat('invented')['id']
        with self.assertRaises(Conflict):await self.deck.send_chat(ident,{'content':'fixture'})
        self.assertFalse(s.RT.requests)
    async def test_control_prestart_cancellation_runs_cleanup(self):
        original=self.deck.operations;settled=[]
        async def unload():settled.append(True);return True
        with patch.object(s,'unload',side_effect=unload),patch.object(s,'clear_other_domain',AsyncMock()),patch.object(s,'end_load'):
            ident,deadline=await self.deck.begin_control('unload');started=asyncio.Event();task=OwnedTask(self.deck.run_control(ident,deadline,'unload',{},started));s.RT.requests[ident]['task']=task;task.cancel();await asyncio.wait_for(task,2)
        self.assertTrue(started.is_set());self.assertFalse(s.RT.requests);self.assertEqual(s.DB.setting('deck.control-pending'),'');self.assertTrue(settled)
    async def test_paused_download_does_not_restart_and_cancel_is_durable(self):
        ident='a'*24;row={'id':ident,'status':'queued','createdAt':time.time(),'generation':0,'destinations':['head'],'total':50,'targets':{}}
        self.deck.db.put('downloads',ident,row);await self.deck.download_action(ident,'pause');await self.deck.tick();self.assertFalse(self.deck.download_tasks)
        await self.deck.download_action(ident,'cancel');self.assertEqual(self.deck.db.get('downloads',ident)['status'],'cancelled')
    async def test_a_disk_that_fills_mid_download_names_the_machine_and_its_free_space(self):
        from helpers import HELPERS
        worker = ('import sys; sys.path.insert(0, %r); import deck_transfer as d\n'
                  'def full(spec, root, control): raise d.DiskFull("The disk ran out of space.")\n'
                  'd.transfer = full; sys.argv = ["deck_transfer.py", "--root", %r]; sys.exit(d.main())') % (str(HELPERS), str(self.root))
        ident = 'a' * 24
        row = {'id': ident, 'repo': 'test/diagnostic', 'revision': 'b' * 40, 'files': [], 'status': 'downloading', 'createdAt': time.time(),
               'generation': 1, 'destinations': ['head'], 'total': 50, 'bytes': 0, 'targets': {}}
        self.deck.db.put('downloads', ident, row)
        with patch.object(self.deck, 'transfer_command', return_value=[sys.executable, '-c', worker]):
            await self.deck.run_download(row)
        row = self.deck.db.get('downloads', ident)
        self.assertEqual((row['status'], row['errorReason']), ('failed', 'disk_full'))
        self.assertRegex(row['error'], r'^The disk on DGX Spark 1 is full: \d+ GiB free, and downloads keep 8 GiB free\. Free up space there, then resume the download\.$')
    async def test_a_rejected_configuration_names_its_file_and_reason_through_a_failed_rollback(self):
        ident = 'deck-0123456789abcdef'; profile = self.deck.config_dir / (ident + '.yaml')
        swap = self.root / 'llama-swap'
        swap.write_text('#!/bin/sh\necho "%s: model %s: unknown macro \\${ctx}" >&2\nexit 1\n' % (profile, ident)); swap.chmod(0o755)
        rejected = f'llama-swap rejected the runtime configuration: {ident}.yaml: model {ident}: unknown macro ${{ctx}}'
        with patch.object(self.deck, 'swap_binary', str(swap)):
            with self.assertRaises(Conflict) as caught: await self.deck.validate_config()
            self.assertEqual(str(caught.exception), rejected)
            row = {'id': ident, 'name': 'Fixture', 'engine': 'llama.cpp', 'machine': 'head', 'profile': {'context': 4096, 'nodes': 1}}
            self.deck.db.put('profiles', ident, row); profile.parent.mkdir(parents=True, exist_ok=True); profile.write_text('{}')
            with patch.object(self.deck, 'reload_config', AsyncMock(side_effect=Conflict('llama-swap did not reload its configuration.'))):
                with self.assertRaises(Conflict) as caught: await self.deck.remove_profile(ident)
        self.assertEqual(str(caught.exception), rejected)  # The rollback's own failure never replaces the reason.
        self.assertEqual((profile.read_text(), self.deck.db.get('profiles', ident)), ('{}', row))
        self.assertEqual([tuple(r.values()) for r in s.DB.query("SELECT action, subject, detail FROM audit WHERE action='deck.rollback-failed'")],
                         [('deck.rollback-failed', ident, 'llama-swap did not reload its configuration.')])
    async def test_partial_deletion_rejects_active_jobs_and_only_uses_managed_ids(self):
        ident='f'*24;row={'id':ident,'status':'downloading','destinations':['head']}
        self.deck.db.put('downloads',ident,row)
        with self.assertRaises(Conflict):await self.deck.start_control('delete-download',{'artifactId':ident})
        row['status']='cancelled';self.deck.db.put('downloads',ident,row)
        with patch.object(self.deck,'command',AsyncMock(return_value='{}')) as command:
            await self.deck.delete_artifact(ident,partial=True)
            self.assertEqual(command.call_args.args[-2:],('--delete',ident))
        self.assertIsNone(self.deck.db.get('downloads',ident))
    async def test_generated_vllm_profile_uses_immutable_image_local_files_and_persistent_caches(self):
        ident='e'*24;folder=self.root/'models'/ident;folder.mkdir(parents=True)
        self.deck.vllm_image='sha256:'+'a'*64
        self.deck.db.put('artifacts',ident,{'id':ident,'repo':'test/model','format':'safetensors','total':1500000000,'files':[],'destinations':['head']})
        row=self.deck.profile_spec({'artifactId':ident,'name':'Diagnostic','engine':'vllm','context':2048,'memoryFraction':.1,'eager':True})
        spec=self.deck.config_entry(row);cmd=spec['models'][row['id']]['cmd']
        self.assertIn('--no-enable-log-requests',cmd);self.assertIn('--enforce-eager',cmd);self.assertIn('model-deck-vllm-cache-',cmd);self.assertIn('model-deck-vllm-cuda-',cmd);self.assertIn(self.deck.vllm_image,cmd);self.assertNotIn('--trust-remote-code',cmd);self.assertTrue(row['profile']['diagnostic']);self.assertEqual(row['profile']['concurrency'],4);self.assertIn('--max-num-seqs 4',cmd)
    async def test_catalog_describes_a_protected_dual_spark_profile(self):
        model = 'deepseek-v4.1-flash-exl3-tp2'
        profile = s.PROFILES[model]
        self.assertEqual(self.deck.engine(model), 'vllm')
        self.assertEqual(profile['nodes'], 2)
        self.assertEqual(profile['context'], 1048576)
        self.assertEqual(profile['concurrency'], 2)
        self.assertEqual(profile['ttl'], 900)
        self.assertTrue(profile['diagnostic'])
        self.assertNotIn('storage', profile)
        self.assertEqual(s.CATALOG[model]['storage'], {'paths': ['models/hf-deepseek-v41-exl3'], 'launcherSha256': 'a' * 64})
        caps = self.deck.capabilities(model)
        self.assertTrue(caps['tools'])
        self.assertTrue(caps['thinking'])
        self.assertFalse(caps['vision'])
        self.assertEqual(caps['thinkingKey'], 'thinking')
        self.assertFalse(caps['contextEditable'])
        self.assertEqual(
            self.deck.reasoning_payload(
                model, {'reasoning_effort': 'max', 'thinking': False}
            ),
            {
                'chat_template_kwargs': {
                    'reasoning_effort': 'max',
                    'thinking': False,
                }
            },
        )

    async def test_repository_urls_cannot_redirect_or_traverse(self):
        self.assertEqual(repository_id('https://huggingface.co/Qwen/Qwen3-0.6B/tree/main'),'Qwen/Qwen3-0.6B')
        for url in ['https://evil.test/a/b','https://huggingface.co.evil.test/a/b','../../etc','https://user@huggingface.co/a/b']:
            with self.subTest(url=url),self.assertRaises(Conflict):repository_id(url)

    async def test_model_defaults_validate_capabilities_and_survive_restart(self):
        model='gpt-oss-120b'
        with patch.object(s,'require_model',AsyncMock(return_value={'id':model})):
            await self.deck.save_model_settings(model,{'reasoning_effort':'high','temperature':.2,'max_tokens':200,'seed':None})
            for invalid in ({'reasoning_effort':'max'},{'thinking':False},{'max_tokens':True},{'top_p':2},{'temperature':float('nan')},{'arbitrary':1}):
                with self.subTest(invalid=invalid),self.assertRaises(Conflict):await self.deck.save_model_settings(model,invalid)
        await self.deck.close();s.RT.deck=None;self.deck=s.deck_runtime()
        self.assertEqual(self.deck.defaults(model)['reasoning_effort'],'high')
        new=self.deck.new_chat(model);self.assertEqual(new['parameters']['reasoning_effort'],'high')
        self.assertNotIn('seed',new['parameters'])

    async def test_model_defaults_fail_during_requests_loads_and_recovery(self):
        for busy in ('request','load'):
            s.RT.requests={'busy':{}} if busy=='request' else {}
            s.RT.load={'model':MODEL} if busy=='load' else None
            with self.subTest(busy=busy),self.assertRaises(Conflict):await self.deck.save_model_settings(MODEL,{'temperature':.4})
        s.RT.requests={};s.RT.load=None
        await s.quarantine('fixture')
        with self.assertRaises(Conflict):await self.deck.save_model_settings(MODEL,{'temperature':.4})
        self.assertIsNone(self.deck.db.get('settings','model:'+MODEL))

    async def test_reasoning_adapters_use_each_models_native_contract(self):
        for model,parameters,expected in [
            ('gpt-oss-120b',{'reasoning_effort':'high'},{'chat_template_kwargs':{'reasoning_effort':'high'}}),
            ('qwen3.8-27b-nvfp4',{'reasoning_effort':'xhigh','thinking':False},{'chat_template_kwargs':{'reasoning_effort':'xhigh','enable_thinking':False}}),
            ('deepseek-v4-flash',{'reasoning_effort':'max','thinking':False},{'reasoning_effort':'max','enable_thinking':False}),
            (MODEL,{'reasoning_effort':'low','thinking':True},{'chat_template_kwargs':{'reasoning_effort':'low','thinking':True}}),
            ('deepseek-v4.1-flash-exl3-tp2',{'reasoning_effort':'max','thinking':False},{'chat_template_kwargs':{'reasoning_effort':'max','thinking':False}}),
            ('glm-5.3-flash-exl3-tp2',{'reasoning_effort':'max','thinking':False},{'chat_template_kwargs':{'reasoning_effort':'max','enable_thinking':False}}),
        ]:
            with self.subTest(model=model):
                clean=self.deck.validate_parameters(model,parameters)
                self.assertEqual(self.deck.reasoning_payload(model,clean),expected)
        for model in ('qwen3-coder-next','qwen3-235b-a22b','minimax-m2.5','minimax-m2.5-dual-q6-196k','tiny-smoke-test'):
            self.assertEqual(self.deck.capabilities(model)['effortLevels'],[]);self.assertFalse(self.deck.capabilities(model)['thinking'])
        with self.assertRaises(Conflict):self.deck.validate_parameters('glm-5.3-flash-exl3-tp2',{'reasoning_effort':'medium'})
        with self.assertRaises(Conflict):self.deck.validate_parameters('qwen3.8-27b-nvfp4',{'reasoning_effort':'high'})

    async def test_explicit_native_kwargs_override_effort_and_saved_defaults(self):
        model='qwen3.8-flash-next-iq4xs'
        self.deck.db.put('settings','model:'+model,{'parameters':{'reasoning_effort':'low','thinking':True,'temperature':.5,'seed':5}})
        source={'model':model,'temperature':0,'reasoning_effort':'medium','chat_template_kwargs':{'reasoning_effort':'xhigh','enable_thinking':False},'tools':[{'type':'function','function':{'name':'read'}}], 'stream':False}
        payload=self.deck.personal_defaults(model,source)
        self.assertNotIn('reasoning_effort',payload);self.assertEqual(payload['chat_template_kwargs'],{'reasoning_effort':'xhigh','enable_thinking':False})
        self.assertEqual(payload['temperature'],0);self.assertEqual(payload['seed'],5);self.assertEqual(payload['tools'],source['tools']);self.assertFalse(payload['stream'])
        self.deck.db.delete('settings','model:'+model)
        payload=self.deck.personal_defaults(model,{'reasoning_effort':'none','chat_template_kwargs':{'enable_thinking':True}})
        self.assertNotIn('reasoning_effort',payload);self.assertTrue(payload['chat_template_kwargs']['enable_thinking'])
        # A level the template refuses becomes the nearest one it takes instead of failing the request.
        payload=self.deck.personal_defaults(model,{'reasoning_effort':'high'})
        self.assertNotIn('reasoning_effort',payload);self.assertEqual(payload['chat_template_kwargs']['reasoning_effort'],'xhigh')
        payload=self.deck.personal_defaults(model,{'reasoning_effort':'max'})
        self.assertEqual(payload['chat_template_kwargs']['reasoning_effort'],'xhigh')
        glm='glm-5.3-flash-exl3-tp2';self.deck.db.put('settings','model:'+glm,{'parameters':{'thinking':True}})
        payload=self.deck.personal_defaults(glm,{'chat_template_kwargs':{'thinking':False}})
        self.assertEqual(payload['chat_template_kwargs'],{'thinking':False})

    async def test_no_thinking_means_the_same_in_every_form(self):
        """oh-my-pi's Off is an effort of none, DeepSeek Harness and pi send an object, Ownlight names the template's own argument."""
        forms=[{'reasoning_effort':'none'},{'thinking':{'type':'disabled'}},{'thinking':False},{'enable_thinking':False},{'chat_template_kwargs':{'enable_thinking':False}}]
        for model in ('glm-5.3-flash-exl3-tp2','deepseek-v4-flash'):  # Its template takes the switch; the runtime does.
            for saved in ({},{'thinking':True}):
                self.deck.db.put('settings','model:'+model,{'parameters':saved})
                for form in forms:
                    with self.subTest(model=model,saved=saved,form=form):
                        payload=self.deck.personal_defaults(model,{'model':model,**form})
                        self.assertNotIn('reasoning_effort',payload)
                        # Every switch in the request, since oMLX refuses one whose two switches differ.
                        switches=[v for fields in (payload,payload.get('chat_template_kwargs',{})) for k,v in fields.items() if k=='enable_thinking']
                        self.assertTrue(switches and all(v is False for v in switches),switches)
                for on in ({'thinking':{'type':'enabled'}},{'thinking':{'type':'adaptive'}}):
                    payload=self.deck.personal_defaults(model,{'model':model,**on})
                    self.assertIs({**payload,**payload.get('chat_template_kwargs',{})}['enable_thinking'],True)

    async def test_lan_request_defaults_are_forwarded_but_explicit_values_win(self):
        await self.deck.save_model_settings(MODEL,{'temperature':.31,'max_tokens':128,'reasoning_effort':'high','thinking':False})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app),base_url='http://fixture:9292') as lan:
            response=await lan.post('/v1/chat/completions',json={'model':MODEL,'messages':[{'role':'user','content':'fixture'}],'temperature':.9,'stream':True})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.payloads[-1]['temperature'],.9);self.assertEqual(self.payloads[-1]['max_tokens'],128)
        self.assertEqual(self.payloads[-1]['chat_template_kwargs'],{'reasoning_effort':'high','thinking':False})
        # Payload validation itself adds no saved settings.
        customer=s.validate_payload({'model':MODEL,'messages':[{'role':'user','content':'fixture'}]})
        self.assertNotIn('chat_template_kwargs',customer);self.assertNotIn('temperature',customer);self.assertEqual(customer['max_tokens'],4096)

    async def test_chat_reasoning_persists_retry_and_default_clears_override(self):
        ident=self.deck.new_chat(MODEL)['id']
        row=await self.finish(ident,{'content':'reasoning diagnostic','max_tokens':100,'reasoning_effort':'max','thinking':False,'seed':None})
        expected=self.payloads[-1]
        self.assertEqual(expected['chat_template_kwargs'],{'reasoning_effort':'max','thinking':False})
        await self.finish(ident,{'content':'ignored','retry':True});self.assertEqual(self.payloads[-1],expected)
        row=await self.finish(ident,{'content':'default','reasoning_effort':None,'thinking':None})
        self.assertNotIn('chat_template_kwargs',self.payloads[-1]);self.assertNotIn('reasoning_effort',row['parameters'])

    def source_fixture(self):
        import yaml
        source='gpt-oss-120b';path=self.root/'base.yaml'
        original={'macros':{'llsrv':self.deck.llama_binary+' --host 127.0.0.1 --jinja -ngl 999'},'models':{source:{'name':'GPT','cmd':'${llsrv} --port ${PORT} -m /fixed/model.gguf -c 131072','ttl':900}}}
        path.write_text(yaml.safe_dump(original));self.deck.swap_config=str(path)
        return source,path

    async def test_context_alias_preserves_original(self):
        source,path=self.source_fixture();original=path.read_bytes()
        row=self.deck.profile_spec({'model':source,'context':8192});spec=self.deck.config_entry(row)
        self.assertNotEqual(row['id'],source);self.assertEqual(row['profile']['memoryGiB'],s.PROFILES[source]['memoryGiB'])
        self.assertEqual(row['profile']['concurrency'],4);self.assertTrue(row['profile']['diagnostic']);self.assertEqual(path.read_bytes(),original)
        cmd=spec['models'][row['id']]['cmd'];self.assertIn('-c 8192',cmd);self.assertIn('--alias '+row['id'],cmd);self.assertIn('-np 4',cmd);self.assertIn('-kvu',cmd);self.assertIn('--metrics',cmd)
        for bad in ({'model':source,'context':131073},{'model':source,'context':True},{'model':source,'context':8192,'cmd':'evil'},{'model':MODEL,'context':8192}):
            with self.subTest(bad=bad),self.assertRaises(Conflict):self.deck.profile_spec(bad)

    async def test_context_updates_keep_id_and_creation_does_not_overwrite_edited_alias(self):
        source,_=self.source_fixture();first=self.deck.profile_spec({'model':source,'context':8192});self.deck.db.put('profiles',first['id'],first)
        changed=self.deck.profile_spec({'model':first['id'],'context':512});self.assertEqual(changed['id'],first['id']);self.deck.db.put('profiles',changed['id'],changed)
        self.deck.db.put('settings','model:'+changed['id'],{'parameters':{'max_tokens':4096}})
        self.assertEqual(self.deck.defaults(changed['id'])['max_tokens'],511)
        self.assertEqual(self.deck.personal_defaults(changed['id'],{})['max_tokens'],511)
        self.assertNotIn('max_tokens',self.deck.personal_defaults(changed['id'],{'max_completion_tokens':100}))
        again=self.deck.profile_spec({'model':source,'context':8192});self.assertNotEqual(again['id'],first['id'])

    async def test_failed_context_update_restores_profile_file_and_row(self):
        source,_=self.source_fixture();row=self.deck.profile_spec({'model':source,'context':8192});self.deck.db.put('profiles',row['id'],row)
        self.deck.config_dir.mkdir();path=self.deck.config_dir/(row['id']+'.yaml');original=json.dumps(self.deck.config_entry(row));path.write_text(original)
        with patch.object(self.deck,'validate_config',AsyncMock(side_effect=Conflict('invalid fixture'))),patch.object(self.deck,'reload_config',AsyncMock()):
            with self.assertRaises(Conflict):await self.deck.install_profile({'model':row['id'],'context':4096})
        self.assertEqual(path.read_text(),original);self.assertEqual(self.deck.db.get('profiles',row['id']),row)

    async def test_managed_metadata_is_bounded_and_unknown_models_gain_no_effort(self):
        import struct
        from model_deck_server.capabilities import artifact_capabilities, gguf_metadata
        ident='e'*24;folder=self.root/'models'/ident;folder.mkdir(parents=True)
        artifact={'id':ident,'format':'safetensors','files':[]}
        (folder/'config.json').write_text(json.dumps({'model_type':'qwen3','max_position_embeddings':32768}))
        (folder/'tokenizer_config.json').write_text(json.dumps({'chat_template':'{% if enable_thinking is defined %}...{% endif %}'}))
        caps=artifact_capabilities(self.deck.root,artifact);self.assertTrue(caps['thinking']);self.assertEqual(caps['contextMax'],32768);self.assertEqual(caps['effortLevels'],[])
        (folder/'config.json').write_text('{"text_config":[1]}');self.assertFalse(artifact_capabilities(self.deck.root,artifact)['thinking'])
        def string(v):
            b=v.encode();return struct.pack('<Q',len(b))+b
        raw=b'GGUF'+struct.pack('<IQQ',3,0,3)
        for key,value in [('general.architecture','gpt-oss'),('tokenizer.chat_template',"{% if reasoning_effort is not defined %}{% set reasoning_effort = 'medium' %}{% endif %}"),('gpt-oss.context_length',131072)]:
            raw+=string(key)+struct.pack('<I',8 if isinstance(value,str) else 4)+(string(value) if isinstance(value,str) else struct.pack('<I',value))
        (folder/'model.gguf').write_bytes(raw);artifact.update(format='gguf',files=[{'name':'model.gguf'}])
        self.assertEqual(artifact_capabilities(self.deck.root,artifact)['effortLevels'],['low','medium','high'])
        (folder/'model.gguf').write_bytes(b'GGUF'+struct.pack('<IQQ',3,0,1)+string('array')+struct.pack('<IIQ',9,8,2**63))
        with self.assertRaises(ValueError):gguf_metadata(folder/'model.gguf')
        self.assertEqual(artifact_capabilities(self.deck.root,artifact)['effortLevels'],[])
        (folder/'model.gguf').unlink();(folder/'model.gguf').symlink_to('/etc/passwd')
        self.assertEqual(artifact_capabilities(self.deck.root,artifact)['effortLevels'],[])

    async def test_context_update_waits_for_catalog_context_marker(self):
        source,_=self.source_fixture();row=self.deck.profile_spec({'model':source,'context':8192});self.deck.db.put('profiles',row['id'],row)
        self.deck.config_dir.mkdir();path=self.deck.config_dir/(row['id']+'.yaml');path.write_text(json.dumps(self.deck.config_entry(row)))
        oldname=self.deck.config_entry(row)['models'][row['id']]['name']
        updated=self.deck.profile_spec({'model':row['id'],'context':4096});newname=self.deck.config_entry(updated)['models'][row['id']]['name']
        calls=[]
        async def catalog():
            calls.append(1)
            return [{'id':row['id'],'name':oldname if len(calls)<3 else newname}]
        with patch.object(self.deck,'validate_config',AsyncMock()),patch.object(self.deck,'reload_config',AsyncMock()),patch.object(s,'catalog',side_effect=catalog):
            await self.deck.install_profile({'model':row['id'],'context':4096})
        self.assertEqual(len(calls),3);self.assertEqual(self.deck.profiles()[row['id']]['context'],4096)

    async def test_chat_switch_rebases_defaults_and_preserves_history_and_system(self):
        ident=self.deck.new_chat(MODEL)['id'];await self.finish(ident,{'content':'Earlier','system':'Keep these instructions','reasoning_effort':'max','thinking':False})
        with patch.object(s,'require_model',AsyncMock(return_value={'id':'qwen3-coder-next'})):
            row=await self.finish(ident,{'model':'qwen3-coder-next','content':'Continue'})
        self.assertNotIn('chat_template_kwargs',self.payloads[-1]);self.assertEqual(self.payloads[-1]['messages'][0]['content'],'Keep these instructions');self.assertEqual(len(row['messages']),4)

    async def test_deep_metadata_and_comment_only_template_are_not_capabilities(self):
        from model_deck_server.capabilities import artifact_capabilities
        ident='e'*24;folder=self.root/'models'/ident;folder.mkdir(parents=True)
        artifact={'id':ident,'format':'safetensors','files':[]}
        (folder/'config.json').write_text('{"text_config":'+('['*12000)+'1'+(']'*12000)+'}')
        self.assertFalse(artifact_capabilities(self.deck.root,artifact)['thinking'])
        (folder/'config.json').write_text('{"model_type":"qwen3"}')
        (folder/'tokenizer_config.json').write_text(json.dumps({'chat_template':'{# enable_thinking #} static prompt'}))
        self.assertFalse(artifact_capabilities(self.deck.root,artifact)['thinking'])


class QualifiedLauncherTests(unittest.IsolatedAsyncioTestCase):
    """A qualified model starts the program its llama-swap command names; when that program is missing on the head, the
    model and its engine are not available."""
    DS4 = 'deepseek-v4-flash'

    async def asyncSetUp(self):
        import sys, yaml
        self.tmp = tempfile.TemporaryDirectory(); root = Path(self.tmp.name).resolve()
        (root / 'swap.yaml').write_text(yaml.safe_dump({'macros': {'ds4': str(root / 'ds4' / 'ds4-server')}, 'models': {
            self.DS4: {'cmd': '${ds4} --port ${PORT}'},
            support.SINGLE: {'cmd': sys.executable + ' -m http.server ${PORT}'},
            'qwen3-coder-next': {'cmd': 'llama-server --port ${PORT}'}}}))
        support.configure(root, head={'llamaSwap': {'profilesDir': str(root / 'profiles'), 'config': str(root / 'swap.yaml')}})
        self.patches = [patch.object(s, 'RT', s.Runtime())]
        for p in self.patches: p.start()
        self.listed = [self.DS4, support.SINGLE, 'qwen3-coder-next', 'qwen3.8-27b-nvfp4']
        def upstream(req):
            if req.url.path == '/v1/models': return httpx.Response(200, json={'data': [{'id': m} for m in self.listed]})
            if req.url.path == '/running': return httpx.Response(200, json={'running': []})
            raise AssertionError((req.method, req.url.path))
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream)); self.deck = s.deck_runtime()

    async def asyncTearDown(self):
        await self.deck.close(); await s.RT.http.aclose()
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    async def test_a_model_whose_launcher_is_missing_is_unavailable_and_never_starts(self):
        refusal = "DS4 is not installed on DGX Spark 1, so this model can't start there. Install it, or choose another model."
        catalog = {m['id']: m for m in await s.catalog()}
        self.assertEqual((catalog[self.DS4]['available'], catalog[self.DS4]['unavailableReason']), (False, refusal))
        # Found on llama-swap's own PATH, or a launcher Model Deck cannot see: never judged.
        self.assertEqual([catalog[m]['available'] for m in (support.SINGLE, 'qwen3-coder-next', 'qwen3.8-27b-nvfp4')], [True, True, True])
        self.assertNotIn('unavailableReason', catalog[support.SINGLE])
        with patch.object(self.deck, 'disk_state', AsyncMock(return_value=[])), patch.object(s, 'read_machine', AsyncMock(return_value={'online': True})):
            state = await self.deck.state()
        engines = {e['id']: e['available'] for e in state['engines']}
        self.assertEqual({k: engines[k] for k in ('sglang', 'sglang-omni', 'ds4', 'tensorfold')},
                         {'sglang': True, 'sglang-omni': False, 'ds4': False, 'tensorfold': False})
        self.assertEqual(set(engines), {'llama.cpp', 'ninfer', 'vllm', 'mlx', 'sglang', 'sglang-omni', 'ds4', 'tensorfold'})
        self.assertNotIn('ds4', {m['id']: m for m in state['machines']}['head']['engines'])
        with self.assertRaisesRegex(Conflict, '^DS4 is not installed on DGX Spark 1'):
            await self.deck.start_control('load', {'model': self.DS4})
        with self.assertRaisesRegex(Conflict, '^DS4 is not installed on DGX Spark 1'):
            await s.enter_request(self.DS4, wait=False)
        self.assertFalse(s.RT.requests)

    async def test_a_model_whose_files_are_gone_is_unavailable_and_never_starts(self):
        model, refusal = 'deepseek-v4.1-flash-exl3-tp2', ("This model's files are no longer on DGX Spark 1, so it can't start there. "
                                                          'Copy them back, or choose another model.')
        self.listed.append(model)
        row = {m['id']: m for m in await s.catalog()}[model]
        self.assertEqual((row['available'], row['unavailableReason']), (False, refusal))
        with self.assertRaisesRegex(Conflict, "^This model's files are no longer on DGX Spark 1"):
            await self.deck.start_control('load', {'model': model})
        with self.assertRaisesRegex(Conflict, "^This model's files are no longer on DGX Spark 1"):
            await s.enter_request(model, wait=False)
        self.assertFalse(s.RT.requests)
        # A personal copy of the profile starts from the same files.
        self.deck.db.put('profiles', 'deck-copy', {'id': 'deck-copy', 'sourceModel': model})
        self.assertEqual(s.missing_weights('deck-copy'), refusal)
        (Path(s.FLEET.head['storageHome']) / 'models/hf-deepseek-v41-exl3').mkdir(parents=True); s.RT.catalog_at = 0
        row = {m['id']: m for m in await s.catalog()}[model]
        self.assertTrue(row['available']); self.assertNotIn('unavailableReason', row)

    async def test_the_runtime_configuration_is_parsed_once_however_often_admission_looks(self):
        import yaml
        with patch.object(yaml, 'safe_load', wraps=yaml.safe_load) as parse:
            # One request waiting behind a model operation looks again each time the lane changes.
            s.RT.requests['held'] = {'model': self.DS4, 'machine': 'head', 'task': None, 'deadline': s.now() + 100, 'cold': False, 'deckControl': True}
            passes = []
            listing = s.running
            async def counted(**kwargs):
                passes.append(1)
                return await listing(**kwargs)
            with patch.object(s, 'running', counted), patch.object(s, 'clear_other_domain', AsyncMock()):
                waiting = asyncio.create_task(s.enter_request(support.SINGLE))
                for _ in range(3):
                    await asyncio.sleep(.05)
                    async with s.RT.slots: s.RT.slots.notify_all()
                await asyncio.sleep(.05)
                del s.RT.requests['held']
                async with s.RT.slots: s.RT.slots.notify_all()
                ident, _ = await asyncio.wait_for(waiting, 3)
            await s.finish_request(ident)
            self.assertGreaterEqual(len(passes), 4)
            self.assertEqual(list(s.missing_launchers()), [self.DS4])
            self.assertEqual(parse.call_count, 1)
            # A changed file is read again.
            Path(s.FLEET.head['llamaSwap']['config']).write_text(yaml.safe_dump({'models': {self.DS4: {'cmd': sys.executable + ' -m http.server'}}}))
            self.assertEqual(s.missing_launchers(), {})
            self.assertEqual(parse.call_count, 2)

    async def test_a_runtime_configuration_it_cannot_parse_judges_no_launcher(self):
        config = Path(s.FLEET.head['llamaSwap']['config'])
        for case, text in {
            'a comment with an apostrophe in a multi-line command': f"models:\n  {self.DS4}:\n    cmd: |\n      # don't offload the projector\n      /missing/ds4-server --port ${{PORT}}\n",
            'a model with an empty body': f"models:\n  {support.SINGLE}:\n  {self.DS4}:\n    cmd: llama-server --port ${{PORT}}\n",
            'a half-saved file': f"models:\n  {self.DS4}:\n    cmd: \"/missing/ds4-server --port\n",
            'a list at the top': "- a\n- b\n",
            'a file that is not UTF-8': b"models:\n  m1:\n    cmd: /missing/\xff\xfe-server\n",
        }.items():
            with self.subTest(case):
                config.write_bytes(text) if isinstance(text, bytes) else config.write_text(text); s.RT.catalog_at = 0
                catalog = await s.catalog()
                self.assertEqual({m['id']: m['available'] for m in catalog},
                                 dict.fromkeys((self.DS4, support.SINGLE, 'qwen3-coder-next', 'qwen3.8-27b-nvfp4'), True))


class ControlOutcomeTests(unittest.IsolatedAsyncioTestCase):
    """What became of a model after a load or a reboot reaches the owner and survives a restart of the server."""

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(); support.configure(Path(self.tmp.name).resolve())
        self.patches = [patch.object(s, 'RT', s.Runtime()), patch.object(s, 'unload', AsyncMock(return_value=True)),
                        patch.object(s, 'wait_for_memory', AsyncMock(return_value=True)), patch.object(s, 'clear_other_domain', AsyncMock())]
        for p in self.patches: p.start()
        def upstream(req):
            if req.url.path == '/v1/models': return httpx.Response(200, json={'data': [{'id': support.SINGLE, 'status': {'value': 'unloaded'}}]})
            if req.url.path == '/running': return httpx.Response(200, json={'running': []})
            if req.url.path.startswith('/upstream/'): return httpx.Response(502)
            raise AssertionError((req.method, req.url.path))
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))

    async def asyncTearDown(self):
        await s.RT.deck.close(); await s.RT.http.aclose()
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    async def launch_row(self):
        s.RT.catalog_at = 0
        return next(m for m in await s.launch_models() if m['id'] == support.SINGLE)

    async def test_a_failed_load_still_reads_failed_after_a_restart(self):
        operation = await s.deck_runtime().start_control('load', {'model': support.SINGLE})
        for _ in range(200):
            if operation['status'] != 'running': break
            await asyncio.sleep(.02)
        failure = (operation['status'], operation['error'])
        self.assertEqual(failure, ('failed', 'This profile could not start. Check the selected model and context.'))
        self.assertEqual(((row := await self.launch_row())['status'], row['error']), failure)
        await s.RT.deck.close(); s.RT.deck = None  # The server restarts on the same state.
        restarted = s.deck_runtime()
        self.assertEqual(((row := await self.launch_row())['status'], row['error']), failure)
        with patch.object(s, 'read_machine', AsyncMock(return_value={'online': True})), patch.object(restarted, 'disk_state', AsyncMock(return_value=[])):
            state = await restarted.state()
        self.assertEqual([(o['kind'], o['model'], o['status']) for o in state['operations']], [('load', support.SINGLE, 'failed')])

    async def test_a_failed_load_is_over_once_a_request_loaded_the_model(self):
        operation = await s.deck_runtime().start_control('load', {'model': support.SINGLE})
        for _ in range(200):
            if operation['status'] != 'running': break
            await asyncio.sleep(.02)
        s.DB.record_load(support.SINGLE, 30, now=operation['startedAt'] - 60)
        self.assertEqual((await self.launch_row())['status'], 'failed')
        s.DB.record_load(support.SINGLE, 30, now=operation['startedAt'] + 60); s.DB._history = None
        row = await self.launch_row()
        self.assertEqual((row['status'], row.get('error')), ('unloaded', None))

    async def test_what_recovery_decided_is_in_the_state_and_alerted_once(self):
        report = {'bootAt': 1796600000.0, 'updatedAt': 1796600060.0, 'queued': {'dual-5090': ['pc-qwen']}, 'restored': {'head': [MODEL]},
                  'skipped': [{'lane': 'head', 'model': 'glm', 'reason': 'glm is no longer offered on head'}], 'gaveUp': [], 'gaveUpAt': None}
        s.DB.set_setting('deck.recovery', json.dumps(report))
        deck = s.deck_runtime()
        with patch.object(s, 'read_machine', AsyncMock(return_value={'online': True})), patch.object(deck, 'disk_state', AsyncMock(return_value=[])):
            self.assertEqual((await deck.state())['recovery'], report)
        with patch.object(s, 'alert', return_value=True) as alert:
            deck.alert_recovery(); deck.alert_recovery()
            report.update(gaveUp=['dual-5090'], gaveUpAt=1796621600.0, queued={})
            s.DB.set_setting('deck.recovery', json.dumps(report))
            deck.alert_recovery()
            await deck.close(); s.RT.deck = None  # A restart alerts nothing already sent.
            s.deck_runtime().alert_recovery()
        self.assertEqual(alert.call_args_list, [
            call('recovery', 'After the reboot, recovery did not bring back every model: glm is no longer offered on head.'),
            call('recovery', 'After the reboot, recovery did not bring back every model: it stopped six hours after the boot with dual-5090 still waiting.')])

    async def test_a_profile_that_fails_after_it_started_names_its_download_and_why(self):
        deck = s.deck_runtime(); artifact = 'c' * 24
        rolled_back = 'The runtime did not discover the new profile. The change was rolled back.'
        with patch.object(deck, 'prepare_metadata', AsyncMock()), patch.object(deck, 'profile_spec', return_value={'id': 'deck-' + '1' * 16, 'machine': 'head'}), \
             patch.object(deck, 'config_entry', return_value={}), \
             patch.object(deck, 'install_profile', AsyncMock(side_effect=Conflict(rolled_back))):
            operation = await deck.start_control('configure', {'artifactId': artifact, 'engine': 'llama.cpp', 'context': 8192})
            for _ in range(200):
                if operation['status'] != 'running': break
                await asyncio.sleep(.02)
        self.assertEqual((operation['kind'], operation['model'], operation['artifactId'], operation['status'], operation['error']),
                         ('configure', '', artifact, 'failed', rolled_back))
