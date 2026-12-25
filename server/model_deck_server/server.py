"""Model Deck's server: the owner API under /bridge/model-deck/ and the LAN gateway in front of each machine's llama-swap.

The API listener takes one bearer key. The gateway listeners take none and serve
the local network. Every inference request, from a LAN client or from Model
Deck's own chat, passes the same admission lanes, so a load or a control
operation always has its machine to itself.
"""
import asyncio
import contextlib
import hmac
import ipaddress
import json
import logging
import math
import os
import re
import secrets
import signal
import subprocess
import shlex
import sys
import time
import urllib.parse
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import yaml
from cryptography.fernet import Fernet
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response, StreamingResponse

from . import anthropic, fleetview, names, ninfer, recipes, responses
from .fleet import NVIDIA_KINDS, helper, model_memory
from .images import fit_images, validate_images
from .prefill import StreamMeasurements
from .residency import MemoryChoice, Unreached, WouldUnload
from .store import Store, Conflict, StateError, Unreadable
from .tasks import run_program

MAX_BODY = 64 * 1024 * 1024
# llama-swap event streams relayed to LAN browsers at once. They have their own connection pool, so open streams
# never hold the connections inference needs.
RELAYS = 8
MAX_OUTPUT = 32768
ALERT_DEBOUNCE = 300
# Seconds a response write may wait on a connected client that is not reading. A client that reads, however slowly,
# drains its socket long before this; one that stops would otherwise hold its inference slot until the request deadline.
WRITE_WAIT = 30
STOP_ALERT_SECONDS = 1  # The longest a stop waits for its own alert to be delivered.
FASTEST_READ_GIB = 5  # A second. A load timed faster than this ended before its weights were in memory.
WAKE_LIMIT, SLEEP_LIMIT = 120, 90  # Seconds a wake or a sleep may take before the state says it did not happen.
BACKEND_NAMES = {'llama-server', 'ds4-server'}
log = logging.getLogger('model-deck')  # Tracebacks and operations only; never prompts, payloads, or headers.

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
    API_KEY = names.setting('API_KEY', environ)
    DATA_KEY = names.setting('DATA_KEY', environ)
    ALERT_TOKEN = names.setting('ALERT_TOKEN', environ)
    limits = SETTINGS['limits']
    LOAD_TIMEOUT, REQUEST_SECONDS = limits['loadTimeoutSeconds'], limits['requestSeconds']
    MEMORY_SETTLE_SECONDS = limits['memorySettleSeconds']
    BOOT_UNLOAD_ATTEMPTS, BOOT_UNLOAD_DELAY = limits['bootUnloadAttempts'], limits['bootUnloadDelaySeconds']
    IDLE_MIN_AVAILABLE_GIB = FLEET.head['memory']['idleMinAvailableGiB']


def now(): return int(time.time())
def cipher():
    if not DATA_KEY: raise RuntimeError('MODEL_DECK_DATA_KEY must be configured.')
    return Fernet(DATA_KEY.encode())
def seal(value): return cipher().encrypt(json.dumps(value).encode()).decode()
def unseal(value): return json.loads(cipher().decrypt(value.encode()))
def error(message,status=409,code='resource_locked'):
    return JSONResponse({'error':{'message':message,'type':code,'code':code}},status_code=status)

REJECTED='The model rejected the request. Check its supported limits.'
def rejection(status,body,ollama=False):
    """A backend's refusal for the client: a 4xx names why in one line, without paths; a 5xx stays generic.

    A bare "rejected" hid NInfer's "Unexpected reasoning effort high" from Claude Code for a day (2026-10-21).
    """
    if not 400<=status<500: return REJECTED
    try: said=json.loads(body)
    except ValueError: return REJECTED
    if not isinstance(said,dict): return REJECTED
    fault=said.get('error')
    detail=fault.get('message') if isinstance(fault,dict) else said.get('message') or said.get('detail')  # SGLang's flat error, FastAPI's.
    if ollama and isinstance(fault,str): detail=fault  # Its own routes' error is the sentence itself.
    if not isinstance(detail,str): return REJECTED
    # Template errors put the reason on their last line; earlier lines quote the template.
    line=[part.strip() for part in detail.strip().splitlines() if part.strip()][-1:] or ['']
    reason=re.sub(r'^(?:Error: )?(?:Jinja Exception: )?','',line[0])
    reason=re.sub(r'(?:[A-Za-z]:)?(?:[\\/][\w.~-]+){2,}[\\/]?','[path]',reason)[:240].strip()
    return f'The model rejected the request: {reason}' if reason else REJECTED

class Runtime:
    def __init__(self):
        self.lock=asyncio.Lock()
        self.slots=asyncio.Condition(self.lock) # Admission waits here; finished requests notify it.
        self.requests={}
        self.detached=set()   # Cleanups that must run to the end after their request's task was cancelled.
        self.catalog=[]
        self.catalog_at=0
        self.launchers=(None,{}) # The llama-swap configuration last parsed and each model's program in it (launchers()).
        self.machines=[]
        self.machines_at=0
        self.worked_at={} # When each group of machines read together was last seen at work.
        self.machines_task=None # The head pair's reading in flight; callers that find the readings old share it.
        self.standalone={}    # Standalone machine readings by registry id: reading, at, due and the refresh task.
        self.listed_at=None   # When a LAN client first asked for the machines' readings (machine_rows()).
        self.head_silent=False  # Whether the head's llama-swap missed its last listing read.
        self.views={}         # Each standalone machine's last llama-swap answers by registry id (fleetview.py).
        self.power={}         # Power state by registry id for the machines with Wake-on-LAN and sleep control.
        self.http=None
        self.relay_http=None  # The relays' own pool (RELAYS), apart from self.http's.
        self.load=None        # The model load in flight, if any (progress and duration tracking).
        self.events_task=None # llama-swap log follower for the load in flight.
        self.alerted={}       # kind -> monotonic time of the last alert sent.
        self.relays=set()     # llama-swap event streams relayed to LAN browsers; a stop ends them (end_relays).
        self.stopping=False   # Set when the process is asked to stop (serve()).
        self.deck=None

RT=Runtime()

def deck_runtime():
    """Model Deck's services for the current state database, built on first use."""
    if RT.deck is None or RT.deck.db_path!=Path(DB.path):
        from . import server
        from .deck import Deck
        RT.deck=Deck(server)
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
                # Not every runtime streams its progress; the server reads the others' figures beside the stream.
                if phase=='processing': deck.watch_prefill(ident)

def alert(kind,message,priority=None):
    """Owner notification through ntfy: fire-and-forget, debounced per kind, never raises.
    Messages carry operational facts only (never prompts, payloads, or keys)."""
    if not SETTINGS['alertUrl'] or RT.http is None: return None
    t=time.monotonic()
    if t-RT.alerted.get(kind,-ALERT_DEBOUNCE)<ALERT_DEBOUNCE: return None
    RT.alerted[kind]=t
    headers={'Title':'Model Deck','Tags':kind}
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
    extra=['--models',record['models']] if record['kind'] in NVIDIA_KINDS else []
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
    """How admission messages name a lane: the Sparks share one, each standalone machine has its own."""
    record=FLEET.by_id.get(machine)
    if record and record['role']=='standalone': return record['name']
    if len(FLEET.sparks)>2: return 'the DGX Spark cluster'
    return 'the '+FLEET.pair['name'] if FLEET.pair else FLEET.head['name']

def sentence_start(text): return text[:1].upper()+text[1:]

def lane_of(machine):
    """The admission lane a machine belongs to: each standalone machine has its own, the Sparks share the head's."""
    record=FLEET.by_id.get(machine)
    return 'head' if record and record['role']!='standalone' else machine

def quarantined():
    """Lanes whose last operation could not be verified, each with the reason; they refuse work until the owner resumes recovery."""
    return json.loads(DB.setting('quarantine.machines','{}'))

def recovering(lane):
    return f'{sentence_start(machine_name(lane))} is recovering. Its models are paused until the owner resumes recovery; the other machines keep serving.'

def assert_lane(machine):
    """Refuse a model change on a machine whose last operation could not be verified: '' asks for every machine and
    None for none (a files-only operation). A fleet-wide recovery refuses them all."""
    DB.assert_operator()
    if machine is None: return
    held=[lane for lane in quarantined() if machine=='' or lane==lane_of(machine)]
    if held: raise Conflict(recovering(held[0]))

def lane_entries(machine,exclude=None):
    """Admission entries holding or waiting for this machine. A fleet-wide entry (machine '') counts on every lane,
    an entry without a machine (a files-only operation) on none, and asking for '' returns them all."""
    if machine is None: return {}
    return {k:v for k,v in RT.requests.items() if k!=exclude and (machine=='' or v.get('machine','head') in ('',machine))}

def lane_state():
    """What each machine lane serves, waits on and holds right now."""
    deck=deck_runtime()
    lanes=[{'id':'head','machines':['head',*(m['id'] for m in FLEET.partners)]}]
    lanes+=[{'id':m['id'],'machines':[m['id']]} for m in FLEET.standalone]
    locked=quarantined()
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
        lane['quarantined']=lane['id'] in locked
        if lane['quarantined']: lane.update(held=True,operation='recovery',recoveryReason=recovering(lane['id']))
    if deck.studio: deck.studio.hold(lanes)
    deck.comfy.hold(lanes)
    return lanes

async def head_json(path,default):
    """A read of the head's llama-swap for a listing. The other machines are still listed when it does not answer."""
    try: found=await fetch_json(LLAMA,path)
    except (httpx.HTTPError,ValueError):
        RT.head_silent=True
        return default
    RT.head_silent=False
    return found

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

def unavailable_reason(machine):
    """Why a machine cannot serve its models now, in the owner's words, or None when nothing is known against it."""
    if machine=='head' and RT.head_silent: return f"llama-swap on {FLEET.head['name']} is not answering, so its models can't load. Check the {FLEET.head['llamaSwap']['unit']} service there."
    if machine not in [m['id'] for m in FLEET.standalone]: return None
    name=FLEET.by_id[machine]['name']
    if not reachable(machine):
        if RT.power.get(machine,{}).get('state') in ('asleep','sleeping'): return f'{name} is asleep. Wake it in Machines, or choose a model on another machine.'
        return f'{name} is not answering. Check that it is on and connected, or choose a model on another machine.'
    view=RT.views.get(machine)
    if view and view.serving is False: return f"{name} is on, but its model runtime is not answering, so its models can't load until it does."
    return None

def probe_soon(machine):
    """The next state poll probes this machine at once, after a wake or sleep was asked for."""
    if machine in RT.standalone: RT.standalone[machine]['due']=0

async def standalone_json(path,key):
    """One list from every reachable standalone machine's llama-swap, from its last answer, which is read again in the
    background (fleetview.py). A machine that is asleep, or awake and not serving, lists nothing and never delays a request."""
    return await fleetview.listed(RT.http,FLEET.standalone,reachable,RT.views,path,key)

async def running_entries(lane='head',listing=False):
    """llama-swap's /running rows across the head and every connected standalone machine, each with the machine it
    runs on (the head's llama-swap serves the Spark pair). A head that does not answer fails a decision about its own
    lane; it is left out for another machine's lane, and for a listing."""
    if listing: head=(await head_json('/running',{})).get('running',[])
    else: head=await swap_entries(LLAMA) if lane=='head' else []
    standalone=await asyncio.gather(*(fleetview.listed(RT.http,[m],reachable,RT.views,'/running','running') for m in FLEET.standalone))
    return [{**r,'machine':machine} if isinstance(r,dict) else r
            for machine,rows in [('head',head),*((m['id'],rows) for m,rows in zip(FLEET.standalone,standalone))] for r in rows]

