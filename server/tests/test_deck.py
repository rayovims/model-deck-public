import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
import httpx
import support
from support import s, MODEL, Chunks, sse, Conflict, API_KEY
from ownlight_server.deck import repository_id
from ownlight_server.tasks import OwnedTask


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
        self.assertEqual(reply['content'],'partial ☃');self.assertEqual(reply['status'],'failed');self.assertIn('interrupted',reply['error']);self.assertIsNone(row['activeRequest']);self.assertFalse(s.RT.requests);self.assertEqual(self.deck.db.get('requests',reply['id'])['status'],'failed')
    async def test_settings_and_token_survive_restart_encrypted(self):
        ident=self.deck.new_chat(MODEL)['id'];options={'system':'SETTINGS_SECRET_CANARY','temperature':.31,'top_p':.87,'max_tokens':73,'seed':17}
        response=await self.client.put(f'/bridge/ownlight/chats/{ident}/settings',json=options);self.assertEqual(response.status_code,200,response.text);self.assertEqual(response.json()['parameters'],options)
        token='hf_'+'T'*32;response=await self.client.put('/bridge/ownlight/settings/huggingface',json={'token':token});self.assertEqual(response.json(),{'hasHubToken':True})
        self.assertNotIn(options['system'],json.dumps(self.deck.db.get('chats',ident)));self.assertNotIn(token,json.dumps(self.deck.db.get('settings','huggingface')))
        await self.deck.close();s.RT.deck=None;self.deck=s.deck_runtime();self.assertEqual(self.deck.token(),token)
        await self.finish(ident,{'content':'Use saved settings'});self.assertEqual(self.payloads[-1]['messages'][0],{'role':'system','content':options['system']})
        for key in ('temperature','max_tokens','top_p','seed'):self.assertEqual(self.payloads[-1][key],options[key])
    async def test_one_key_and_listeners_are_isolated(self):
        path='/bridge/ownlight/requests'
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
        self.assertIn('--no-enable-log-requests',cmd);self.assertIn('--enforce-eager',cmd);self.assertIn('ownlight-vllm-cache-',cmd);self.assertIn('ownlight-vllm-cuda-',cmd);self.assertIn(self.deck.vllm_image,cmd);self.assertNotIn('--trust-remote-code',cmd);self.assertTrue(row['profile']['diagnostic']);self.assertEqual(row['profile']['concurrency'],4);self.assertIn('--max-num-seqs 4',cmd)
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
        glm='glm-5.3-flash-exl3-tp2';self.deck.db.put('settings','model:'+glm,{'parameters':{'thinking':True}})
        payload=self.deck.personal_defaults(glm,{'chat_template_kwargs':{'thinking':False}})
        self.assertEqual(payload['chat_template_kwargs'],{'thinking':False})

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
        from ownlight_server.capabilities import artifact_capabilities, gguf_metadata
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
        from ownlight_server.capabilities import artifact_capabilities
        ident='e'*24;folder=self.root/'models'/ident;folder.mkdir(parents=True)
        artifact={'id':ident,'format':'safetensors','files':[]}
        (folder/'config.json').write_text('{"text_config":'+('['*12000)+'1'+(']'*12000)+'}')
        self.assertFalse(artifact_capabilities(self.deck.root,artifact)['thinking'])
        (folder/'config.json').write_text('{"model_type":"qwen3"}')
        (folder/'tokenizer_config.json').write_text(json.dumps({'chat_template':'{# enable_thinking #} static prompt'}))
        self.assertFalse(artifact_capabilities(self.deck.root,artifact)['thinking'])
