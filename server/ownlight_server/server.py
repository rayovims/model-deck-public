"""Ownlight's server: the owner API under /bridge/ownlight/ and the LAN gateway in front of each machine's llama-swap.

The API listener takes one bearer key. The gateway listeners take none and serve
the local network. Every inference request, from a LAN client or from Model
Deck's own chat, passes the same admission lanes, so a load or a control
operation always has its machine to itself.
"""
import asyncio
import contextlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import signal
import subprocess
import shlex
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from cryptography.fernet import Fernet
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from . import ninfer, recipes
from .fleet import helper
from .images import validate_images
from .residency import MemoryChoice
from .store import Store, Conflict

MAX_BODY = 8 * 1024 * 1024
MAX_OUTPUT = 32768
ALERT_DEBOUNCE = 300
DEFAULT_LOAD_SECONDS = 300
WAKE_LIMIT, SLEEP_LIMIT = 120, 90  # Seconds a wake or a sleep may take before the state says it did not happen.
BACKEND_NAMES = {'llama-server', 'ds4-server'}
log = logging.getLogger('ownlight')  # Tracebacks and operations only; never prompts, payloads, or headers.

# Set by configure() from the configuration file and the environment.
SETTINGS = FLEET = DB = STUDIO = None
PROFILES, CATALOG = {}, {}
LLAMA = OLLAMA = ''
API_KEY = DATA_KEY = ALERT_TOKEN = ''
LOAD_TIMEOUT = REQUEST_SECONDS = MEMORY_SETTLE_SECONDS = BOOT_UNLOAD_ATTEMPTS = 0
BOOT_UNLOAD_DELAY = IDLE_MIN_AVAILABLE_GIB = 0.0


def configure(loaded, environ):
    """Point the server at one loaded configuration and the secrets in environ."""
    global SETTINGS, FLEET, DB, STUDIO, PROFILES, CATALOG, LLAMA, OLLAMA, API_KEY, DATA_KEY, ALERT_TOKEN
    global LOAD_TIMEOUT, REQUEST_SECONDS, MEMORY_SETTLE_SECONDS, BOOT_UNLOAD_ATTEMPTS, BOOT_UNLOAD_DELAY, IDLE_MIN_AVAILABLE_GIB
    SETTINGS, FLEET, PROFILES, CATALOG = loaded.settings, loaded.fleet, loaded.profiles, loaded.catalog
    STUDIO = loaded.studio
    SETTINGS["comfy"] = loaded.comfy or []
    recipes.RECIPES, ninfer.ARTIFACTS = loaded.recipes, loaded.ninfer
    DB = Store(Path(SETTINGS['stateDir']) / 'guard.sqlite')
    LLAMA, OLLAMA = FLEET.head['swapUrl'], FLEET.head['ollamaUrl'] or ''
    API_KEY = environ.get('OWNLIGHT_API_KEY', environ.get('MODEL_DECK_API_KEY', ''))
    DATA_KEY = environ.get('OWNLIGHT_DATA_KEY', environ.get('MODEL_DECK_DATA_KEY', ''))
    ALERT_TOKEN = environ.get('OWNLIGHT_ALERT_TOKEN', environ.get('MODEL_DECK_ALERT_TOKEN', ''))
    limits = SETTINGS['limits']
    LOAD_TIMEOUT, REQUEST_SECONDS = limits['loadTimeoutSeconds'], limits['requestSeconds']
    MEMORY_SETTLE_SECONDS = limits['memorySettleSeconds']
    BOOT_UNLOAD_ATTEMPTS, BOOT_UNLOAD_DELAY = limits['bootUnloadAttempts'], limits['bootUnloadDelaySeconds']
    IDLE_MIN_AVAILABLE_GIB = FLEET.head['memory']['idleMinAvailableGiB']


def now(): return int(time.time())
def cipher():
    if not DATA_KEY: raise RuntimeError('OWNLIGHT_DATA_KEY must be configured.')
    return Fernet(DATA_KEY.encode())
def seal(value): return cipher().encrypt(json.dumps(value).encode()).decode()
def unseal(value): return json.loads(cipher().decrypt(value.encode()))
def error(message,status=409,code='resource_locked'):
    return JSONResponse({'error':{'message':message,'type':code,'code':code}},status_code=status)

class Runtime:
    def __init__(self):
        self.lock=asyncio.Lock()
        self.slots=asyncio.Condition(self.lock) # Admission waits here; finished requests notify it.
        self.requests={}
        self.detached=set()   # Cleanups that must run to the end after their request's task was cancelled.
        self.catalog=[]
        self.catalog_at=0
        self.machines=[]
        self.machines_at=0
        self.standalone={}    # Standalone machine readings by registry id: reading, at, due and the refresh task.
        self.power={}         # Power state by registry id for the machines with Wake-on-LAN and sleep control.
        self.http=None
        self.load=None        # The model load in flight, if any (progress and duration tracking).
        self.events_task=None # llama-swap log follower for the load in flight.
        self.alerted={}       # kind -> monotonic time of the last alert sent.
        self.deck=None

RT=Runtime()

def deck_runtime():
    """Ownlight's services for the current state database, built on first use."""
    if RT.deck is None or RT.deck.db_path!=Path(DB.path):
        from . import server
        from .deck import Ownlight
        RT.deck=Ownlight(server)
    return RT.deck

def deck_observe(ident,chunk=None,event=None,phase=None,request_info=None,http_status=None):
    # Telemetry is observational and may never replace an inference result.
    with contextlib.suppress(Exception):
        deck=deck_runtime()
        trace=deck.traces.get(ident)
        if trace:
            if request_info is not None:
                path,payload,domain=request_info
                trace.begin(path,payload,'ollama' if domain==OLLAMA else deck.engine(trace.data['model']))
            if http_status is not None: trace.headers(http_status)
            if chunk is not None: trace.feed(chunk)
            if event is not None: trace.event(event)
            if phase is not None:
                trace.phase(phase)
                # vLLM sends no progress events; the server measures this phase itself.
                if phase=='processing': deck.watch_prefill(ident)

def alert(kind,message,priority=None):
    """Owner notification through ntfy: fire-and-forget, debounced per kind, never raises.
    Messages carry operational facts only (never prompts, payloads, or keys)."""
    if not SETTINGS['alertUrl'] or RT.http is None: return None
    t=time.monotonic()
    if t-RT.alerted.get(kind,-ALERT_DEBOUNCE)<ALERT_DEBOUNCE: return None
    RT.alerted[kind]=t
    headers={'Title':'Ownlight','Tags':kind}
    if priority: headers['Priority']=priority
    if ALERT_TOKEN: headers['Authorization']='Bearer '+ALERT_TOKEN
    async def post():
        try:
            r=await RT.http.post(SETTINGS['alertUrl'],content=f'{kind}: {message}'[:1000].encode(),headers=headers,timeout=5)
            if r.status_code>=400: log.warning('Alert %s was rejected with HTTP %s',kind,r.status_code)
        except Exception as exc:
            log.warning('Alert %s could not be delivered: %s',kind,type(exc).__name__)
    try: return asyncio.get_running_loop().create_task(post())
    except RuntimeError: return None

async def fetch_json(base,path):
    r=await RT.http.get(base+path,timeout=8)
    r.raise_for_status()
    return r.json()

def helper_argv(machine,*args):
    """One helper command on a standalone machine, over SSH."""
    record=FLEET.by_id[machine]
    extra=['--models',record['models']] if record['kind']=='windows-pc' else []
    return ['ssh','-T','-oBatchMode=yes','-oConnectTimeout=8',record['ssh'],record['python'],helper(record),*extra,*args]