ENGINE_NAMES={'llama.cpp':'llama.cpp','vllm':'vLLM','sglang':'SGLang','sglang-omni':'SGLang Omni','ds4':'DS4','tensorfold':'TensorFold'}

def launchers():
    """The program each qualified model's llama-swap command starts, read again only when the head's llama-swap
    configuration changes: admission asks on every request. Only a program named by its absolute path is kept:
    llama-swap finds any other on its own PATH. A file or a command this cannot parse names none, since llama-swap
    reads more than this does (comment lines in a command)."""
    path=Path(FLEET.head['llamaSwap']['config'])
    try: stamp=path.stat()
    except OSError: return {}
    version=(str(path),stamp.st_mtime_ns,stamp.st_size)
    if RT.launchers[0]==version: return RT.launchers[1]
    try: config=yaml.safe_load(path.read_text())
    except (OSError,ValueError,yaml.YAMLError): config=None  # ValueError covers a file that is not UTF-8.
    models,macros=(config.get('models'),config.get('macros') or {}) if isinstance(config,dict) else (None,None)
    if not isinstance(models,dict) or not isinstance(macros,dict): models={}
    programs={}
    for model,entry in models.items():
        command=entry.get('cmd') if isinstance(entry,dict) else None
        if not isinstance(command,str): continue
        for key,value in macros.items(): command=command.replace('${'+key+'}',str(value))
        try: program=(shlex.split(command) or [''])[0]
        except ValueError: continue
        if program.startswith('/'): programs[model]=program
    RT.launchers=(version,programs)
    return programs

def missing_launchers():
    """Qualified models whose llama-swap command starts a program the head does not have, each with why it cannot start."""
    missing={}
    for model,program in launchers().items():
        if not os.access(program,os.X_OK):
            engine=deck_runtime().engine(model)
            missing[model]=(f"{ENGINE_NAMES.get(engine,engine)} is not installed on {FLEET.head['name']}, so this model can't start there. "
                            'Install it, or choose another model.')
    return missing

def missing_weights(model):
    """Why a qualified model cannot start when every file its catalog entry lists is gone from the head, or None. One
    left is enough to offer it: some entries also list a cache the runtime rebuilds."""
    storage=CATALOG.get(deck_runtime().source_model(model),{}).get('storage')
    if not storage or any((Path(FLEET.head['storageHome'])/path).exists() for path in storage['paths']): return None
    return (f"This model's files are no longer on {FLEET.head['name']}, so it can't start there. "
            'Copy them back, or choose another model.')

def qualified_profiles():
    """A launcher left in llama-swap without a matching profile cannot serve a gateway request."""
    return {**PROFILES,**deck_runtime().profiles()}

async def catalog():
    if time.time()-RT.catalog_at<5: return RT.catalog
    data=await head_json('/v1/models',{})
    rows=list(data.get('data',[]))
    rows+=await standalone_json('/v1/models','data')
    profiles=qualified_profiles()
    missing=missing_launchers()
    result=[]
    for m in rows:
        profile=profiles.get(m['id'])
        if not profile: continue # A model llama-swap lists without a catalog or Deck profile is not offered.
        reason=FLEET.too_many(profile) or missing.get(m['id']) or missing_weights(m['id'])
        result.append({'id':m['id'],'name':m.get('name',m['id']),'machine':'head',**profile,'typicalLoadSeconds':typical_load_seconds(m['id']),
                       'available':not reason,'status':m.get('status',{}).get('value','unloaded')})
        if reason: result[-1]['unavailableReason']=reason
        with contextlib.suppress(Exception):  # A date is never worth a failed listing.
            added=added_at(m['id']); loads=DB.load_history().get(m['id'])
            result[-1].update(addedAt=added[0],addedFrom=added[1],lastLoadedAt=loads[1] if loads else None,recentLoads=loads[2] if loads else 0)
    with contextlib.suppress(Exception): DB.added_seeded()
    RT.catalog=result
    RT.catalog_at=time.time()
    return result

async def require_model(model):
    match=next((m for m in await catalog() if m['id']==model),None)
    if not match:
        stored=deck_runtime().profiles().get(model)
        raise Conflict(stored and unavailable_reason(stored['machine']) or 'This model is not in the qualified live catalog.')
    return match

async def running(ready=False,lane=None):
    """Loaded model names. ready=True keeps only backends answering now; a starting or stopping model is left out.
    lane keeps only that lane's: two machines may list one model id, and one's copy says nothing about the other's."""
    names=[]
    for r in await running_entries(lane or 'head'):
        if not isinstance(r,dict): names.append(str(r)); continue
        if ready and r.get('state')!='ready': continue
        if lane is not None and r['machine']!=lane: continue
        names.append(r.get('model',r.get('id',r.get('model_id','unknown'))))
    return names

async def ollama_holds(model):
    """Whether Ollama already has this model in memory, so a request for it needs nothing from llama-swap."""
    names={model,model if ':' in model else model+':latest'}
    data=await fetch_json(OLLAMA,'/api/ps')
    return any(m.get('name') in names or m.get('model') in names for m in data.get('models',[]))

async def clear_other_domain(domain):
    """The head's llama-swap and Ollama share its memory: a llama-swap load first unloads Ollama's models, and an
    Ollama request first unloads llama-swap's."""
    if domain=='llama':
        if not OLLAMA: return
        try: data=await fetch_json(OLLAMA,'/api/ps')
        except httpx.ConnectError: return  # Ollama is not running, so it holds no memory.
        for m in data.get('models',[]):
            r=await RT.http.post(OLLAMA+'/api/generate',json={'model':m['name'],'keep_alive':0},timeout=90)
            r.raise_for_status()
    else:
        r=await RT.http.post(LLAMA+'/api/models/unload',timeout=120)
        r.raise_for_status()

def available_gib():
    """GiB free where the head's models run: unified memory on a Spark, graphics memory on a PC. Infinite where neither can be read."""
    reading=model_memory(FLEET.head['kind'])
    return reading[0] if reading else float('inf')

def memory_need(model):
    """GiB that must be available before this model is started: the profile's memoryGiB, else the head's default."""
    profile=PROFILES.get(model) or deck_runtime().profiles().get(model,{})
    head=FLEET.head['memory']
    return float(profile.get('memoryGiB',head['weightsMaxGiB'] if profile.get('nodes',1)>1 else head['defaultModelGiB']))

def started_by_llama_swap(pid):
    """Whether a process belongs to llama-swap's own service, which its orphans never leave. Anyone else's llama-server
    on this machine does not."""
    try: return any(line.rstrip().endswith('/'+FLEET.head['llamaSwap']['unit']) for line in open(f'/proc/{pid}/cgroup'))
    except OSError: return False

def processes():
    """Every process on this machine: {pid: (parent, name)}."""
    rows=subprocess.run(['ps','-eo','pid,ppid,comm'],capture_output=True,text=True,timeout=5).stdout.splitlines()[1:]
    table={}
    for r in rows:
        parts=r.split(None,2)
        if len(parts)==3 and parts[0].isdigit() and parts[1].isdigit(): table[int(parts[0])]=(int(parts[1]),parts[2].strip())
    return table

def runtimes_exited():
    """Whether llama-swap's service has no process left beside llama-swap itself."""
    try: return not any(started_by_llama_swap(pid) for pid,(_,comm) in processes().items() if comm!='llama-swap')
    except (OSError,subprocess.SubprocessError): return False

def orphaned_backends():
    """Backend processes llama-swap gave up on: known server binaries re-parented to init or the user's systemd."""
    try:
        table=processes()
        return [pid for pid,(ppid,comm) in table.items() if comm in BACKEND_NAMES and (ppid==1 or table.get(ppid,(0,''))[1]=='systemd') and started_by_llama_swap(pid)]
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
    """After an unload, llama-swap reports idle before the backend has released its memory. Wait for it."""
    # A PC's desktop and other programs share its graphics card, so the idle floor may never return; a backend that has
    # exited holds none of it.
    shared=min_available is None and FLEET.head['kind']=='linux-pc'
    min_available=IDLE_MIN_AVAILABLE_GIB if min_available is None else min_available
    limit=MEMORY_SETTLE_SECONDS if limit is None else limit
    began=time.monotonic(); killed=False
    while available_gib()<min_available and not (shared and runtimes_exited()):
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
    deck_runtime().gives_back([m['id'] for m in FLEET.sparks])  # settle_memory waits for the head alone.
    return await settle_memory()

async def unload_machine(machine,need=None):
    """Unload one machine's models before its runtime reloads its configuration; the other machines keep theirs.
    True when the machine's memory is verifiably free (a standalone machine holds its own and is trusted): the idle
    floor, or need GiB when a load is waiting for exactly that."""
    record=FLEET.by_id.get(machine)
    if record is None: return True  # A machine that left the registry holds nothing the head can release.
    if record['role']=='standalone':
        try: response=await RT.http.post(record['swapUrl']+'/api/models/unload',timeout=180)
        except (httpx.ConnectError,httpx.ConnectTimeout):
            raise Unreached(f"{record['name']} did not answer, so nothing on it was changed. Check that it is awake, then retry.")
        response.raise_for_status()
        return True
    (await RT.http.post(LLAMA+'/api/models/unload',timeout=180)).raise_for_status()
    await clear_other_domain('llama')
    end_load(record=False)
    deck_runtime().gives_back([m['id'] for m in FLEET.sparks])
    return await settle_memory(need)

def cut_off_operation():
    """What the pending markers say the last process was changing when it stopped: (machine, kind, model), machine ''
    for the whole fleet, or None when no runtime was being changed. A marker an older server wrote names no machine."""
    control,residency=DB.setting('deck.control-pending',''),DB.setting('deck.residency-pending','')
    try: operation=json.loads(control) if control else {}
    except ValueError: operation=None
    if not isinstance(operation,dict) or residency=='*': return '','unload',''
    if residency=='other-runtime-cleanup': return None  # Only Ollama was being cleared; no llama-swap had been asked anything.
    if residency: return machine_of(residency),'unload' if operation.get('kind')=='unload' else 'load',residency
    # A resident load or unload changes llama-swap only under the residency marker; these unload their machine first.
    if operation.get('kind') in ('configure','remove-profile','delete-storage') and operation.get('machine') is not None:
        return operation['machine'],operation['kind'],operation.get('model','')
    return None

def as_expected(kind,model,rows):
    """Whether a machine's llama-swap rows show what the cut-off operation would have left."""
    if kind=='load': return any(r.get('model')==model for r in rows) and all(r.get('state')=='ready' for r in rows)
    if kind=='unload': return all(r.get('model')!=model for r in rows)
    return not rows

async def recover_cut_off(machine,kind,model):
    """Unload what an operation cut short by a restart may have left half done: the whole fleet for a fleet-wide one, else
    only its machine, and that only when the machine's llama-swap shows something other than what the operation expected.
    The load or unload of a model ends that model alone where others serve beside it: they are no part of it.
    Returns what was unloaded: '' for every machine, a machine id, or None."""
    if machine=='':
        if await unload() is False: raise RuntimeError('Model memory did not settle after restart.')
        return ''
    record=FLEET.by_id.get(machine)
    if record is None: return None
    standalone=record['role']=='standalone'
    try: rows=await swap_entries(record['swapUrl'] if standalone else LLAMA)
    except (httpx.HTTPError,ValueError):
        if not standalone: raise
        return None  # A standalone machine that does not answer runs nothing, as every fleet read takes it.
    if as_expected(kind,model,rows): return None
    if kind in ('load','unload') and any(r.get('model')!=model and r.get('state')=='ready' for r in rows):
        # llama-swap may not know the model any more, and to unload it is an error then.
        if any(r.get('model')==model for r in rows): await deck_runtime().stop(model)
        return None
    if await unload_machine(machine) is False: raise RuntimeError('Model memory did not settle after restart.')
    return machine

def added_at(model):
    """When this model was added and how that is known: its download's end or its first measured load, whichever is earlier."""
    def backfill():
        times=[]
        row=deck_runtime().db.get('profiles',model)
        artifact=deck_runtime().db.get('artifacts',row['artifactId']) if row and row.get('artifactId') else None
        if artifact and artifact.get('completedAt'): times.append((int(artifact['completedAt']),'download'))
        loads=DB.load_history().get(model)
        if loads: times.append((int(loads[0]),'firstLoad'))
        return min(times) if times else (None,None)
    return DB.added(model,backfill)

def typical_load_seconds(model):
    """The store's measurement, else the profile's typicalLoadSeconds; None when there is neither."""
    measured=DB.typical_load_seconds(model,memory_need(model)/FASTEST_READ_GIB)
    if measured: return measured
    try: return max(1,int(PROFILES.get(model,{})['typicalLoadSeconds']))
    except (KeyError,TypeError,ValueError): return None

def begin_load(model):
    """Start tracking a model load. One load is tracked at a time; a repeat for the same model keeps its clock."""
    load=RT.load
    if load and load['model']==model: return load
    if load: end_load(record=False)
    RT.load={'model':model,'began':time.monotonic(),'baseline':available_gib() if swap_base(model)==LLAMA else math.nan,
             'typical':typical_load_seconds(model),'best':0.0,'source':'time','log':None}
    with contextlib.suppress(RuntimeError):
        RT.events_task=asyncio.get_running_loop().create_task(watch_load_logs(RT.load,swap_base(model)))
    return RT.load

def end_load(model=None,record=True,answered=True):
    """Stop tracking the load in flight; record its duration when it completed. Returns the seconds or None."""
    load=RT.load
    if not load or (model and load['model']!=model): return None
    RT.load=None
    if RT.events_task and not RT.events_task.done(): RT.events_task.cancel()
    RT.events_task=None
    seconds=max(1,round(time.monotonic()-load['began']))
    if record: DB.record_load(load['model'],seconds,answered=answered)
    return seconds

def load_progress():
    """Progress of the load in flight: the best of memory growth, elapsed time and backend log hints.
    Never decreases within one load and stays below 1 until the model is actually ready. typicalSeconds is 0 for a model
    nobody has timed: the iPhone app reads both as numbers and drops the whole fleet state over a null."""
    load=RT.load
    if not load: return None
    elapsed=time.monotonic()-load['began']
    # Changes in head memory tell us nothing about a standalone worker.
    available=available_gib() if math.isfinite(load['baseline']) else math.nan
    memory=0.0
    if math.isfinite(load['baseline']) and math.isfinite(available):
        # Memory still being released by the previous model raises the baseline instead of counting as progress.
        if available>load['baseline']: load['baseline']=available
        memory=min(1.0,max(0.0,(load['baseline']-available)/max(1.0,memory_need(load['model']))))
    typical=load['typical']
    candidates={'log':load.get('log') or 0.0,'memory':memory,'time':min(0.95,max(0.0,elapsed/typical)) if typical else 0.0}
    source=max(candidates,key=candidates.get)
    fraction=min(0.99,candidates[source])
    if fraction>load['best']: load['best'],load['source']=fraction,source
    return {'model':load['model'],'fraction':round(load['best'],3),'elapsedSeconds':int(elapsed),
            'typicalSeconds':typical or 0,'source':load['source']}

PERCENT=re.compile(r'(?<![.\d])(\d{1,3}(?:\.\d+)?)\s?%')
RATIO=re.compile(r'\b(\d+)/(\d+)\b')
def log_fraction(text,model):
    """Best-effort progress from one backend log line: the last percentage seen, or an x/y count on a
    load-related line. Lines that name a different catalog model are ignored; None when nothing applies."""
    if model not in text and any(other in text for other in PROFILES if other!=model): return None
    if not re.search(r'load(?!ing requests)|shard|tensor|checkpoint|weights', text, re.I): return None
    if re.search(r'unload|gpu util|cache hit|memory usage|prompt eval', text, re.I): return None
    value=None
    for m in PERCENT.finditer(text):
        v=float(m.group(1))
        if v<=100: value=v/100
    if value is None:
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
try:
 g={}
 for l in subprocess.check_output(['nvidia-smi','--query-compute-apps=pid,used_memory','--format=csv,noheader,nounits'],text=True,timeout=5).splitlines():
  p,_,u=l.partition(',')
  if u.strip().isdigit(): g[p.strip()]=g.get(p.strip(),0)+int(u)
 n={}
 for f in ('/proc/net/tcp','/proc/net/tcp6'):
  for l in pathlib.Path(f).read_text().splitlines()[1:]:
   a=l.split()
   if a[3]=='0A': n['socket:['+a[9]+']']=int(a[1].rsplit(':',1)[1],16)
 b={}
 for p,u in g.items():
  try:fds=list(pathlib.Path('/proc/'+p+'/fd').iterdir())
  except OSError:continue
  for d in fds:
   try:t=n.get(str(d.readlink()))
   except OSError:continue
   if t:b[str(t)]=u
 o['gpuMemoryMiBByPort']=b
except Exception:pass
s=[]
for p in pathlib.Path('/sys/class/net').glob('*/speed'):
 try:
  if (p.parent/'carrier').read_text().strip()=='1': s.append(int(p.read_text().strip()))
 except Exception:pass
o['fabricMbps']=max(s,default=0)
print(json.dumps(o))"""

async def read_machine(cmd):
    try: return json.loads((await run_program(cmd,10))[1])
    except Exception: return {'online':False}

SETTLING_SECONDS=8 # How long after its work a GPU's power still falls, so the readings keep up with it.

def reading_interval(group,readings):
    """Seconds between two readings of the machines read together: few while requests run or one of their GPUs computes,
    since a client may reach a model past this server, and until the power has settled after that."""
    if RT.requests or any((r.get('gpuUtilization') or 0)>=10 for r in readings): RT.worked_at[group]=time.time()
    return 3 if time.time()-RT.worked_at.get(group,0)<SETTLING_SECONDS else 15

def schedule_sparks_reading():
    """The Sparks' next reading, started if the last one is old, or None while it is fresh."""
    if time.time()-RT.machines_at<reading_interval('head',RT.machines): return None
    # Owner polls arrive together: each used to start its own python3 and ssh while a reading was already on its way.
    if RT.machines_task is None or RT.machines_task.done(): RT.machines_task=asyncio.create_task(read_pair())
    return RT.machines_task

async def telemetry():
    """The head's and its partners' readings, in that order. Standalone machines are read by standalone_telemetry."""
    reading=schedule_sparks_reading()
    return await asyncio.shield(reading) if reading else RT.machines

async def read_pair():
    sparks=[FLEET.head,*FLEET.partners]
    commands=[['python3','-c',TELEMETRY]]
    commands+=[['ssh','-o','BatchMode=yes','-o','ConnectTimeout=4',m['ssh'],'python3 -c '+shlex.quote(TELEMETRY)] for m in FLEET.partners]
    values=await asyncio.gather(*(read_machine(cmd) for cmd in commands))
    if FLEET.head['kind']=='linux-pc' and values[0].get('online') and (card:=await asyncio.to_thread(model_memory,'linux-pc')):
        values[0].update(memoryAvailableGiB=round(card[0],1),memoryTotalGiB=round(card[1],1))
    RT.machines=[{**v,'id':m['id'],'name':m['name']} for m,v in zip(sparks,values)]
    RT.machines_at=time.time()
    note_free(RT.machines)
    return RT.machines

def note_free(readings):
    """Keeps the most memory each Spark was seen to have free: what it has with no model loaded."""
    most=json.loads(DB.setting('deck.most-free','{}'))
    more={r['id']:r['memoryAvailableGiB'] for r in readings if finite_number(r.get('memoryAvailableGiB')) and r['memoryAvailableGiB']>most.get(r['id'],0)}
    if more: DB.set_setting('deck.most-free',json.dumps({**most,**more}))

def probe_interval(machine):
    """How often a standalone machine's helper is asked: quickly while requests run or its power is changing, rarely while it sleeps."""
    if RT.power.get(machine,{}).get('state') in ('waking','sleeping'): return 4
    if not reachable(machine): return 30
    return reading_interval(machine,[RT.standalone[machine]['reading']])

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
    elif not online and state in ('sleeping','awake'):
        # Unasked, it may as well be restarting under somebody's hands: a job waits a while before it wakes such a machine.
        RT.power[machine]={'state':'asleep','since':time.time(),**({'unasked':True} if state=='awake' else {})}
    elif not online and state=='waking' and time.time()-since>WAKE_LIMIT:
        RT.power[machine]={'state':'asleep','since':time.time(),'note':'The machine did not answer after the wake packets. Check that it is plugged in and Wake-on-LAN is on.'}

async def refresh_standalone(machine):
    entry=RT.standalone[machine]
    value=await read_machine(helper_argv(machine,'telemetry'))
    # One missed probe from a machine that was answering is usually a dropped connection, not a machine that went
    # away: it is asked once more before it reads as offline or asleep, and its last reading stands meanwhile.
    if not value.get('online') and entry['reading'].get('online'): value=await read_machine(helper_argv(machine,'telemetry'))
    # A machine too busy to answer over SSH in time is not gone while its llama-swap still answers: only its figures are unknown.
    if not value.get('online') and entry['reading'].get('online'):
        await fleetview.refresh(RT.http,[FLEET.by_id[machine]],reachable,RT.views)
        if fleetview.serving(RT.views,machine): value={'online':True}
    before=entry['reading']
    entry.update(reading=value,at=time.time(),due=time.time()+probe_interval(machine))
    settle_power(machine,bool(value.get('online')))
    await clear_stopped_runtimes(machine,before,value)