def machine_of(model):
    """The machine a catalog model runs on. Deck profiles record it; qualified profiles run on the head."""
    row=deck_runtime().db.get('profiles',model)
    return row.get('machine','head') if row else 'head'

def swap_base(model):
    machine=machine_of(model)
    if machine=='head': return LLAMA
    if 'swapUrl' not in FLEET.by_id.get(machine,{}):
        raise Conflict(f'This model runs on {machine}, which has no model runtime in the machine registry.')
    return FLEET.by_id[machine]['swapUrl']

def machine_name(machine):
    """How admission messages name a lane: the Spark pair shares one, each standalone machine has its own."""
    record=FLEET.by_id.get(machine)
    if record and record['role']=='standalone': return record['name']
    return 'the '+FLEET.pair['name'] if FLEET.pair else FLEET.head['name']

def lane_entries(machine,exclude=None):
    """Admission entries holding or waiting for this machine. A fleet-wide entry (machine '') counts on every lane,
    an entry without a machine (a files-only operation) on none, and asking for '' returns them all."""
    if machine is None: return {}
    return {k:v for k,v in RT.requests.items() if k!=exclude and (machine=='' or v.get('machine','head') in ('',machine))}

def lane_state():
    """What each machine lane serves, waits on and holds right now."""
    deck=deck_runtime()
    lanes=[{'id':'head','machines':['head',*([FLEET.partner['id']] if FLEET.partner else [])]}]
    lanes+=[{'id':m['id'],'machines':[m['id']]} for m in FLEET.standalone]
    for lane in lanes:
        entries=lane_entries(lane['id'])
        active={k:v for k,v in entries.items() if not v.get('queued')}
        control=next((k for k,v in active.items() if v.get('deckControl')),None)
        loading=next((v for v in active.values() if v.get('cold')),None)
        operation=deck.operations.get(control) if control else None
        lane['activeRequests']=sum(1 for v in active.values() if not v.get('deckControl'))
        lane['queuedRequests']=len(entries)-len(active)
        lane['held']=bool(control or loading)
        lane['operation']=operation['kind'] if operation else 'load' if loading else None
        lane['model']=(operation or loading or {}).get('model') or None
    if deck.studio: deck.studio.hold(lanes)
    deck.comfy.hold(lanes)
    return lanes

async def swap_entries(base):
    return list((await fetch_json(base,'/running')).get('running',[]))

async def mac_json(base,path,default):
    """A read from a standalone machine's llama-swap. Unreachable means nothing runs there, not a fleet failure."""
    try: return await fetch_json(base,path)
    except (httpx.HTTPError,ValueError):
        log.debug('A standalone runtime did not answer %s; treating it as idle.',path)
        return default

def reachable(machine):
    """Whether a standalone machine answered its last helper probe. A machine never probed is tried."""
    entry=RT.standalone.get(machine)
    return entry is None or entry['at']==0 or bool(entry['reading'].get('online'))

def probe_soon(machine):
    """The next state poll probes this machine at once, after a wake or sleep was asked for."""
    if machine in RT.standalone: RT.standalone[machine]['due']=0

async def standalone_json(path,key):
    """One list read from every reachable standalone machine's llama-swap side by side. A machine that is asleep or
    unreachable lists nothing and is not asked, so its dead connection never delays the fleet."""
    machines=[m for m in FLEET.standalone if reachable(m['id'])]
    replies=await asyncio.gather(*(mac_json(m['swapUrl'],path,{}) for m in machines))
    return [row for reply in replies for row in reply.get(key,[])]

async def running_entries():
    """llama-swap's /running rows across the head and every connected standalone machine."""
    return await swap_entries(LLAMA)+await standalone_json('/running','running')

async def catalog():
    if time.time()-RT.catalog_at<5: return RT.catalog
    data=await fetch_json(LLAMA,'/v1/models')
    rows=list(data.get('data',[]))
    rows+=await standalone_json('/v1/models','data')
    profiles={**PROFILES,**deck_runtime().profiles()}
    result=[]
    for m in rows:
        profile=profiles.get(m['id'])
        if not profile: continue # A model llama-swap lists without a catalog or Deck profile is not offered.
        result.append({'id':m['id'],'name':m.get('name',m['id']),'machine':'head',**profile,'typicalLoadSeconds':typical_load_seconds(m['id']),
                       'available':True,'status':m.get('status',{}).get('value','unloaded')})
    RT.catalog=result
    RT.catalog_at=time.time()
    return result

async def require_model(model):
    match=next((m for m in await catalog() if m['id']==model),None)
    if not match: raise Conflict('This model is not in the qualified live catalog.')
    return match

async def running(ready=False):
    """Loaded model names. ready=True keeps only backends answering now; a starting or stopping model is left out."""
    names=[]
    for r in await running_entries():
        if not isinstance(r,dict): names.append(str(r)); continue
        if ready and r.get('state')!='ready': continue
        names.append(r.get('model',r.get('id',r.get('model_id','unknown'))))
    return names

async def clear_other_domain(domain):
    """The head's llama-swap and Ollama share its memory: a llama-swap load first unloads Ollama's models, and an
    Ollama request first unloads llama-swap's."""
    if domain=='llama':
        if not OLLAMA: return
        data=await fetch_json(OLLAMA,'/api/ps')
        for m in data.get('models',[]):
            r=await RT.http.post(OLLAMA+'/api/generate',json={'model':m['name'],'keep_alive':0},timeout=90)
            r.raise_for_status()
    else:
        r=await RT.http.post(LLAMA+'/api/models/unload',timeout=120)
        r.raise_for_status()

def available_gib():
    """Host MemAvailable in GiB; unified memory means this also bounds what a backend can take. Infinite where /proc is absent."""
    try:
        for line in open('/proc/meminfo'):
            if line.startswith('MemAvailable:'): return int(line.split()[1])/1048576
    except OSError: pass
    return float('inf')

def memory_need(model):
    """GiB that must be available before this model is started: the profile's memoryGiB, else the head's default."""
    profile=PROFILES.get(model) or deck_runtime().profiles().get(model,{})
    head=FLEET.head['memory']
    return float(profile.get('memoryGiB',head['weightsMaxGiB'] if profile.get('nodes')==2 else head['defaultModelGiB']))

def orphaned_backends():
    """Backend processes llama-swap gave up on: known server binaries re-parented to init or the user's systemd."""
    try:
        rows=subprocess.run(['ps','-eo','pid,ppid,comm'],capture_output=True,text=True,timeout=5).stdout.splitlines()[1:]
        table={}
        for r in rows:
            parts=r.split(None,2)
            if len(parts)==3 and parts[0].isdigit() and parts[1].isdigit(): table[int(parts[0])]=(int(parts[1]),parts[2].strip())
        return [pid for pid,(ppid,comm) in table.items() if comm in BACKEND_NAMES and (ppid==1 or table.get(ppid,(0,''))[1]=='systemd')]
    except Exception: return []

def kill_orphaned_backends():
    """A backend that llama-swap already reports as stopped but that still holds unified memory blocks every later load."""
    victims=orphaned_backends()
    for pid in victims:
        with contextlib.suppress(ProcessLookupError,PermissionError): os.kill(pid,signal.SIGKILL)
    if victims:
        DB.audit('cleanup.orphan-killed','',f'killed orphaned backend pids {victims}')
        alert('cleanup.orphan-killed',f'Killed orphaned backend pids {victims} that still held unified memory after an unload.')
    return victims

def largest_process():
    try:
        out=subprocess.run(['ps','-eo','pid,rss,comm','--sort=-rss'],capture_output=True,text=True,timeout=5).stdout.splitlines()
        return out[1].strip() if len(out)>1 else ''
    except Exception: return ''