async def clear_stopped_runtimes(machine,before,reading):
    """macOS can kill a runtime without llama-swap noticing. Confirm repeated refusals on an idle Mac before
    clearing its stale row. Reserve only that machine so a concurrent reload cannot be mistaken for a dead process."""
    record=FLEET.by_id[machine]
    if record['kind']!='mac-studio': return
    def stopped(value):
        rows=value.get('stoppedRuntimes')
        if not value.get('online') or not isinstance(rows,list): return set()
        return {m for m in rows if isinstance(m,str) and re.fullmatch(r'deck-[a-f0-9]{16}',m)}
    candidates=stopped(before)&stopped(reading)
    if not candidates: return
    async with RT.slots:
        if lane_entries(machine) or deck_runtime().comfy.busy(machine): return
        try: assert_lane(machine)
        except Conflict: return
        candidates={m for m in candidates if machine_of(m)==machine}
        if not candidates: return
        ident=secrets.token_hex(12)
        RT.requests[ident]={'model':'','machine':machine,'task':None,'deadline':now()+LOAD_TIMEOUT,'cold':False,'deckControl':True}
    try:
        confirmed=await read_machine(helper_argv(machine,'telemetry'))
        for model in sorted(candidates&stopped(confirmed)):
            try: (await RT.http.post(record['swapUrl']+'/api/models/unload/'+model,timeout=30)).raise_for_status()
            except httpx.HTTPError as exc:
                log.warning('%s: llama-swap did not clear stopped model %s (%s). Retrying on the next reading.',record['name'],model,type(exc).__name__)
                continue
            log.warning('%s: cleared stopped model %s from llama-swap.',record['name'],model)
            RT.catalog_at=0
            await fleetview.refresh(RT.http,[record],reachable,RT.views)
    finally:
        async with RT.slots:
            RT.requests.pop(ident,None)
            RT.slots.notify_all()

def schedule_standalone_probe(machine):
    entry=RT.standalone.setdefault(machine,{'reading':{'online':False},'at':0,'due':0,'task':None})
    # Work that began since the last reading does not wait for the time set then.
    if (entry['task'] is None or entry['task'].done()) and time.time()>=min(entry['due'],entry['at']+probe_interval(machine)):
        entry['task']=asyncio.create_task(refresh_standalone(machine))
    return entry

async def standalone_telemetry():
    """Each standalone machine's latest helper reading, keyed by registry id. Readings refresh in the background, so a
    sleeping machine's connection attempts never delay the owner's state; only a machine never read yet is awaited."""
    first=[]
    for m in FLEET.standalone:
        entry=schedule_standalone_probe(m['id'])
        if entry['at']==0 and entry['task'] is not None and not entry['task'].done(): first.append(entry['task'])
    if first: await asyncio.gather(*first,return_exceptions=True)
    return {m['id']:RT.standalone[m['id']]['reading'] for m in FLEET.standalone}

# What the keyless LAN gateway tells of a machine's reading, under the names it uses: no address, user or process.
LISTED_FIGURES={'powerWatts':'powerWatts','gpuUtilization':'gpuUtilization','temperature':'temperatureC',
                'memoryTotalGiB':'memoryTotalGiB','memoryAvailableGiB':'memoryAvailableGiB'}
FIRST_READING_SECONDS=2 # How long after a start the listings wait for the machines' first readings.

def last_readings():
    """Each machine's last reading and when it was taken, by registry id. The Sparks are read together, the others apart."""
    return {**{r['id']:(r,RT.machines_at) for r in RT.machines},**{ident:(e['reading'],e['at']) for ident,e in RT.standalone.items()}}

async def machine_rows():
    """Every machine's last reading, for the LAN listings. Asking starts the next ones at the pace the owner's pages
    keep them, so they stay fresh with no page open, and waits for none but a first. A machine that is asleep gets the
    same rare probe as from those pages and no wake packet. A figure a machine does not give is left out."""
    probes=[(RT.machines_at,schedule_sparks_reading())]+[(e['at'],e['task']) for e in (schedule_standalone_probe(m['id']) for m in FLEET.standalone)]
    if RT.listed_at is None: RT.listed_at=time.monotonic()
    left=RT.listed_at+FIRST_READING_SECONDS-time.monotonic()
    first=[task for at,task in probes if not at and task and not task.done()]
    if first and left>0: await asyncio.wait(first,timeout=left)
    readings=last_readings()
    rows=[]
    for m in FLEET.machines:
        reading,at=readings.get(m['id'],({},0))
        rows.append({'id':m['id'],'name':m['name'],'online':bool(reading.get('online')),
                     **{name:reading[key] for key,name in LISTED_FIGURES.items() if finite_number(reading.get(key))},**({'readAt':at} if at else {})})
    return rows

def fleet_readings(pair,standalone):
    """Readings keyed by registry id: the head and its partners take the pair's readings in order, each standalone machine its own."""
    ids=['head']+[m['id'] for m in FLEET.partners]
    return {**dict(zip(ids,pair)),**standalone}