async def settle_memory(min_available=None,limit=None):
    """After an unload, llama-swap reports idle before the backend has released unified memory. Wait for it."""
    min_available=IDLE_MIN_AVAILABLE_GIB if min_available is None else min_available
    limit=MEMORY_SETTLE_SECONDS if limit is None else limit
    began=time.monotonic(); killed=False
    while available_gib()<min_available:
        elapsed=time.monotonic()-began
        if not killed and elapsed>=min(45,limit) and kill_orphaned_backends():
            killed=True; began=time.monotonic()  # give the kernel time to reclaim after the kill
            continue
        if elapsed>=limit:
            hog=largest_process()
            log.warning('Memory did not settle within %ss (%.1f GiB available); largest process: %s',limit,available_gib(),hog)
            DB.audit('cleanup.memory-slow','',f'{available_gib():.1f} GiB available after {limit}s; largest process {hog}')
            alert('cleanup.memory-slow',f'Only {available_gib():.1f} GiB available {limit}s after an unload; largest process {hog}.')
            return False
        await asyncio.sleep(3)
    return True

async def wait_for_memory(model,limit):
    """Wait (bounded) until the model's memory requirement is available; True when it is."""
    need=memory_need(model); began=time.monotonic()
    while available_gib()<need:
        if time.monotonic()-began>=limit: return False
        await asyncio.sleep(5)
    return True

async def unload_mac(machine):
    # A standalone machine holds its own memory; an unreachable one cannot keep the head from being free.
    try: (await RT.http.post(machine['swapUrl']+'/api/models/unload',timeout=180)).raise_for_status()
    except httpx.HTTPError: log.warning('%s did not acknowledge the unload; its models were left alone.',machine['name'])

async def unload():
    """Unload everything and wait for memory to settle. True when the head is verifiably free."""
    r=await RT.http.post(LLAMA+'/api/models/unload',timeout=180)
    r.raise_for_status()
    await asyncio.gather(*(unload_mac(m) for m in FLEET.standalone))
    await clear_other_domain('llama')
    end_load(record=False)
    return await settle_memory()

async def unload_machine(machine):
    """Unload one machine's models before its runtime reloads its configuration; the other machines keep theirs.
    True when the machine's memory is verifiably free (a standalone machine holds its own and is trusted)."""
    record=FLEET.by_id.get(machine)
    if record is None: return True  # A machine that left the registry holds nothing the head can release.
    if record['role']=='standalone':
        (await RT.http.post(record['swapUrl']+'/api/models/unload',timeout=180)).raise_for_status()
        return True
    (await RT.http.post(LLAMA+'/api/models/unload',timeout=180)).raise_for_status()
    await clear_other_domain('llama')
    end_load(record=False)
    return await settle_memory()

def typical_load_seconds(model):
    """Median of the last five measured loads, else the profile's typicalLoadSeconds, else a flat default."""
    measured=DB.typical_load_seconds(model)
    if measured: return measured
    profile=PROFILES.get(model,{})
    try: return max(1,int(profile.get('typicalLoadSeconds') or DEFAULT_LOAD_SECONDS))
    except (TypeError,ValueError): return DEFAULT_LOAD_SECONDS

def begin_load(model):
    """Start tracking a model load. One load is tracked at a time; a repeat for the same model keeps its clock."""
    load=RT.load
    if load and load['model']==model: return load
    if load: end_load(record=False)
    RT.load={'model':model,'began':time.monotonic(),'baseline':available_gib(),
             'typical':typical_load_seconds(model),'best':0.0,'source':'time','log':None}
    with contextlib.suppress(RuntimeError):
        RT.events_task=asyncio.get_running_loop().create_task(watch_load_logs(RT.load,swap_base(model)))
    return RT.load

def end_load(model=None,record=True):
    """Stop tracking the load in flight; record its duration when it completed. Returns the seconds or None."""
    load=RT.load
    if not load or (model and load['model']!=model): return None
    RT.load=None
    if RT.events_task and not RT.events_task.done(): RT.events_task.cancel()
    RT.events_task=None
    seconds=max(1,round(time.monotonic()-load['began']))
    if record: DB.record_load(load['model'],seconds)
    return seconds

def load_progress():
    """Progress of the load in flight: the best of memory growth, elapsed time and backend log hints.
    Never decreases within one load and stays below 1 until the model is actually ready."""
    load=RT.load
    if not load: return None
    elapsed=time.monotonic()-load['began']
    available=available_gib()
    memory=0.0
    if math.isfinite(load['baseline']) and math.isfinite(available):
        # Memory still being released by the previous model raises the baseline instead of counting as progress.
        if available>load['baseline']: load['baseline']=available
        memory=min(1.0,max(0.0,(load['baseline']-available)/max(1.0,memory_need(load['model']))))
    candidates={'log':load.get('log') or 0.0,'memory':memory,'time':min(0.95,max(0.0,elapsed/load['typical']))}
    source=max(candidates,key=candidates.get)
    fraction=min(0.99,candidates[source])
    if fraction>load['best']: load['best'],load['source']=fraction,source
    return {'model':load['model'],'fraction':round(load['best'],3),'elapsedSeconds':int(elapsed),
            'typicalSeconds':load['typical'],'source':load['source']}

PERCENT=re.compile(r'(\d{1,3})\s?%')
RATIO=re.compile(r'\b(\d+)/(\d+)\b')
def log_fraction(text,model):
    """Best-effort progress from one backend log line: the last percentage seen, or an x/y count on a
    load-related line. Lines that name a different catalog model are ignored; None when nothing applies."""
    if model not in text and any(other in text for other in PROFILES if other!=model): return None
    value=None
    for m in PERCENT.finditer(text):
        v=int(m.group(1))
        if v<=100: value=v/100
    if value is None and re.search(r'load|shard|tensor|checkpoint',text,re.I):
        for m in RATIO.finditer(text):
            x,y=int(m.group(1)),int(m.group(2))
            if y>=2 and x<=y: value=x/y
    return value

async def watch_load_logs(load,base=None):
    """Follow llama-swap's /api/events while a load is in flight for progress hints. Optional: any failure
    here is logged at debug level and never affects the load itself."""
    response=None
    try:
        response=await RT.http.send(RT.http.build_request('GET',(base or LLAMA)+'/api/events',timeout=httpx.Timeout(None,connect=5)),stream=True)
        async for line in response.aiter_lines():
            if RT.load is not load: return
            if not line.startswith('data:'): continue
            try: event=json.loads(line[5:].strip())
            except ValueError: continue
            if not isinstance(event,dict) or event.get('type')!='logData': continue
            data=event.get('data')
            if isinstance(data,str):
                try: parsed=json.loads(data)
                except ValueError: parsed=None
                if isinstance(parsed,dict): data=parsed
            text=data.get('data') if isinstance(data,dict) else data
            if not isinstance(text,str): continue
            value=log_fraction(text,load['model'])
            if value is not None and value>(load.get('log') or 0.0): load['log']=value
    except asyncio.CancelledError: raise
    except Exception as exc:
        log.debug('Load log follower stopped: %s',type(exc).__name__)
    finally:
        if response is not None:
            with contextlib.suppress(Exception): await response.aclose()