async def status():
    """What runs and loads right now, with the head pair's readings."""
    processes,machines=await asyncio.gather(running_entries(listing=True),telemetry())
    live=[r.get('model',r.get('id','unknown')) for r in processes if isinstance(r,dict)]
    active=sum(1 for v in RT.requests.values() if not v.get('queued'))
    return {'maintenance':DB.setting('maintenance')=='1','running':live,'loading':load_progress(),
            'runningModels':[{'model':r.get('model',r.get('id','unknown')),'machine':r['machine'],'state':r.get('state')} for r in processes if isinstance(r,dict)],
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
    if len(json.dumps(result).encode())>MAX_BODY: raise Conflict(f'The prompt is larger than the {MAX_BODY >> 20} MB request limit.')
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

async def enter_request(model, domain='llama', ident=None, meta=None, wait=True, source='personal'):
    """Admit a request. A ready model takes every request side by side (its runtime batches up to the profile's
    parallel setting and holds the rest). Each machine is its own lane: a load, a control operation or another
    inference domain needs only its machine to itself, and requests for that machine wait in a first-come queue
    while the other machines keep serving. One load runs at a time across the fleet. wait=False answers a held
    machine at once instead."""
    ident=ident or secrets.token_hex(12)
    queued=False
    deck=deck_runtime()
    try:
        missing=FLEET.too_many(qualified_profiles().get(model,{})) or missing_launchers().get(model) or missing_weights(model) if domain=='llama' else None
        while True:
            # Read before the lock: every admission and every finished request waits on it, so a slow runtime must
            # never be asked while it is held. The lane state below is read under the lock each pass.
            own=lane_of(machine_of(model))
            loaded=await running(lane=own) if domain=='llama' else []
            await deck.comfy.refuse(machine_of(model) if domain == "llama" else "head", reject=not wait, loaded=model in loaded)
            if domain=='llama': loaded=await running(lane=own)  # A probe can take seconds, and a model can come or go meanwhile.
            if model in loaded and await deck.jobs.ended_beside(model,own): loaded=[m for m in loaded if m!=model]
            fresh=domain!='llama' and deck.jobs.holder('head') and not await ollama_holds(model)
            if missing and model not in loaded: raise Conflict(missing)
            ready=set(await running(ready=True,lane=own)) if model in loaded else set()
            async with RT.slots:
                if DB.setting('quarantine')=='1': raise Conflict(RECOVERING)
                deadline=RT.requests[ident]['deadline'] if queued else now()+REQUEST_SECONDS
                machine=machine_of(model) if domain=='llama' else 'head'
                if lane_of(machine) in quarantined(): raise Conflict(recovering(lane_of(machine)))
                others=lane_entries(machine,exclude=ident)
                waiting=[v for v in others.values() if v.get('queued')]
                active={k:v for k,v in others.items() if not v.get('queued')}
                mine=RT.requests[ident]['queuedAt'] if queued else time.time()
                if queued and 'refused' in RT.requests[ident]: raise Conflict(RT.requests[ident]['refused'])
                # A model is ready for llama-swap before it has answered (first_answer), and until then its load may still
                # end it. Whoever waits for that stands in nobody's way.
                starts={v['model'] for v in active.values() if v.get('cold') or v.get('up')} if deck.resident_models else set()
                ahead=any(v['queuedAt']<mine and v['model'] not in starts for v in waiting)
                if (meta or {}).get('ephemeral') and model not in ready:
                    raise Conflict('This model is no longer loaded. Choose Load in the model picker before sending a message.')
                cold=domain=='llama' and model not in loaded
                serving=model in ready and model not in starts and all(v.get('up') if v.get('deckControl') else v['model'] in ready or v.get('releasing') for v in active.values())
                # The load tracker and the control marker are single, so a cold start also waits for a load or control operation on any machine.
                loading=cold and any(k!=ident and not v.get('queued') and (v.get('cold') or v.get('deckControl')) for k,v in RT.requests.items())
                admitted=not ahead and (serving or not active) and not loading and not deck.comfy.busy(machine)
                if cold or fresh: deck.jobs.refuse(lane_of(machine))  # At once: a render takes hours, and whoever asked can use another machine.
                if admitted:
                    RT.requests[ident]={'model':model,'machine':machine,'task':asyncio.current_task(),'deadline':deadline,'cold':cold,'ollama':domain!='llama'}
                    if (meta or {}).get('ephemeral'): RT.requests[ident]['noAutoLoad']=True
                    with contextlib.suppress(Exception):
                        if queued: deck.trace_admit(ident,cold)
                        else: deck.trace_start(ident,model,source,cold,meta=meta)
                    break
                if not wait:
                    name=machine_name(machine)
                    if loading and not active:
                        raise Conflict('Another model is loading or a model operation is running. Wait for it to finish before this model loads.')
                    if others and model not in ready and not any(v.get('deckControl') or v.get('cold') for v in active.values()):
                        raise Conflict(deck.answering_words(lane_of(machine),exclude=ident))
                    raise Conflict(f'A model load or control operation is running on {name} and needs it to itself. Wait for it to finish.')
                if not queued:
                    queued=True
                    RT.requests[ident]={'model':model,'machine':machine,'task':asyncio.current_task(),'deadline':deadline,'cold':False,'queued':True,'queuedAt':mine}
                    with contextlib.suppress(Exception):
                        deck.trace_start(ident,model,source,False,queued=True,meta=meta)
                if deadline<=now(): raise Conflict('The wait for a free sequence reached its limit. Retry shortly.')
                with contextlib.suppress(TimeoutError): await asyncio.wait_for(RT.slots.wait(),2)
        if cold and not deck.resident_models and lane_of(machine)=='head' and available_gib()<memory_need(model):
            # The lane is idle, so the model it served last is only waiting out its idle timer. Release it here,
            # outside the admission lock, instead of refusing until that timer runs out.
            if not await unload_machine(machine,memory_need(model)):
                raise Conflict(f'Not enough memory is free on {machine_name(machine)} for this model even with its other models unloaded: '
                               f'{available_gib():.0f} GiB free of the {memory_need(model):.0f} GiB it needs. Close what else is using that memory, then retry.')
        # A standalone machine shares no memory with the head's other services, so none of them are unloaded for it.
        # A model already in memory needs none either: only a load clears the other domain.
        needs_memory=cold if domain=='llama' else not await ollama_holds(model)
        if needs_memory and machine_of(model) not in [m['id'] for m in FLEET.standalone]: await clear_other_domain(domain)
        return ident,deadline
    except BaseException as exc:
        RT.requests.pop(ident,None)
        with contextlib.suppress(Exception):
            trace=deck.traces.get(ident)
            if trace and isinstance(exc,Conflict): trace.finish('failed',str(exc))
            elif isinstance(exc,Exception): deck_observe(ident,event={'error':True})
            deck.trace_finish(ident,False)
        async with RT.slots: RT.slots.notify_all()
        raise

class ClientHungUp(Exception):
    """The LAN client closed its connection before its request was admitted."""

async def admit_lan(request,model,domain,client='api',ephemeral=False):
    """Admission for a LAN client, withdrawn as soon as the client hangs up while it waits in the queue:
    a request nobody is waiting for would otherwise keep its place until the machine frees up.
    The body has been read, so the request's next message is its disconnect. client names the app in the usage ledger."""
    meta={'client':client,'receivedAt':request.scope.get('model-deck.receivedAt')}
    if ephemeral: meta['ephemeral']=True
    # An ephemeral request keeps no prompt or answer, but it is recorded like any other so the owner's history shows it ran.
    ident=secrets.token_hex(12)
    admission=asyncio.ensure_future(enter_request(model,domain=domain,ident=ident,meta=meta))
    hangup=asyncio.ensure_future(request.receive())
    try:
        await asyncio.wait({admission,hangup},return_when=asyncio.FIRST_COMPLETED)
        if not admission.done(): raise ClientHungUp()
        deadline=admission.result()[1]
        if hangup.done():
            await finish_request(ident,False)
            raise ClientHungUp()
        return ident,deadline
    finally:
        for task in (admission,hangup):
            if not task.done():
                task.cancel()
                with contextlib.suppress(BaseException): await task
                # anyio takes a cancel that comes as its connection stands for its own, and the admission goes through.
                if task is admission and ident in RT.requests: await finish_request(ident,False)
        request.scope['model-deck.recorded']=ident in deck_runtime().traces

async def unless_hung_up(request,work):
    """Wait for work while the client waits for a whole answer. A client that hangs up cancels it, and with it the
    upstream request, so its lane is not held for an answer nobody will read."""
    task=asyncio.ensure_future(work)
    hangup=asyncio.ensure_future(request.receive())
    try:
        await asyncio.wait({task,hangup},return_when=asyncio.FIRST_COMPLETED)
        if not task.done(): raise ClientHungUp()
        return task.result()
    finally:
        for pending in (task,hangup):
            if not pending.done():
                pending.cancel()
                with contextlib.suppress(BaseException): await pending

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

class Ending:
    """Whether a relayed stream reached its end: a finish reason in a chat or completion chunk, the stream's own
    data: [DONE], or Ollama's done. A stream that stops without one was cut off, however cleanly its connection closed.
    Quotes and newlines in generated text arrive escaped, so a reply cannot fake a mark."""
    MARK=re.compile(rb'"finish_reason"\s*:\s*"|"done"\s*:\s*true|\ndata:\s*\[DONE\]')
    def __init__(self): self.seen,self.tail=False,b'\n'  # The stream starts on a new line.
    def feed(self,chunk):
        if self.seen: return
        data=self.tail+chunk
        self.seen=self.MARK.search(data) is not None
        self.tail=data[-40:]  # A mark split across two chunks is found in the next one.

KEEPALIVE_SECONDS,COUNT_SECONDS=10,1

class Quiet:
    """What goes into a stream while the model sends nothing: a keep-alive every 10 seconds and, for a client that takes
    prompt progress, the exact counts dgpp and SGLang keep beside the reply, as the chunk llama.cpp puts in its own.
    An estimate stays in the trace, and nothing is put inside an event that has not ended. In Ollama's stream it is a
    space, since its clients read each line as JSON and stop at a blank one."""
    def __init__(self,deck,ident,progress):
        self.deck,self.ident,self.progress=deck,ident,progress
        self.moved,self.waited,self.whole,self.line=StreamMeasurements(),0,True,True
    def pace(self): return COUNT_SECONDS if self.progress and self.ident in self.deck.prefill_tasks else KEEPALIVE_SECONDS
    def passed(self,chunk): self.waited,self.whole,self.line=0,chunk.endswith((b'\n\n',b'\r\n\r\n')),chunk.endswith(b'\n')
    def frame(self,waited,keepalive):
        self.waited+=waited
        trace=self.deck.traces.get(self.ident) if self.progress and self.whole else None
        if trace and trace.first is None and trace.data['promptProgressSource']=='runtime' and (
                count:=self.moved.observe({'prompt_progress':trace.data['promptProgress']})):
            self.waited=0
            return ('data: '+json.dumps({'choices':[],'prompt_progress':count})+'\n\n').encode()
        # Inside a line it would break the event, and a tool call can lose a piece that way.
        if self.waited<KEEPALIVE_SECONDS or not self.line: return None
        self.waited=0
        return keepalive

async def stream_upstream(path,payload,base,ident,deadline,as_sse=True,release_request=True,translated=False):
    response=None
    task=None
    entry=RT.requests.get(ident) or {}
    model=entry.get('model') or (payload.get('model') if isinstance(payload,dict) else None)
    cold=bool(entry.get('cold')) and model is not None
    meter=None
    ending=Ending()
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
                    if not done: yield b': loading or making room\n\n' if as_sse else b' '
                await task
                RT.requests[ident]['cold']=False  # Ready: later loads and controls stop waiting on this request.
            deck_observe(ident,request_info=(path,payload,base))
            # A model that is ready starts prefilling now; one llama-swap has yet to load, when its first byte arrives.
            # Started before the request is sent so the counter baseline predates it.
            if resident or not cold: deck_observe(ident,phase='processing')
            if cold and not resident: begin_load(model)
            while True:
                req=RT.http.build_request('POST',base+path,json=payload,timeout=httpx.Timeout(LOAD_TIMEOUT+3600,connect=10))
                task=asyncio.create_task(RT.http.send(req,stream=True))
                began=time.monotonic()
                quiet=Quiet(deck,ident,as_sse and (translated or entry.get('progress')))
                while not task.done():
                    pace=quiet.pace()
                    done,_=await asyncio.wait({task},timeout=pace)
                    if not done and (frame:=quiet.frame(pace,b': loading or processing\n\n' if as_sse else b' ')): yield frame
                    if time.monotonic()-began>LOAD_TIMEOUT+60: raise TimeoutError('Model startup exceeded the limit.')
                response=await task
                deck_observe(ident,http_status=response.status_code)
                if response.status_code<400: break
                # Do not forward stack traces or local paths from backend errors.
                body=b''
                with contextlib.suppress(Exception): body=(await response.aread())[:65536]
                msg=rejection(response.status_code,body,base==OLLAMA)
                if translated and (again:=responses.amended(payload,response.status_code,msg)):
                    payload=again
                    await response.aclose()
                    continue
                deck_observe(ident,event={'error':True})
                yield ('data: '+json.dumps({'error':{'message':msg,'code':'backend_error','status':response.status_code}})+'\n\n').encode() if as_sse else (json.dumps({'error':msg})+'\n').encode()
                return
            if cold:
                end_load(model)  # The first byte of the upstream response means the backend is up.
                RT.requests[ident]['cold']=False
            deck_observe(ident,phase='processing')
            # Messages and Responses consume the real cursor in their
            # adapters. Ordinary LAN Chat Completions keep their original wire.
            if as_sse and not translated and 'return_progress' in (entry.get('liveFields') or ()): meter=ProgressFilter()
            # A model prefilling a long prompt or thinking without streaming sends nothing for minutes after its
            # headers; the keep-alives keep idle-timing clients waiting and let a hung-up client be noticed.
            # The progress filter swallows llama.cpp's prefill chunks, which arrive more often than every 10 s, so
            # with_keepalive never fires during a long prefill; without this the client saw nothing for 5+ minutes,
            # Claude Code timed out and retried, and the hung-up request kept prefilling.
            quiet_since=time.monotonic()
            pace=quiet.pace()
            async for chunk in with_keepalive(response.aiter_bytes(),pace):
                if chunk is None:
                    if frame:=quiet.frame(pace,b': processing\n\n' if as_sse else b' '):
                        yield frame
                        quiet_since=time.monotonic()
                    continue
                deck_observe(ident,chunk=chunk)
                ending.feed(chunk)
                quiet.passed(chunk)
                if meter is None: yield chunk
                else:
                    ready=meter.feed(chunk)
                    if ready:
                        yield ready
                        quiet_since=time.monotonic()
                    elif time.monotonic()-quiet_since>=10:
                        yield b': processing\n\n'
                        quiet_since=time.monotonic()
            if meter is not None:
                ready=meter.flush()
                if ready: yield ready
            if not ending.seen: deck_observe(ident,event={'error':True})
    except TimeoutError:
        deck_observe(ident,event={'error':True})
        msg={'error':{'message':'The request reached its time limit. Partial output is preserved.','code':'execution_expired'}}
        yield ('data: '+json.dumps(msg)+'\n\n').encode() if as_sse else (json.dumps(msg)+'\n').encode()
    except asyncio.CancelledError:
        raise
    except MemoryChoice as choice:
        # Making room is the owner's choice: the client gets the plan the Models picker shows, not a retry.
        deck_observe(ident,event={'error':True})
        words=memory_choice_words(choice.memory_choice)
        frame={'message':words,'code':'unload_required','memoryChoice':choice.memory_choice}
        yield ('data: '+json.dumps({'error':frame})+'\n\n').encode() if as_sse else (json.dumps({'error':words,'code':'unload_required','memoryChoice':choice.memory_choice})+'\n').encode()
    except Conflict as exc:
        # A refusal before the model answered says what to do, as the same refusal does before a stream starts.
        deck_observe(ident,event={'error':True})
        yield ('data: '+json.dumps({'error':{'message':str(exc),'code':'resource_locked'}})+'\n\n').encode() if as_sse else (json.dumps({'error':str(exc),'code':'resource_locked'})+'\n').encode()
    except Exception:
        deck_observe(ident,event={'error':True})
        yield b'data: {"error":{"message":"The model connection ended. Retry shortly.","code":"upstream_unavailable"}}\n\n' if as_sse else b'{"error":"Model connection ended"}\n'
    finally:
        # A client that hangs up has this task cancelled by Starlette, and that cancellation is raised
        # again at every await, so the release runs in its own task and is only waited for here.
        # A client may close immediately at [DONE], while suspended at yield. The marker
        # was already observed, even when HTTP EOF will never be read.
        entry['releasing']=True
        await asyncio.shield(detach(release_stream(ident,model,cold,task,response,ending.seen,release_request)))

async def with_keepalive(chunks,every):
    """Each chunk of an async iterator, and None whenever `every` seconds pass without one."""
    pending=None
    try:
        while True:
            pending=asyncio.ensure_future(anext(chunks))
            while not (await asyncio.wait({pending},timeout=every))[0]: yield None
            try: chunk=pending.result()
            except StopAsyncIteration: return
            yield chunk
    finally:
        if pending is not None and not pending.done(): pending.cancel()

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

async def quarantine(reason,machine=''):
    """Lock what a failed cleanup may have left half done until the owner resumes recovery. With a machine only its lane
    is locked, and that record replaces the cut-off markers, so a later operation elsewhere is not judged by them;
    without one the whole fleet is."""
    if machine:
        lane=lane_of(machine)
        DB.set_setting('quarantine.machines',json.dumps({**quarantined(),lane:reason}))
        DB.set_setting('deck.control-pending','')
        DB.set_setting('deck.residency-pending','')
        name=machine_name(lane)
        DB.audit('cleanup.failed',reason,f'{sentence_start(name)} locked until the owner resumes recovery successfully.')
        alert('quarantine:'+lane,f'Cleanup failed ({reason}) on {name}. Model changes and inference there are locked until the owner resumes recovery; the other machines keep serving.','high')
        return
    DB.set_setting('maintenance','1')
    DB.set_setting('quarantine','1')
    DB.audit('cleanup.failed',reason,'Access locked until the owner resumes recovery successfully.')
    alert('quarantine',f'Cleanup failed ({reason}). Model changes and inference are locked until the owner resumes recovery.','high')

async def resume_recovery():
    """The owner's way out of quarantine: every locked machine, or every machine when the fleet is locked, is unloaded
    and its memory verified before admission reopens."""
    async with RT.lock:
        fleet,machines=DB.setting('quarantine')=='1',list(quarantined())
        if not fleet and not machines:
            DB.set_setting('maintenance','0')  # A state directory from the guard may carry its rental maintenance flag.
            return {'quarantined':False}
        if RT.requests if fleet else any(lane_entries(m) for m in machines):
            raise Conflict('Recovery waits until running requests and model operations finish.')
        if fleet:
            if await unload() is False: raise Conflict('Memory cleanup is still finishing. Recovery remains paused.')
            DB.set_setting('deck.control-pending','')
            DB.set_setting('deck.residency-pending','')
            DB.set_setting('quarantine.machines','{}')
            DB.set_setting('quarantine','0')
            DB.set_setting('maintenance','0')
            DB.audit('recovery.resumed')
            return {'quarantined':False}
        # A locked machine's recovery holds only its own lane, so the other machines keep serving while it unloads.
        held={secrets.token_hex(12):m for m in machines}
        for ident,m in held.items():
            RT.requests[ident]={'model':'','machine':m,'task':None,'deadline':now()+LOAD_TIMEOUT,'cold':False,'deckControl':True}
    # Each machine is tried, so one that is asleep or slow keeps only its own lane paused.
    left={}
    try:
        for m in machines:
            try: freed=await unload_machine(m)
            except Conflict as exc: left[m]=str(exc); continue
            except httpx.HTTPError: left[m]=f'{machine_name(m)} did not finish its unload. Check that its model runtime is running, then retry.'; continue
            if freed is False: left[m]=f'Memory on {machine_name(m)} is still being released. Retry shortly.'; continue
            locked=quarantined()
            locked.pop(m,None)
            DB.set_setting('quarantine.machines',json.dumps(locked))
            DB.audit('recovery.resumed',m)
    finally:
        for ident in held: RT.requests.pop(ident,None)
        async with RT.slots: RT.slots.notify_all()
    if left: raise Conflict('Recovery is still paused on '+'; '.join(f'{machine_name(m)}: {why}' for m,why in left.items()))
    return {'quarantined':False}

async def sweep():
    """One scheduler pass: request deadlines, then Model Deck's background work."""
    t=now()
    for v in list(RT.requests.values()):
        if v['deadline']<=t and v.get('task') and not v.get('cancelRequested'):
            v['cancelRequested']=True
            v['task'].cancel()
    try: await deck_runtime().tick()
    except Exception: log.warning('Model Deck background work will retry.')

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
    if len(API_KEY)<32: raise RuntimeError('Set MODEL_DECK_API_KEY to a random value of at least 32 characters before starting.')
    cipher()
    # Admission already bounds the generations; a small pool here made state and control wait behind them.
    RT.http=httpx.AsyncClient(limits=httpx.Limits(max_connections=None,max_keepalive_connections=30),trust_env=False)
    RT.relay_http=httpx.AsyncClient(limits=httpx.Limits(max_connections=RELAYS),trust_env=False)
    deck=deck_runtime()
    # Resident models outlive a restart: nothing is unloaded unless a control or residency operation was cut short, and
    # then only on the machine it was changing. Without resident models every restart unloads the fleet.
    cut_off=cut_off_operation() if deck.resident_models else ('','unload','')
    unloaded=None
    if DB.setting('booted')=='1' and cut_off:
        # llama-swap and Ollama start in parallel with the server; wait for
        # them briefly instead of quarantining on the first refused connection.
        for attempt in range(BOOT_UNLOAD_ATTEMPTS):
            try:
                unloaded=await recover_cut_off(*cut_off)
                break
            except Exception:
                if attempt==BOOT_UNLOAD_ATTEMPTS-1:
                    alert('boot.recovery-failed',f'The model services did not answer after {BOOT_UNLOAD_ATTEMPTS} attempts; the server quarantined itself.','high')
                    await quarantine('restart',cut_off[0])
                else: await asyncio.sleep(BOOT_UNLOAD_DELAY)
    DB.set_setting('booted','1')
    # Restart recovery above unloads uncertain controls before admission.
    if DB.setting('quarantine')!='1':
        DB.set_setting('deck.control-pending','')
        DB.set_setting('deck.residency-pending','')
    if not deck.resident_models or unloaded=='': started='.'
    elif unloaded: started=f' and kept the resident models on every machine but {machine_name(unloaded)}, where an operation was cut short.'
    else: started=' and kept the resident models.'
    alert('server.start','Server started'+started,'low')
    task=asyncio.create_task(tick())
    yield
    # serve() gets here once every listener has finished its requests. The alert travels while the rest stops.
    stopping=alert('server.stop','Server stopping.','low')
    await deck.close()
    task.cancel()
    with contextlib.suppress(BaseException): await task
    if RT.events_task and not RT.events_task.done(): RT.events_task.cancel()
    # Reads of other machines in flight (a stopped llama-swap, a sleeping helper) are dropped, not waited for.
    probes=[e['task'] for e in [*RT.standalone.values(),{'task':RT.machines_task}] if e.get('task') and not e['task'].done()]
    for probe in probes: probe.cancel()
    await asyncio.gather(fleetview.close(RT.views),*probes,return_exceptions=True)
    if stopping:
        with contextlib.suppress(BaseException): await asyncio.wait_for(stopping,STOP_ALERT_SECONDS)
    await RT.http.aclose()
    await RT.relay_http.aclose()

app=FastAPI(lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)

def listener(request):
    """Which listener a request arrived on, from the port the launcher bound; never from a client header."""
    port=request.scope['server'][1]
    if port==SETTINGS['api']['port']: return 'api'
    ollama=SETTINGS['ollamaGateway']
    if OLLAMA and ollama and port==ollama['port']: return 'ollama'
    return 'gateway'

def foreign_form(request):
    """A POST another website can make a visitor's browser send without asking this gateway first. Anything declared as
    JSON makes the browser ask, and the gateway never agrees."""
    return (request.method=='POST' and request.headers.get('sec-fetch-site','none') not in ('same-origin','none')
            and not request.headers.get('content-type','').startswith('application/json'))

def same_origin(request):
    """Whether a model control on the keyless gateway may run. A script sends no Origin. A browser page must be one
    this gateway served, under an address or a local name: a page elsewhere on the LAN could otherwise post a form that
    unloads every model, and a DNS name its own site controls could be pointed at the gateway to pose as it."""
    # An image or link on another site, or on another port of this host (same-site), sends no Origin. A browser marks
    # its own pages same-origin and an address typed in none; the app and scripts send no such header.
    if request.headers.get('sec-fetch-site','none') not in ('same-origin','none'): return False
    origin=request.headers.get('origin')
    if origin is None: return True
    host=request.headers.get('host','')
    if origin!=f'{request.url.scheme}://{host}': return False
    name=urllib.parse.urlsplit('//'+host).hostname or ''
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return name=='localhost' or '.' not in name or name.endswith('.local') or name==urllib.parse.urlsplit(SETTINGS['publicApiBase']).hostname

def job_file(request):
    """The owner sending one file of a job. It is streamed to the disk, so it may be larger than what is held in memory."""
    return listener(request)=='api' and request.method=='PUT' and re.match(r'/bridge/(model-deck|ownlight)/jobs/[a-f0-9]{24}/files/.',request.url.path)

def ephemeral_chat(request):
    """An opt-out of capture on exactly the supported LAN chat endpoint."""
    return (listener(request)=='gateway' and request.method=='POST' and request.url.path=='/v1/chat/completions'
            and 'ephemeral' in (request.headers.get('x-model-deck-chat'),request.headers.get('x-ownlight-chat')))

@app.middleware('http')
async def perimeter(request,call_next):
    # Traces count first token from admission; this records the time spent before it (the body, the model check, admission).
    request.scope['model-deck.receivedAt']=time.time()
    if listener(request)=='api':
        token=request.headers.get('authorization','').removeprefix('Bearer ')
        if not API_KEY or not hmac.compare_digest(token.encode(),API_KEY.encode()): return error('Authentication required.',401,'unauthorized')
        if not request.url.path.startswith(names.BRIDGES): return error('Not found.',404,'not_found')
    elif request.url.path.startswith('/bridge/'): return error('Not found.',404,'not_found')
    # httpx resolves dot segments before it sends a request on, so /ui/..%2funload would pass the checks below as a page
    # and reach llama-swap as /unload.
    elif {'.','..'} & set(urllib.parse.unquote(request.url.path).split('/')): return error('Not found.',404,'not_found')
    elif foreign_form(request): return error('Requests from another website are refused. Send JSON from an app or a script on your network.',403,'cross_origin')
    length=request.headers.get('content-length','0')
    try:
        if int(length)>MAX_BODY and not job_file(request): return error(f'Request exceeds {MAX_BODY >> 20} MB.',413,'request_too_large')
    except ValueError: return error('Invalid content length.',400,'invalid_request')
    try:
        response=await call_next(request)
        # A request that reached a model has its own row, which says how it ended.
        if response.status_code>=400 and request.method=='POST' and not request.scope.get('model-deck.recorded') and not ephemeral_chat(request) and request.url.path.rstrip('/').endswith(('chat/completions','v1/completions','v1/responses','v1/messages','api/chat','api/generate')):
            with contextlib.suppress(Exception): deck_runtime().trace_rejected(response.status_code)
        return response
    except Conflict as exc: return conflict_response(exc)
    except StateError as exc:
        log.error('%s %s: %s',request.method,request.url.path,exc)
        # The owner is told which file to restore; a LAN client learns nothing about the state directory.
        if listener(request)=='api': return error(str(exc),503,'state_unavailable')
        return error('The machine connection is unavailable. Retry shortly.',503,'fleet_unavailable')
    except Exception:
        # Method and path only: the body, query string, and headers are never logged.
        log.exception('Unhandled error serving %s %s',request.method,request.url.path)
        return error('The machine connection is unavailable. Retry shortly.',503,'fleet_unavailable')

class StalledClient(Exception):
    """A client stopped reading its response."""

class BoundedWrites:
    """Outside the perimeter: a response write that waits WRITE_WAIT seconds ends the request. Ending it cancels the
    relay, which releases the request's slot and closes its upstream stream."""
    def __init__(self,app): self.app=app
    async def __call__(self,scope,receive,send):
        if scope['type']!='http': return await self.app(scope,receive,send)
        async def bounded(message):
            try:
                async with asyncio.timeout(WRITE_WAIT): await send(message)
            except TimeoutError: raise StalledClient() from None
        try: await self.app(scope,receive,bounded)
        except StalledClient: log.warning('A client stopped reading %s for %ss; its request was ended.',scope['path'],WRITE_WAIT)

app.add_middleware(BoundedWrites)

class Relay(StreamingResponse):
    """A relayed model stream, closed however its response ends: Starlette leaves a body iterator suspended when a
    write is cancelled, and that relay would keep its slot and its upstream stream. A client that leaves before the
    first model byte ends it before stream_upstream has started, so the admission is released here as well."""
    def __init__(self,content,ident,**options):
        super().__init__(content,headers=names.request_headers(ident),**options)
        self.ident=ident
    async def __call__(self,scope,receive,send):
        try: await super().__call__(scope,receive,send)
        finally:
            try: await self.body_iterator.aclose()
            finally:
                # A release under way ends the request itself, once the model it was loading is unloaded.
                entry=RT.requests.get(self.ident)
                if entry and not entry.get('releasing'): await asyncio.shield(finish_request(self.ident))

@app.exception_handler(Conflict)
async def conflict_handler(request,exc): return conflict_response(exc)

def memory_choice_words(plan):
    """A memory choice for a client that cannot ask it: what to unload, and where."""
    names=[m.get('name') or m.get('id') for m in plan.get('models',[])]
    which=(', '.join(names[:-1])+' or '+names[-1]) if len(names)>1 else (names[0] if names else 'another model')
    return (f"There isn't enough free memory to load {plan.get('name') or plan.get('model')}. "
            f"Unload {which} in Ownlight's Local tab, then send again.")

def conflict_response(exc):
    if isinstance(exc, MemoryChoice):
        return JSONResponse({'error': {'message': str(exc), 'code': 'unload_required', 'memoryChoice': exc.memory_choice}}, status_code=409)
    if isinstance(exc, WouldUnload):
        return JSONResponse({'error': {'message': str(exc), 'type': 'resource_locked', 'code': 'resource_locked', 'unloads': exc.unloads}}, status_code=409)
    return error(str(exc),exc.status)

async def raw_body(request):
    result=bytearray()
    async for chunk in request.stream():
        result.extend(chunk)
        if len(result)>MAX_BODY: raise Conflict(f'Request exceeds {MAX_BODY >> 20} MB.')
    return bytes(result)

async def body(request,optional=False):
    result=await raw_body(request)
    if optional and not result: return {}
    try: return json.loads(result)
    except ValueError: raise Unreadable('Send valid JSON.') from None

@app.api_route('/bridge/model-deck/{path:path}',methods=['GET','POST','PUT','DELETE'])
@app.api_route('/bridge/ownlight/{path:path}',methods=['GET','POST','PUT','DELETE'])
async def model_deck_route(request:Request,path:str):
    deck=deck_runtime()
    unregistered=deck.unregistered_rows()
    # Removing a profile or a copy forgets rows on a machine that left the registry, so these stay open while paused.
    cleanup=(request.method=='DELETE' and re.fullmatch(r'(downloads|artifacts)/[a-f0-9]{24}',path)) or (request.method=='POST' and path=='models/remove-profile')
    if unregistered and not cleanup:
        named=[f"{row['kind']} {row['id']} on {', '.join(row['machines'])}" for row in unregistered]
        rows='; '.join(named[:10])+(f'; and {len(named)-10} more' if len(named)>10 else '')
        message=(f'Model Deck is paused: {rows} name machines missing from the machine registry. Add those machines back to the configuration file and restart the server. '
                 'A machine that is gone for good can have its profiles and copies removed without answering; Model Deck resumes once no row names it.')
        return JSONResponse({'error':{'message':message,'type':'machine_registry_mismatch','code':'machine_registry_mismatch','rows':unregistered}},status_code=503)
    return plain_json(await deck.route(request,path))

def plain_json(result):
    """Owner reads are plain JSON, encoded in one json.dumps. FastAPI's own encoder walks every value in Python first,
    which cost more than building the fleet state itself; it still takes anything json.dumps cannot."""
    if not isinstance(result,(dict,list)): return result
    try: return JSONResponse(result)
    except TypeError: return JSONResponse(jsonable_encoder(result))

INFERENCE=('v1/chat/completions','v1/completions','v1/messages','api/v1/chat','api/chat','api/generate','api/embeddings','api/embed')
CLI=Path(__file__).with_name('cli.py')

async def responses_turn(request):
    """Codex's Responses API, served as a chat completion with the same admission and traces as any LAN request."""
    payload=responses.decode(await raw_body(request),request.headers.get('content-encoding',''),MAX_BODY)
    match=await require_model(payload['model'])
    model=match['id']
    deck=deck_runtime()
    caps=deck.capabilities(model)
    chat,tools=responses.chat_request(payload,min(32768,max(1,match.get('context',32768)-1)),caps['effortLevels'],caps['thinking'])
    fit_images(chat['messages'],caps.get('vision'))
    base=swap_base(model)
    chat=deck.personal_defaults(model,chat)
    chat,live=deck.live_fields(model,chat)
    try: ident,deadline=await admit_lan(request,model,'llama','codex')
    except ClientHungUp: return error('The client hung up while waiting for a sequence.',499,'client_hung_up')
    if live: RT.requests[ident]['liveFields']=live
    stream=responses.Stream(model,tools,responses.compacting(payload))
    async def events():
        yield stream.start()
        async with contextlib.aclosing(stream_upstream('/v1/chat/completions',chat,base,ident,deadline,translated=True)) as relay:
            async for chunk in relay:
                for event in stream.feed(chunk): yield event
                if stream.failure:
                    deck_observe(ident,event={'error':True})
                    break
        for event in stream.close(): yield event
    return Relay(events(),ident,media_type='text/event-stream')

def anthropic_error(message,status=400,etype='invalid_request_error'):
    return JSONResponse({'type':'error','error':{'type':etype,'message':message}},status_code=status)

async def messages_turn(request):
    """Claude Code's Anthropic Messages API, served as a chat completion with the same admission and traces as any LAN client."""
    try:
        payload=anthropic.decode(await raw_body(request),MAX_BODY)
        match=await require_model(payload['model'])
        model=match['id']
        deck=deck_runtime()
        caps=deck.capabilities(model)
        chat=anthropic.chat_request(payload,max(1,match.get('context',32768)-1),caps['effortLevels'],caps.get('vision'),caps.get('maxImages'))
        base=swap_base(model)
        chat=deck.personal_defaults(model,chat)
        chat,live=deck.live_fields(model,chat)
    except Conflict as exc:
        return anthropic_error(str(exc))
    try:
        try: ident,deadline=await admit_lan(request,model,'llama','claude-code')
        except ClientHungUp: return error('The client hung up while waiting for a sequence.',499,'client_hung_up')
        if live: RT.requests[ident]['liveFields']=live
        if chat.get('stream'):
            stream=anthropic.Stream(model)
            async def events():
                yield stream.start()
                async with contextlib.aclosing(stream_upstream('/v1/chat/completions',chat,base,ident,deadline,translated=True)) as relay:
                    async for chunk in relay:
                        for event in stream.feed(chunk): yield event
                        if stream.failure:
                            deck_observe(ident,event={'error':True})
                            break
                for event in stream.close(): yield event
            return Relay(events(),ident,media_type='text/event-stream')
        # Without a stream nothing else releases the admission, so the trace and the lane's count end here.
        completed=False
        try:
            async with asyncio.timeout(max(1,deadline-time.time())):
                # Residency makes room or loads first, as on the other request paths.
                if deck.resident_models:
                    await deck.ensure_resident(model,deadline,ident)
                    RT.requests[ident]['cold']=False
                deck_observe(ident,request_info=('/v1/chat/completions',chat,base))
                while True:
                    try: r=await unless_hung_up(request,RT.http.post(base+'/v1/chat/completions',json=chat,timeout=LOAD_TIMEOUT+3600))
                    except ClientHungUp: return error('The client hung up before the answer was ready.',499,'client_hung_up')
                    deck_observe(ident,http_status=r.status_code)
                    if r.status_code<400: break
                    msg=rejection(r.status_code,r.content)
                    if again:=responses.amended(chat,r.status_code,msg):
                        chat=again
                        continue
                    deck_observe(ident,event={'error':True})
                    return anthropic_error(anthropic.refused({'message':msg,'status':r.status_code}),r.status_code,'api_error')
                completion=r.json()
                deck_observe(ident,event=completion)
                try: message=anthropic.message_response(completion,model)
                except anthropic.Incomplete as exc:
                    deck_observe(ident,event={'error':True})
                    return anthropic_error(str(exc),502,'api_error')
                completed=True
                return JSONResponse(message)
        except Exception:
            deck_observe(ident,event={'error':True})
            raise
        finally:
            await finish_request(ident,completed)
    except MemoryChoice as choice:
        words=memory_choice_words(choice.memory_choice)
        return JSONResponse({'type':'error','error':{'type':'unload_required','message':words,'memoryChoice':choice.memory_choice}},status_code=409)
    except Conflict as exc:
        # Past the request's own checks a Conflict is the gateway's state (a busy, loading or recovering machine).
        # Claude Code retries a 409 and ends the turn on a 400.
        return anthropic_error(str(exc),409,'resource_locked')

async def messages_count(request):
    """Anthropic token counting: exact when the runtime tokenizes, an estimate when it does not."""
    try:
        payload=await body(request)
        if not isinstance(payload,dict) or not isinstance(payload.get("model"),str): raise Conflict("A Messages request needs a model.")
        match=await require_model(payload["model"])
        model=match["id"]
        deck=deck_runtime()
        caps=deck.capabilities(model)
        # A count names no max_tokens, which only a turn needs.
        chat=anthropic.chat_request({**payload,"max_tokens":1},max(1,match.get("context",32768)-1),caps["effortLevels"],caps.get("vision"),caps.get("maxImages"))
        base=swap_base(model)
        count=None
        with contextlib.suppress(Exception):
            r=await RT.http.post(base+"/tokenize",json={"model":model,"messages":chat["messages"]},timeout=30)
            if r.status_code==200:
                data=r.json()
                tokens=data.get("tokens") if isinstance(data,dict) else None
                if isinstance(tokens,list): count=len(tokens)
        if count is None: count=anthropic.estimated_tokens(chat)
        return JSONResponse({"input_tokens":count})
    except Conflict as exc:
        return anthropic_error(str(exc))

async def launch_models():
    """What `model-deck launch` needs to set up an app for each model. Served on the keyless LAN gateway."""
    deck=deck_runtime()
    rates=await asyncio.to_thread(deck.db.average_rates)
    rows=[]
    for m in await catalog():
        caps=deck.capabilities(m['id'])
        if caps.get('speech'): continue  # Agent apps chat; a speech model has nothing to offer them.
        managed=deck.db.get('profiles',m['id'])
        row={'id':m['id'],'name':managed.get('name',m['name']) if managed else m['name'],'machine':m.get('machine','head'),
             'machineName':FLEET.place(m),'machines':deck.machine_ids(m),'memoryGiB':deck.listed_requirement(m['id']),
             'status':m['status'],'context':m.get('context'),'defaults':deck.defaults(m['id']),
             'capabilities':{k:caps.get(k) for k in ('effortLevels','thinking','thinkingKey','reasoningFormat','tools','vision')}}
        row.update({k:m.get(k) for k in ('typicalLoadSeconds','addedAt','addedFrom','lastLoadedAt','recentLoads')})
        row.update(rates.get(m['id'],{}))
        # A controlled load may fail before the backend ever reports loading.
        # Publish that outcome so polling clients need neither guess nor retry.
        latest=next((op for op in reversed(list(deck.operations.values()))
                     if op.get('model')==m['id'] or (op.get('kind')=='unload' and not op.get('model'))),None)
        if latest and latest.get('kind')=='load':
            if latest['status']=='running': row['status']='loading'
            # A request may have loaded the model since, which is no operation.
            elif latest['status'] in ('failed','cancelled') and m['status']=='unloaded' and (m.get('lastLoadedAt') or 0)<latest['startedAt']:
                row.update(status='failed',error=latest.get('error') or 'The model load stopped. Nothing was retried.')
        rows.append(row)
    return rows

@app.head('/')
async def heartbeat(request:Request):
    """The ollama program asks for this before every command and goes no further when it is refused."""
    return await gateway('',request) if listener(request)=='ollama' else error('Not found.',404,'not_found')

@app.api_route('/{path:path}',methods=['GET','POST','DELETE','PUT','PATCH'])
async def gateway(path:str,request:Request):
    ollama=listener(request)=='ollama'
    base=OLLAMA if ollama else LLAMA
    safe_reads={'health','running','v1/models','api/tags','api/ps','api/version','api/v1/models'}
    if ollama and not path and request.method in ('GET','HEAD'): # "Ollama is running", as text.
        r=await RT.http.get(base+'/',timeout=10)
        return Response(r.content,status_code=r.status_code,media_type=r.headers.get('content-type','text/plain'))
    if not ollama and request.method=='GET' and path=='running' and FLEET.standalone:
        return JSONResponse({'running':await running_entries(listing=True)})
    if not ollama and request.method=='GET' and path=='v1/models':
        # Keep llama-swap's live status and wire format, with the same profile eligibility as require_model.
        head=await head_json('/v1/models',{'object':'list'})
        rows=list(head.get('data',[]))+await standalone_json('/v1/models','data')
        profiles=qualified_profiles()
        return JSONResponse({**head,'data':[m for m in rows if m.get('id') in profiles]})
    if request.method=='GET' and path in safe_reads:
        r=await RT.http.get(base+'/'+path,timeout=10)
        return Response(r.content,status_code=r.status_code,media_type=r.headers.get('content-type','application/json'))
    if ollama and request.method=='POST' and path=='api/show':
        r=await RT.http.post(base+'/'+path,json=await body(request),timeout=10)
        return Response(r.content,status_code=r.status_code,media_type=r.headers.get('content-type','application/json'))
    if request.method=='GET' and not ollama and path=='api/events':
        busy='Too many live llama-swap event streams are open. Close another llama-swap tab and retry.'
        if len(RT.relays)>=RELAYS: return error(busy,503,'too_many_streams')
        try: upstream=await RT.relay_http.send(RT.relay_http.build_request('GET',base+'/'+path,timeout=httpx.Timeout(None,pool=5)),stream=True)
        except httpx.PoolTimeout: return error(busy,503,'too_many_streams')
        RT.relays.add(upstream)
        async def events():
            try:
                if RT.stopping: return
                async for chunk in upstream.aiter_bytes(): yield chunk
            except (httpx.HTTPError,httpx.StreamError): pass  # llama-swap ended it or the server is stopping; the browser reconnects.
            finally:
                RT.relays.discard(upstream)
                await upstream.aclose()
        return StreamingResponse(events(),status_code=upstream.status_code,media_type='text/event-stream')
    if not ollama and request.method=='GET' and path in names.CLI:
        source=CLI.read_text().replace('__MODEL_DECK_SERVER__',SETTINGS['publicApiBase'].removesuffix('/v1'),1)
        return Response(source,media_type='text/x-python; charset=utf-8')
    if not ollama and request.method=='GET' and path in names.MACHINES: return JSONResponse({'machines':await machine_rows()})
    if not ollama and request.method=='GET' and path in names.MODELS:
        models,machines=await asyncio.gather(launch_models(),machine_rows())
        return JSONResponse({'models':models, 'machines':machines, 'features':{
            'ephemeralChat':deck_runtime().resident_models, 'loadUnloadChoice':deck_runtime().resident_models, 'machineReadings':True}})
    DB.assert_operator()
    ephemeral=ephemeral_chat(request)
    if ephemeral and not deck_runtime().resident_models:
        raise Conflict('Private desktop chat requires resident model support on the gateway. Enable it before sending a message.')
    if not ollama and request.method=='POST' and path=='v1/responses': return await responses_turn(request)
    if not ollama and request.method=='POST' and path=='v1/messages': return await messages_turn(request)
    if not ollama and request.method=='POST' and path=='v1/messages/count_tokens': return await messages_count(request)
    if not ollama and request.method=='POST' and path=='v1/audio/speech': return await deck_runtime().voice.gateway(request)
    if request.method=='POST' and path in INFERENCE:
        data=await body(request)
        if not isinstance(data,dict): raise Unreadable('Send a JSON object with a model and its input.')
        model=data.get('model','')
        if ollama:
            installed={m['name'] for m in (await fetch_json(OLLAMA,'/api/tags')).get('models',[])}
            # A name without a tag is the one tagged latest, as Ollama reads it. Ollama gets the name as it was typed.
            if model not in installed: model=f'{model}:latest'
            if model not in installed: raise Conflict('Choose an installed Ollama model.')
        else:
            await require_model(model)
            base=swap_base(model)
        live=()
        if not ollama and path=='v1/chat/completions':
            deck=deck_runtime()
            fit_images(data.get('messages'),deck.capabilities(model).get('vision'))
            data=deck.personal_defaults(model,data)
            data,live=deck.live_fields(model,data)
        # Opting out of capture does not grant any admission or control privilege.
        # Advertise this capability so a desktop never assumes an older gateway
        # that ignores the header will keep its conversation private.
        try:
            # The header is not proof of the desktop: any LAN client can send it, so its usage is the API's.
            if ephemeral: ident,deadline=await admit_lan(request,model,'llama','api',ephemeral=True)
            else: ident,deadline=await admit_lan(request,model,'ollama' if ollama else 'llama')
        except ClientHungUp: return error('The client hung up while waiting for a sequence.',499,'client_hung_up')
        # A client that asks for these progress frames gets them: the
        # desktop's private chat, and Ownlight's metering in front of an
        # agent. Every other stream stays as it is. The gateway already
        # requested progress on engines which support it.
        if names.header(request,'progress')=='1':
            live=tuple(field for field in live if field!='return_progress')
            RT.requests[ident]['progress']=True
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
                    try: r=await unless_hung_up(request,RT.http.post(base+'/'+path,json=data,timeout=LOAD_TIMEOUT+3600))
                    except ClientHungUp: return error('The client hung up before the answer was ready.',499,'client_hung_up')
                    deck_observe(ident,http_status=r.status_code)
                    if r.status_code>=400:
                        deck_observe(ident,event={'error':True})
                        return error(rejection(r.status_code,r.content,ollama),r.status_code,'backend_error')
                    with contextlib.suppress(Exception): deck_observe(ident,event=r.json())
                    completed=True
                    return Response(r.content,status_code=r.status_code,media_type='application/json')
            except Exception:
                deck_observe(ident,event={'error':True})
                raise
            finally:
                await finish_request(ident,completed)
        return Relay(stream_upstream('/'+path,data,base,ident,deadline,sse),ident,media_type='text/event-stream' if sse else 'application/x-ndjson')
    # llama-swap unloads every model on GET /unload, so its control paths are control whatever the method.
    control=request.method!='GET' or path=='unload' or path.startswith('api/models/')
    if control and not same_origin(request):
        return error('Model control from a page on another site is refused. Use the Ownlight app or a script on your network.',403,'cross_origin')
    deck=deck_runtime()
    if not ollama and deck.resident_models and request.method=='POST' and path.startswith('api/models/load/'):
        data=await body(request,optional=True)
        if not isinstance(data,dict): raise Conflict('Send a JSON object for a model load.')
        control={'model':path.removeprefix('api/models/load/')}
        if 'unloadChoice' in data: control['unloadChoice']=data['unloadChoice']
        return JSONResponse(await deck.start_control('load',control),status_code=202)
    # Read before the lock: admission waits on it, so a slow client's body must never be read while it is held.
    payload=await raw_body(request)
    if ollama or not (path.startswith(('ui','api/','assets/')) or path in ('','unload')) or path.startswith('api/captures'):
        # Captures hold recent request and reply bodies.
        return error('This operation is not available through the gateway.',404,'not_found')
    async def forward():
        r=await RT.http.request(request.method,base+'/'+path,params=request.query_params,content=payload,headers={'content-type':request.headers.get('content-type','application/json')},timeout=LOAD_TIMEOUT)
        return Response(r.content,status_code=r.status_code,headers={k:v for k,v in r.headers.items() if k.lower() in ('content-type','cache-control','location')})
    # llama-swap's own page stays open while the head recovers, and never holds up admission.
    if not control: return await forward()
    async with RT.lock:
        assert_lane('head')  # Every passthrough reaches the head's llama-swap.
        if RT.requests: raise Conflict('A request is running. Model changes are locked.')
        if path.startswith('api/models/load/'):
            await require_model(path.removeprefix('api/models/load/'))
            await clear_other_domain('llama')
        return await forward()

def end_relays():
    """At a stop, the llama-swap event streams relayed to LAN browsers end at once: they never end on their own, and
    a browser reconnects to the next server."""
    RT.stopping=True
    for upstream in list(RT.relays): detach(upstream.aclose())

def stay_in_memory():
    """Keeps this process's pages in memory (Linux). A big model's load pushed them out, and the server stood still for
    up to 12 s while it read them back from the disk the model came from. Only where the service may lock as much as
    it likes: at a limit, new memory would be refused instead."""
    if not sys.platform.startswith('linux'): return
    import ctypes, resource
    if resource.getrlimit(resource.RLIMIT_MEMLOCK)[0]!=resource.RLIM_INFINITY: return
    current,future,onfault=1,2,4
    if ctypes.CDLL(None,use_errno=True).mlockall(current|future|onfault): log.warning('This server could not be kept in memory: %s',os.strerror(ctypes.get_errno()))

async def serve():
    """The owner API and the gateways until SIGTERM or SIGINT. A stop closes every listener at once and each finishes
    the requests it is serving; the application shuts down after the last of them, then the process ends as the
    signal asks."""
    import uvicorn
    stay_in_memory()
    class Listener(uvicorn.Server):
        # uvicorn catches the signal per server, and each server passes it on only once it has drained, so the
        # listeners used to close one after another. serve() takes the signals for all of them instead.
        @contextlib.contextmanager
        def capture_signals(self): yield
    listeners=[SETTINGS['api'],SETTINGS['gateway'],*([SETTINGS['ollamaGateway']] if OLLAMA and SETTINGS['ollamaGateway'] else [])]
    servers=[Listener(uvicorn.Config(app,host=l['host'],port=l['port'],log_level='warning',access_log=False,lifespan='off')) for l in listeners]
    loop=asyncio.get_running_loop()
    caught=[]
    def stop(sig,frame):
        caught.append(sig)
        for server in servers:
            if server.should_exit and sig==signal.SIGINT: server.force_exit=True  # A second Ctrl-C stops waiting for requests.
            server.should_exit=True
        loop.call_soon_threadsafe(end_relays)
    previous={sig:signal.signal(sig,stop) for sig in (signal.SIGINT,signal.SIGTERM)}
    try:
        async with lifespan(app):
            await asyncio.gather(*(server.serve() for server in servers))
    finally:
        for sig,handler in previous.items(): signal.signal(sig,handler)
    # As uvicorn does; the process ends without waiting on executor threads such as a stuck DNS lookup.
    for sig in reversed(caught): signal.raise_signal(sig)