TELEMETRY="""import json,subprocess,pathlib
m={}
for l in pathlib.Path('/proc/meminfo').read_text().splitlines():
 a=l.split(); m[a[0].rstrip(':')]=int(a[1])
o={'online':True,'memoryTotalGiB':round(m['MemTotal']/1048576,1),'memoryAvailableGiB':round(m['MemAvailable']/1048576,1)}
try:
 a=subprocess.check_output(['nvidia-smi','--query-gpu=temperature.gpu,utilization.gpu,power.draw','--format=csv,noheader,nounits'],text=True,timeout=5).strip().split(',')
 for k,v in zip(['temperature','gpuUtilization','powerWatts'],a):
  try:o[k]=float(v)
  except ValueError:pass
except Exception:pass
s=[]
for p in pathlib.Path('/sys/class/net').glob('*/speed'):
 try:
  if (p.parent/'carrier').read_text().strip()=='1': s.append(int(p.read_text().strip()))
 except Exception:pass
o['fabricMbps']=max(s,default=0)
print(json.dumps(o))"""

async def read_machine(cmd):
    try:
        p=await asyncio.create_subprocess_exec(*cmd,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL)
        out,_=await asyncio.wait_for(p.communicate(),10)
        return json.loads(out)
    except Exception:
        if 'p' in locals() and p.returncode is None:
            p.kill(); await p.wait()
        return {'online':False}

async def telemetry():
    """The head's and its partner's readings, in that order. Standalone machines are read by standalone_telemetry."""
    if time.time()-RT.machines_at<(3 if RT.requests else 15): return RT.machines # Requests in flight refresh the readings faster.
    pair=[FLEET.head,*([FLEET.partner] if FLEET.partner else [])]
    commands=[['python3','-c',TELEMETRY]]
    if FLEET.partner: commands.append(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=4',FLEET.partner['ssh'],'python3 -c '+shlex.quote(TELEMETRY)])
    values=await asyncio.gather(*(read_machine(cmd) for cmd in commands))
    RT.machines=[{**v,'id':m['id'],'name':m['name']} for m,v in zip(pair,values)]
    RT.machines_at=time.time()
    return RT.machines

def probe_interval(machine):
    """How often a standalone machine's helper is asked: quickly while requests run or its power is changing, rarely while it sleeps."""
    if RT.power.get(machine,{}).get('state') in ('waking','sleeping'): return 4
    if not reachable(machine): return 30
    return 3 if RT.requests else 15

def settle_power(machine,online):
    """Power state follows the helper's answer: a waking machine that answers is awake, a sleeping one that stops
    answering is asleep, and one that never changes within the limit keeps its old state with a note."""
    if not FLEET.by_id[machine].get('power'): return
    current=RT.power.get(machine)
    if current is None:
        RT.power[machine]={'state':'awake' if online else 'asleep','since':time.time()}
        return
    state,since=current['state'],current['since']
    if online and state in ('waking','asleep'): RT.power[machine]={'state':'awake','since':time.time()}
    elif online and state=='sleeping' and time.time()-since>SLEEP_LIMIT:
        RT.power[machine]={'state':'awake','since':time.time(),'note':'The machine did not go to sleep. A program may have refused, or it woke again.'}
    elif not online and state in ('sleeping','awake'): RT.power[machine]={'state':'asleep','since':time.time()}
    elif not online and state=='waking' and time.time()-since>WAKE_LIMIT:
        RT.power[machine]={'state':'asleep','since':time.time(),'note':'The machine did not answer after the wake packets. Check that it is plugged in and Wake-on-LAN is on.'}

async def refresh_standalone(machine):
    value=await read_machine(helper_argv(machine,'telemetry'))
    entry=RT.standalone[machine]
    entry.update(reading=value,at=time.time(),due=time.time()+probe_interval(machine))
    settle_power(machine,bool(value.get('online')))

async def standalone_telemetry():
    """Each standalone machine's latest helper reading, keyed by registry id. Readings refresh in the background, so a
    sleeping machine's connection attempts never delay the owner's state; only a machine never read yet is awaited."""
    first=[]
    for m in FLEET.standalone:
        entry=RT.standalone.setdefault(m['id'],{'reading':{'online':False},'at':0,'due':0,'task':None})
        if (entry['task'] is None or entry['task'].done()) and time.time()>=entry['due']:
            entry['task']=asyncio.create_task(refresh_standalone(m['id']))
        if entry['at']==0 and entry['task'] is not None and not entry['task'].done(): first.append(entry['task'])
    if first: await asyncio.gather(*first,return_exceptions=True)
    return {m['id']:RT.standalone[m['id']]['reading'] for m in FLEET.standalone}

def fleet_readings(pair,standalone):
    """Readings keyed by registry id: the head and the partner take the pair's readings in order, each standalone machine its own."""
    ids=['head']+([FLEET.partner['id']] if FLEET.partner else [])
    return {**dict(zip(ids,pair)),**standalone}

async def status():
    """What runs and loads right now, with the head pair's readings."""
    processes,machines=await asyncio.gather(running_entries(),telemetry())
    live=[r.get('model',r.get('id','unknown')) for r in processes if isinstance(r,dict)]
    active=sum(1 for v in RT.requests.values() if not v.get('queued'))
    return {'maintenance':DB.setting('maintenance')=='1','running':live,'loading':load_progress(),
            'activeRequests':active,'queuedRequests':len(RT.requests)-active,'machines':machines}

MAX_TOOLS=64
MAX_STRUCTURED_BYTES=64*1024  # tools or a response_format the backend must compile into a grammar
MAX_JSON_DEPTH=24
NAME=re.compile(r'[A-Za-z0-9_.-]{1,64}')

def finite_number(v):
    """A JSON number the backend can take: no bool, no NaN/inf, no huge integer."""
    if isinstance(v,bool) or not isinstance(v,(int,float)): return False
    if isinstance(v,int): return abs(v)<2**53  # math.isfinite overflows on huge ints
    return math.isfinite(v)

def json_depth(value,depth=0):
    if depth>MAX_JSON_DEPTH: raise Conflict('The request nests JSON too deeply.')
    if isinstance(value,dict): return max([depth]+[json_depth(v,depth+1) for v in value.values()])
    if isinstance(value,list): return max([depth]+[json_depth(v,depth+1) for v in value])
    return depth

def bounded(value,what,limit=MAX_STRUCTURED_BYTES):
    """A structured field the backend compiles (grammar) or renders (template) is size- and depth-bounded."""
    if len(json.dumps(value).encode())>limit: raise Conflict(f'{what} is larger than the {limit//1024} KB limit.')
    json_depth(value)
    return value

def structured_options(data):
    """tools, tool_choice and response_format in the shapes llama.cpp understands; nothing else reaches its grammar compiler."""
    result={}
    tools=data.get('tools')
    if tools is not None:
        if not isinstance(tools,list) or len(tools)>MAX_TOOLS: raise Conflict(f'Send up to {MAX_TOOLS} tools.')
        for t in tools:
            fn=t.get('function') if isinstance(t,dict) else None
            if not isinstance(t,dict) or t.get('type')!='function' or not isinstance(fn,dict): raise Conflict('Each tool must be a function tool with a function object.')
            if not isinstance(fn.get('name'),str) or not NAME.fullmatch(fn['name']): raise Conflict('Tool names are 1 to 64 letters, digits, "_", "-" or ".".')
            if fn.get('description') is not None and not (isinstance(fn['description'],str) and len(fn['description'])<=4096): raise Conflict('Tool descriptions are up to 4,096 characters.')
            if fn.get('parameters') is not None and not isinstance(fn['parameters'],dict): raise Conflict('Tool parameters must be a JSON schema object.')
        if tools: result['tools']=bounded(tools,'tools')
    choice=data.get('tool_choice')
    if choice is not None:
        named=isinstance(choice,dict) and choice.get('type')=='function' and isinstance(choice.get('function'),dict) \
            and isinstance(choice['function'].get('name'),str) and NAME.fullmatch(choice['function']['name'])
        if not (isinstance(choice,str) and choice in ('none','auto','required') or named): raise Conflict('tool_choice must be none, auto, required or a named function.')
        result['tool_choice']=choice if isinstance(choice,str) else {'type':'function','function':{'name':choice['function']['name']}}
    fmt=data.get('response_format')
    if fmt is not None:
        if not isinstance(fmt,dict) or fmt.get('type') not in ('text','json_object','json_schema'): raise Conflict('response_format must be text, json_object or json_schema.')
        clean={'type':fmt['type']}
        if fmt['type']=='json_schema':
            spec=fmt.get('json_schema')
            if not isinstance(spec,dict) or not isinstance(spec.get('schema'),dict): raise Conflict('json_schema needs a schema object.')
            if spec.get('name') is not None and not (isinstance(spec['name'],str) and NAME.fullmatch(spec['name'])): raise Conflict('json_schema names are 1 to 64 letters, digits, "_", "-" or ".".')
            if spec.get('strict') is not None and not isinstance(spec['strict'],bool): raise Conflict('json_schema strict must be true or false.')
            clean['json_schema']={k:spec[k] for k in ('name','schema','strict') if spec.get(k) is not None}
        elif fmt['type']=='json_object' and fmt.get('schema') is not None:
            if not isinstance(fmt['schema'],dict): raise Conflict('json_object schema must be an object.')
            clean['schema']=fmt['schema']  # llama.cpp extension
        result['response_format']=bounded(clean,'response_format')
    return result

def validate_payload(data, *, allow_images=False):
    if not isinstance(data,dict): raise Conflict('Send a JSON object.')
    if not isinstance(data.get('model'),str): raise Conflict('Choose a model.')
    messages=data.get('messages')
    if not isinstance(messages,list) or not 1<=len(messages)<=1000: raise Conflict('Send between one and 1,000 messages.')
    clean=[]
    for m in messages:
        if not isinstance(m,dict) or m.get('role') not in ('system','user','assistant','tool'): raise Conflict('Invalid message role.')
        if m.get('content') is not None and not isinstance(m.get('content'),str):
            if not allow_images or m['role'] != 'user' or not isinstance(m['content'],list) or not 1 <= len(m['content']) <= 5:
                raise Conflict('This endpoint accepts text messages only.')
            attached = []
            for part in m['content']:
                if not isinstance(part,dict): raise Conflict('Invalid image content.')
                if part.get('type') == 'text' and set(part) == {'type','text'} and isinstance(part['text'],str): continue
                if part.get('type') != 'image_url' or set(part) != {'type','image_url'} or not isinstance(part['image_url'],dict) or set(part['image_url']) != {'url'}:
                    raise Conflict('Use text and attached image files only.')
                attached.append({'dataUrl':part['image_url']['url']})
            validate_images(attached)
        for k in ('tool_call_id','name'):
            if m.get(k) is not None and not (isinstance(m[k],str) and len(m[k])<=200): raise Conflict(f'Message {k} must be a string of up to 200 characters.')
        calls=m.get('tool_calls')
        if calls is not None:
            if not isinstance(calls,list) or len(calls)>MAX_TOOLS: raise Conflict(f'A message carries up to {MAX_TOOLS} tool calls.')
            for c in calls:
                fn=c.get('function') if isinstance(c,dict) else None
                if not isinstance(fn,dict) or not isinstance(fn.get('name'),str) or not NAME.fullmatch(fn['name']) or not isinstance(fn.get('arguments'),str) \
                   or (c.get('id') is not None and not (isinstance(c['id'],str) and len(c['id'])<=200)):
                    raise Conflict('Each tool call needs a function name and string arguments.')
        clean.append({k:m[k] for k in ('role','content','tool_calls','tool_call_id','name') if k in m})
    max_tokens=data.get('max_tokens',4096)
    if isinstance(max_tokens,bool) or not isinstance(max_tokens,int) or not 1<=max_tokens<=MAX_OUTPUT: raise Conflict(f'Maximum output must be between 1 and {MAX_OUTPUT:,} tokens.')
    result={'model':data['model']}
    for k,lo,hi in (('temperature',0,10),('top_p',0,1)):
        if data.get(k) is None: continue
        if not finite_number(data[k]) or not lo<=data[k]<=hi: raise Conflict(f'{k} must be a number between {lo} and {hi}.')
        result[k]=data[k]
    if data.get('seed') is not None:
        if not finite_number(data['seed']) or not isinstance(data['seed'],int): raise Conflict('seed must be an integer.')
        result['seed']=data['seed']
    if data.get('reasoning_effort') is not None:
        if not isinstance(data['reasoning_effort'],str) or not re.fullmatch(r'[a-z_]{1,20}',data['reasoning_effort']): raise Conflict('reasoning_effort must be a short lowercase word.')
        result['reasoning_effort']=data['reasoning_effort']
    result.update(structured_options(data))
    result.update(sampling_options(data))
    # Whitelisted keys only: n, stream and stream_options never pass through as sent.
    result.update(messages=clean,max_tokens=max_tokens,stream=True,stream_options={'include_usage':True})
    if len(json.dumps(result).encode())>MAX_BODY: raise Conflict('The prompt is larger than the 8 MB request limit.')
    json_depth(result)
    return result

def sampling_options(data):
    """Optional OpenAI/llama.cpp sampling fields, forwarded only with sane types. Null means absent."""
    ranges={'presence_penalty':(-2,2),'frequency_penalty':(-2,2),'repetition_penalty':(0,10),'top_k':(0,10000),'min_p':(0,1)}
    result={}
    stop=data.get('stop')
    if stop is not None:
        if isinstance(stop,str): stop=[stop]
        if not isinstance(stop,list) or len(stop)>8 or not all(isinstance(x,str) and 0<len(x)<=200 for x in stop): raise Conflict('Send up to eight stop strings.')
        if stop: result['stop']=stop
    for k in ('presence_penalty','frequency_penalty','repetition_penalty','top_k','min_p'):
        if data.get(k) is None: continue
        if not finite_number(data[k]): raise Conflict(f'{k} must be a finite number.')
        lo,hi=ranges[k]
        if not lo<=data[k]<=hi or (k=='top_k' and not isinstance(data[k],int)): raise Conflict(f'{k} must be between {lo} and {hi}.')
        result[k]=data[k]
    if data.get('logit_bias') is not None:
        if not isinstance(data['logit_bias'],dict) or len(data['logit_bias'])>300 or not all(finite_number(v) and -100<=v<=100 for v in data['logit_bias'].values()) \
           or not all(1<=len(k)<=64 for k in data['logit_bias']): raise Conflict('logit_bias must be an object of at most 300 numeric entries between -100 and 100.')
        result['logit_bias']=data['logit_bias']
    if data.get('timings_per_token') is not None:
        if not isinstance(data['timings_per_token'],bool): raise Conflict('timings_per_token must be true or false.')
        result['timings_per_token']=data['timings_per_token']
    return result

RECOVERING='The machines are recovering. New inference is temporarily disabled.'

async def enter_request(model, domain='llama', ident=None, meta=None, wait=True):
    """Admit a request. A ready model takes every request side by side (its runtime batches up to the profile's
    parallel setting and holds the rest). Each machine is its own lane: a load, a control operation or another
    inference domain needs only its machine to itself, and requests for that machine wait in a first-come queue
    while the other machines keep serving. One load runs at a time across the fleet. wait=False answers a held
    machine at once instead."""
    ident=ident or secrets.token_hex(12)
    queued=False
    deck=deck_runtime()
    try:
        while True:
            await deck.comfy.refuse(machine_of(model) if domain == "llama" else "head", reject=not wait)
            async with RT.slots:
                if DB.setting('quarantine')=='1': raise Conflict(RECOVERING)
                deadline=RT.requests[ident]['deadline'] if queued else now()+REQUEST_SECONDS
                machine=machine_of(model) if domain=='llama' else 'head'
                others=lane_entries(machine,exclude=ident)
                waiting=[v for v in others.values() if v.get('queued')]
                active={k:v for k,v in others.items() if not v.get('queued')}
                mine=RT.requests[ident]['queuedAt'] if queued else time.time()
                ahead=any(v['queuedAt']<mine for v in waiting)
                loaded=await running() if domain=='llama' else []
                ready=set(await running(ready=True)) if model in loaded else set()
                cold=domain=='llama' and model not in loaded
                serving=model in ready and all(not v.get('deckControl') and v['model'] in ready for v in active.values())
                # The load tracker and the control marker are single, so a cold start also waits for a load or control operation on any machine.
                loading=cold and any(k!=ident and not v.get('queued') and (v.get('cold') or v.get('deckControl')) for k,v in RT.requests.items())
                admitted=not ahead and (serving or not active) and not loading and not deck.comfy.busy(machine)
                if admitted and cold and not deck.resident_models and available_gib()<memory_need(model):
                    raise Conflict('The machines are still releasing memory from the previous model. Retry in a minute.')
                if admitted:
                    RT.requests[ident]={'model':model,'machine':machine,'task':asyncio.current_task(),'deadline':deadline,'cold':cold}
                    with contextlib.suppress(Exception):
                        if queued: deck.trace_admit(ident,cold)
                        else: deck.trace_start(ident,model,'personal',cold,meta=meta)
                    break
                if not wait:
                    name=machine_name(machine)
                    if loading and not active:
                        raise Conflict('Another model is loading or a model operation is running. Wait for it to finish before this model loads.')
                    raise Conflict(f'A model load or control operation is running on {name} and needs it to itself. Wait for it to finish.' if model in ready
                                   else f'Another request is running on {name}. Loading a model needs the machine to itself; wait for it to finish.')
                if not queued:
                    queued=True
                    RT.requests[ident]={'model':model,'machine':machine,'task':asyncio.current_task(),'deadline':deadline,'cold':False,'queued':True,'queuedAt':mine}
                    with contextlib.suppress(Exception):
                        deck.trace_start(ident,model,'personal',False,queued=True,meta=meta)
                if deadline<=now(): raise Conflict('The wait for a free sequence reached its limit. Retry shortly.')
                with contextlib.suppress(TimeoutError): await asyncio.wait_for(RT.slots.wait(),2)
        # A standalone machine shares no memory with the head's other services, so none of them are unloaded for it.
        if machine_of(model) not in [m['id'] for m in FLEET.standalone]: await clear_other_domain(domain)
        return ident,deadline
    except BaseException as exc:
        RT.requests.pop(ident,None)
        with contextlib.suppress(Exception):
            trace=deck.traces.get(ident)
            if trace and queued and isinstance(exc,Conflict): trace.finish('failed',str(exc))
            else: deck.trace_finish(ident,False)
        async with RT.slots: RT.slots.notify_all()
        raise

class ClientHungUp(Exception):
    """The LAN client closed its connection before its request was admitted."""

async def admit_lan(request,model,domain):
    """Admission for a LAN client, withdrawn as soon as the client hangs up while it waits in the queue:
    a request nobody is waiting for would otherwise keep its place until the machine frees up.
    The body has been read, so the request's next message is its disconnect."""
    admission=asyncio.ensure_future(enter_request(model,domain=domain))
    hangup=asyncio.ensure_future(request.receive())
    try:
        await asyncio.wait({admission,hangup},return_when=asyncio.FIRST_COMPLETED)
        if not admission.done(): raise ClientHungUp()
        ident,deadline=admission.result()
        if hangup.done():
            await finish_request(ident,False)
            raise ClientHungUp()
        return ident,deadline
    finally:
        for task in (admission,hangup):
            if not task.done():
                task.cancel()
                with contextlib.suppress(BaseException): await task

async def finish_request(ident,completed=False):
    entry=RT.requests.pop(ident,None) or {}
    with contextlib.suppress(Exception):
        deck=deck_runtime()
        deck.trace_finish(ident,completed)
        deck.touch_resident(entry.get('model'))
    async with RT.slots: RT.slots.notify_all()

class ProgressFilter:
    """Removes the progress-only events the server asked llama.cpp for, so a LAN client sees its usual stream.
    llama.cpp still sends its own opening role chunk, so a progress chunk with a role-only delta is dropped too.
    Ordinary lines pass through byte for byte; only chunk boundaries move to whole lines."""
    def __init__(self): self.tail=b''
    def feed(self,chunk):
        data=self.tail+chunk
        if b'\n' not in data:
            self.tail=data; return b''
        head,self.tail=data.rsplit(b'\n',1)
        kept=[line for line in map(self.line,head.split(b'\n')) if line is not None]
        return b'\n'.join(kept)+b'\n' if kept else b''
    def flush(self):
        tail,self.tail=self.tail,b''
        line=self.line(tail) if tail else None
        return line if line is not None else b''
    def line(self,raw):
        if not raw.startswith(b'data: ') or b'prompt_progress' not in raw: return raw
        try: event=json.loads(raw[6:])
        except ValueError: return raw
        if not isinstance(event,dict) or 'prompt_progress' not in event or event.get('usage'): return raw
        choices=event.get('choices') or []
        def content(choice):
            delta=choice.get('delta') if isinstance(choice,dict) else None
            return isinstance(choice,dict) and (choice.get('finish_reason') or isinstance(delta,dict) and any(delta.get(k) for k in ('content','reasoning_content','reasoning','tool_calls')))
        return raw if any(content(c) for c in choices) else None

async def stream_upstream(path,payload,base,ident,deadline,as_sse=True,release_request=True):
    response=None
    task=None
    entry=RT.requests.get(ident) or {}
    model=entry.get('model') or (payload.get('model') if isinstance(payload,dict) else None)
    cold=bool(entry.get('cold')) and model is not None
    meter=None
    completed=False
    try:
        RT.requests[ident]['task']=asyncio.current_task()
        timeout=max(1,deadline-time.time())
        async with asyncio.timeout(timeout):
            deck=deck_runtime()
            resident=bool(deck.resident_models and base in [LLAMA,*(m['swapUrl'] for m in FLEET.standalone)])
            if resident:
                task=asyncio.create_task(deck.ensure_resident(model,deadline,ident))
                while not task.done():
                    done,_=await asyncio.wait({task},timeout=10)
                    if not done: yield b': loading or making room\n\n' if as_sse else b'\n'
                await task
            deck_observe(ident,request_info=(path,payload,base))
            req=RT.http.build_request('POST',base+path,json=payload,timeout=httpx.Timeout(LOAD_TIMEOUT+3600,connect=10))
            # A warm model starts prefilling now; a cold one when its first byte arrives.
            # Started before the request is sent so the counter baseline predates it.
            if not cold: deck_observe(ident,phase='processing')
            task=asyncio.create_task(RT.http.send(req,stream=True))
            began=time.monotonic()
            if cold and not resident: begin_load(model)
            while not task.done():
                done,_=await asyncio.wait({task},timeout=10)
                if not done: yield b': loading or processing\n\n' if as_sse else b'\n'
                if time.monotonic()-began>LOAD_TIMEOUT+60: raise TimeoutError('Model startup exceeded the limit.')
            response=await task
            deck_observe(ident,http_status=response.status_code)
            if response.status_code>=400:
                deck_observe(ident,event={'error':True})
                # Do not forward stack traces or local paths from backend errors.
                msg='The model rejected this request. Check context/output limits and try again.'
                yield ('data: '+json.dumps({'error':{'message':msg,'code':'backend_error'}})+'\n\n').encode() if as_sse else (json.dumps({'error':msg})+'\n').encode()
                return
            if cold: end_load(model)  # The first byte of the upstream response means the backend is up.
            deck_observe(ident,phase='processing')
            if as_sse and 'return_progress' in (entry.get('liveFields') or ()): meter=ProgressFilter()
            async for chunk in response.aiter_bytes():
                deck_observe(ident,chunk=chunk)
                if meter is None: yield chunk
                else:
                    ready=meter.feed(chunk)
                    if ready: yield ready
            if meter is not None:
                ready=meter.flush()
                if ready: yield ready
            completed=True
    except TimeoutError:
        deck_observe(ident,event={'error':True})
        msg={'error':{'message':'The request reached its time limit. Partial output is preserved.','code':'execution_expired'}}
        yield ('data: '+json.dumps(msg)+'\n\n').encode() if as_sse else (json.dumps(msg)+'\n').encode()
    except asyncio.CancelledError:
        raise
    except Exception:
        deck_observe(ident,event={'error':True})
        yield b'data: {"error":{"message":"The model connection ended. Retry shortly.","code":"upstream_unavailable"}}\n\n' if as_sse else b'{"error":"Model connection ended"}\n'
    finally:
        # A client that hangs up has this task cancelled by Starlette, and that cancellation is raised
        # again at every await, so the release runs in its own task and is only waited for here.
        await asyncio.shield(detach(release_stream(ident,model,cold,task,response,completed,release_request)))

def detach(coro):
    """Start work that must finish even when the task starting it is being cancelled."""
    task=asyncio.ensure_future(coro)
    RT.detached.add(task)
    task.add_done_callback(RT.detached.discard)
    return task

async def release_stream(ident,model,cold,task,response,completed,release_request):
    try:
        if cold: end_load(model,record=False)  # A load that never answered is not a measurement.
        if task and not task.done():
            task.cancel()
            with contextlib.suppress(BaseException): await task
        if task and task.done() and response is None:
            with contextlib.suppress(BaseException): response=task.result()
        if response: await response.aclose()
    finally:
        if release_request: await finish_request(ident,completed)

async def quarantine(reason):
    DB.set_setting('maintenance','1')
    DB.set_setting('quarantine','1')
    DB.audit('cleanup.failed',reason,'Access locked until the owner resumes recovery successfully.')
    alert('quarantine',f'Cleanup failed ({reason}). Model changes and inference are locked until the owner resumes recovery.','high')

async def resume_recovery():
    """The owner's way out of quarantine: every machine is unloaded and the head's memory verified before admission reopens."""
    async with RT.lock:
        if DB.setting('quarantine')!='1':
            DB.set_setting('maintenance','0')  # A state directory from the guard may carry its rental maintenance flag.
            return {'quarantined':False}
        if RT.requests: raise Conflict('Recovery waits until running requests and model operations finish.')
        if await unload() is False: raise Conflict('Memory cleanup is still finishing. Recovery remains paused.')
        DB.set_setting('deck.control-pending','')
        DB.set_setting('deck.residency-pending','')
        DB.set_setting('quarantine','0')
        DB.set_setting('maintenance','0')
    DB.audit('recovery.resumed')
    return {'quarantined':False}

async def sweep():
    """One scheduler pass: request deadlines, then Ownlight's background work."""
    t=now()
    for v in list(RT.requests.values()):
        if v['deadline']<=t and v.get('task') and not v.get('cancelRequested'):
            v['cancelRequested']=True
            v['task'].cancel()
    try: await deck_runtime().tick()
    except Exception: log.warning('Ownlight background work will retry.')

async def tick():
    while True:
        try: await sweep()
        except asyncio.CancelledError: raise
        except Exception:
            log.exception('Scheduler pass failed; it retries in two seconds.')
            DB.audit('scheduler.error',detail='Scheduler will retry.')
        await asyncio.sleep(2)

@asynccontextmanager
async def lifespan(app):
    if len(API_KEY)<32: raise RuntimeError('Set OWNLIGHT_API_KEY to a random value of at least 32 characters before starting.')
    cipher()
    RT.http=httpx.AsyncClient(limits=httpx.Limits(max_connections=30),trust_env=False)
    deck=deck_runtime()
    # Resident models outlive a restart: nothing is unloaded unless a control or residency operation was cut short.
    kept=bool(deck.resident_models and not DB.setting('deck.control-pending','') and not DB.setting('deck.residency-pending',''))
    if DB.setting('booted')=='1' and not kept:
        # llama-swap and Ollama start in parallel with the server; wait for
        # them briefly instead of quarantining on the first refused connection.
        for attempt in range(BOOT_UNLOAD_ATTEMPTS):
            try:
                if await unload() is False: raise RuntimeError('Model memory did not settle after restart.')
                break
            except Exception:
                if attempt==BOOT_UNLOAD_ATTEMPTS-1:
                    alert('boot.recovery-failed',f'The model services did not answer after {BOOT_UNLOAD_ATTEMPTS} attempts; the server quarantined itself.','high')
                    await quarantine('restart')
                else: await asyncio.sleep(BOOT_UNLOAD_DELAY)
    DB.set_setting('booted','1')
    # Restart recovery above unloads uncertain controls before admission.
    if DB.setting('quarantine')!='1':
        DB.set_setting('deck.control-pending','')
        DB.set_setting('deck.residency-pending','')
    alert('server.start','Server started'+(' and kept the resident models.' if kept else '.'),'low')
    task=asyncio.create_task(tick())
    yield
    await deck.close()
    task.cancel()
    with contextlib.suppress(BaseException): await task
    if RT.events_task and not RT.events_task.done(): RT.events_task.cancel()
    stopping=alert('server.stop','Server stopping.','low')
    if stopping:
        with contextlib.suppress(BaseException): await asyncio.wait_for(stopping,6)
    await RT.http.aclose()

app=FastAPI(lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)

def listener(request):
    """Which listener a request arrived on, from the port the launcher bound; never from a client header."""
    port=request.scope['server'][1]
    if port==SETTINGS['api']['port']: return 'api'
    ollama=SETTINGS['ollamaGateway']
    if OLLAMA and ollama and port==ollama['port']: return 'ollama'
    return 'gateway'

@app.middleware('http')
async def perimeter(request,call_next):
    if listener(request)=='api':
        token=request.headers.get('authorization','').removeprefix('Bearer ')
        if not API_KEY or not hmac.compare_digest(token.encode(),API_KEY.encode()): return error('Authentication required.',401,'unauthorized')
        if not request.url.path.startswith(('/bridge/ownlight/', '/bridge/model-deck/')): return error('Not found.',404,'not_found')
    elif request.url.path.startswith('/bridge/'): return error('Not found.',404,'not_found')
    length=request.headers.get('content-length','0')
    try:
        if int(length)>MAX_BODY: return error('Request exceeds 8 MB.',413,'request_too_large')
    except ValueError: return error('Invalid content length.',400,'invalid_request')
    try:
        response=await call_next(request)
        if response.status_code>=400 and request.method=='POST' and request.url.path.rstrip('/').endswith(('chat/completions','v1/completions','api/chat','api/generate')):
            with contextlib.suppress(Exception): deck_runtime().trace_rejected(response.status_code)
        return response
    except Conflict as exc: return conflict_response(exc)
    except Exception:
        # Method and path only: the body, query string, and headers are never logged.
        log.exception('Unhandled error serving %s %s',request.method,request.url.path)
        return error('The machine connection is unavailable. Retry shortly.',503,'fleet_unavailable')

@app.exception_handler(Conflict)
async def conflict_handler(request,exc): return conflict_response(exc)

def conflict_response(exc):
    if isinstance(exc, MemoryChoice):
        return JSONResponse({'error': {'message': str(exc), 'code': 'unload_required', 'memoryChoice': exc.memory_choice}}, status_code=409)
    return error(str(exc))

async def body(request,optional=False):
    result=bytearray()
    async for chunk in request.stream():
        result.extend(chunk)
        if len(result)>MAX_BODY: raise Conflict('Request exceeds 8 MB.')
    if optional and not result: return {}
    try: return json.loads(result)
    except ValueError: raise Conflict('Send valid JSON.')

@app.api_route('/bridge/model-deck/{path:path}',methods=['GET','POST','PUT','DELETE'])
@app.api_route('/bridge/ownlight/{path:path}',methods=['GET','POST','PUT','DELETE'])
async def ownlight_route(request:Request,path:str):
    deck=deck_runtime()
    unregistered=deck.unregistered_rows()
    # Removing a profile or a copy forgets rows on a machine that left the registry, so these stay open while paused.
    cleanup=(request.method=='DELETE' and re.fullmatch(r'(downloads|artifacts)/[a-f0-9]{24}',path)) or (request.method=='POST' and path=='models/remove-profile')
    if unregistered and not cleanup:
        named=[f"{row['kind']} {row['id']} on {', '.join(row['machines'])}" for row in unregistered]
        rows='; '.join(named[:10])+(f'; and {len(named)-10} more' if len(named)>10 else '')
        message=(f'Ownlight is paused: {rows} name machines missing from the machine registry. Add those machines back to the configuration file and restart the server. '
                 'A machine that is gone for good can have its profiles and copies removed without answering; Ownlight resumes once no row names it.')
        return JSONResponse({'error':{'message':message,'type':'machine_registry_mismatch','code':'machine_registry_mismatch','rows':unregistered}},status_code=503)
    return await deck.route(request,path)

INFERENCE=('v1/chat/completions','v1/completions','v1/messages','api/v1/chat','api/chat','api/generate','api/embeddings','api/embed')

@app.api_route('/{path:path}',methods=['GET','POST','DELETE','PUT','PATCH'])
async def gateway(path:str,request:Request):
    ollama=listener(request)=='ollama'
    base=OLLAMA if ollama else LLAMA
    safe_reads={'health','running','v1/models','api/tags','api/ps','api/version','api/v1/models'}
    if FLEET.standalone and not ollama and request.method=='GET' and path in ('running','v1/models'):
        # One LAN gateway lists the whole fleet: each standalone machine's models appear beside the head's.
        if path=='running': return JSONResponse({'running':await running_entries()})
        head=await fetch_json(LLAMA,'/v1/models')
        return JSONResponse({**head,'data':list(head.get('data',[]))+await standalone_json('/v1/models','data')})
    if request.method=='GET' and path in safe_reads:
        r=await RT.http.get(base+'/'+path,timeout=10)
        return Response(r.content,status_code=r.status_code,media_type=r.headers.get('content-type','application/json'))
    if ollama and request.method=='POST' and path=='api/show':
        r=await RT.http.post(base+'/'+path,json=await body(request),timeout=10)
        return Response(r.content,status_code=r.status_code,media_type=r.headers.get('content-type','application/json'))
    if request.method=='GET' and not ollama and path=='api/events':
        upstream=await RT.http.send(RT.http.build_request('GET',base+'/'+path,timeout=None),stream=True)
        async def events():
            try:
                async for chunk in upstream.aiter_bytes(): yield chunk
            finally: await upstream.aclose()
        return StreamingResponse(events(),status_code=upstream.status_code,media_type='text/event-stream')
    DB.assert_operator()
    if request.method=='POST' and path in INFERENCE:
        data=await body(request)
        model=data.get('model','')
        if ollama:
            tags=await fetch_json(OLLAMA,'/api/tags')
            if model not in {m['name'] for m in tags.get('models',[])}: raise Conflict('Choose an installed Ollama model.')
        else:
            await require_model(model)
            base=swap_base(model)
        live=()
        if not ollama and path=='v1/chat/completions':
            deck=deck_runtime()
            data=deck.personal_defaults(model,data)
            data,live=deck.live_fields(model,data)
        try: ident,deadline=await admit_lan(request,model,'ollama' if ollama else 'llama')
        except ClientHungUp: return error('The client hung up while waiting for a sequence.',499,'client_hung_up')
        if live: RT.requests[ident]['liveFields']=live
        wants_stream=data.get('stream',not path.startswith('v1/'))
        sse=path.startswith('v1/')
        if not wants_stream or path in ('api/embeddings','api/embed'):
            completed=False
            try:
                async with asyncio.timeout(max(1,deadline-time.time())):
                    deck=deck_runtime()
                    if not ollama and deck.resident_models:
                        await deck.ensure_resident(model,deadline,ident)
                    deck_observe(ident,request_info=('/'+path,data,base))
                    r=await RT.http.post(base+'/'+path,json=data,timeout=LOAD_TIMEOUT+3600)
                    deck_observe(ident,http_status=r.status_code)
                    if r.status_code>=400:
                        deck_observe(ident,event={'error':True})
                        return error('The model rejected the request. Check its supported limits.',r.status_code,'backend_error')
                    with contextlib.suppress(Exception): deck_observe(ident,event=r.json())
                    completed=True
                    return Response(r.content,status_code=r.status_code,media_type='application/json')
            finally:
                await finish_request(ident,completed)
        return StreamingResponse(stream_upstream('/'+path,data,base,ident,deadline,sse),media_type='text/event-stream' if sse else 'application/x-ndjson')
    deck=deck_runtime()
    if not ollama and deck.resident_models and request.method=='POST' and path.startswith('api/models/load/'):
        return JSONResponse(await deck.start_control('load',{'model':path.removeprefix('api/models/load/')}),status_code=202)
    async with RT.lock:
        DB.assert_operator()
        if RT.requests and request.method!='GET': raise Conflict('A request is running. Model changes are locked.')
        # Keep llama-swap's LAN UI while idle; its actions still pass through this gateway.
        if not ollama and (path.startswith(('ui','api/','assets/')) or path in ('','unload')):
            if request.method=='POST' and path.startswith('api/models/load/'):
                await require_model(path.removeprefix('api/models/load/'))
                await clear_other_domain('llama')
            r=await RT.http.request(request.method,base+'/'+path,params=request.query_params,content=await request.body(),headers={'content-type':request.headers.get('content-type','application/json')},timeout=LOAD_TIMEOUT)
            return Response(r.content,status_code=r.status_code,headers={k:v for k,v in r.headers.items() if k.lower() in ('content-type','cache-control','location')})
    return error('This operation is not available through the gateway.',404,'not_found')

async def serve():
    import uvicorn
    listeners=[SETTINGS['api'],SETTINGS['gateway'],*([SETTINGS['ollamaGateway']] if OLLAMA and SETTINGS['ollamaGateway'] else [])]
    configs=[uvicorn.Config(app,host=l['host'],port=l['port'],log_level='warning',access_log=False,lifespan='on' if i==0 else 'off') for i,l in enumerate(listeners)]
    servers=[uvicorn.Server(c) for c in configs]
    for server in servers: server.install_signal_handlers=lambda:None
    await asyncio.gather(*(server.serve() for server in servers))
