"""Personal model defaults and explicit per-request reasoning translation."""
import time
from .store import Conflict
from .capabilities import artifact_capabilities
from .responses import nearest_effort
from . import recipes

PARAMETERS = ('temperature', 'max_tokens', 'top_p', 'seed', 'reasoning_effort', 'thinking')


class ModelSettings:
    def source_model(self, model):
        """Pinned personal variants inherit their qualified model's wire format."""
        row = self.db.get('profiles', model) or self.s.PROFILES.get(model, {})
        return row.get('sourceModel') or model

    def capabilities(self, model):
        row = self.db.get('profiles', model)
        source = self.source_model(model)
        profile = row['profile'] if row else self.s.PROFILES.get(model, {})
        if row and row.get('artifactId'):
            artifact = self.db.get('artifacts', row['artifactId'])
            key = (artifact['id'], artifact.get('revision')) if artifact else None
            if key not in self.metadata_cache:
                self.metadata_cache[key] = artifact_capabilities(self.metadata_root(artifact), artifact) if artifact else {'effortLevels': [], 'thinking': False, 'contextMax': 262144}
            caps = dict(self.metadata_cache[key])
        else:
            entry = self.s.CATALOG.get(source, {})
            caps = {'effortLevels': list(entry.get('effortLevels', [])), 'thinking': entry.get('thinking', False),
                    'contextMax': self.s.PROFILES.get(source, profile).get('context', 262144),
                    'tools': entry.get('tools', False), 'vision': entry.get('vision', False), 'speech': entry.get('speech', False)}
            # A hand-wired profile has no artifact or catalog entry to say what its model can do, so its row says it, vision
            # also where the rows made here say it.
            if row and row.get('vision') is True: caps['vision'] = True
            if row and isinstance(row.get('capabilities'), dict):
                caps.update({k: v for k, v in row['capabilities'].items() if k in ('tools', 'vision', 'thinking', 'effortLevels')})
        if row and row.get('artifactId') and row.get('engine') == 'vllm':
            caps['tools'] = bool(caps.get('tools') and row.get('toolParser') == caps.get('toolParser'))
        editable = bool(row) or bool(self.s.CATALOG.get(source, {}).get('contextEditable'))
        caps['parallelEditable'] = bool(row) and not row.get('runtimeRecipe')
        if row and row.get('engine') == 'ninfer':
            caps['vision'] = row['ninfer']['vision']
            caps['parallelMax'] = 8
        caps['imagesEditable'] = bool(row) and not row.get('runtimeRecipe') and row.get('engine') == 'vllm' and bool(caps.get('vision'))
        # A pinned runtime's limit belongs to its launcher, not to a profile row
        # that may predate the setting.
        recipe = recipes.RECIPES.get(row.get('runtimeRecipe')) if row else None
        # A limit of 0 says no more than none: whether the model reads images at all is `vision`.
        caps['maxImages'] = (recipe['maxImages'] if recipe else row.get('maxImages') or 4) if row else None
        caps.update(reasoningFormat='top-level' if self.top_level_reasoning(model) else 'template', thinkingKey=self.thinking_key(source), contextEditable=editable, contextMode='update' if row else 'clone',
            contextNote=('Changing context unloads the model and keeps its model ID.' if row else
                         'Creates a separate personal profile. The qualified profile keeps its original window.' if editable else
                         'This profile uses a qualified custom launcher with a fixed context window.'))
        return caps

    def defaults(self, model, profiles=None):
        """profiles: self.profiles(), when the caller already read it for many models."""
        profile = (self.profiles() if profiles is None else profiles).get(model) or self.s.PROFILES.get(model, {})
        context = profile.get('context', 16384)
        row = self.db.get('settings', 'model:' + model) or {}
        defaults = {'temperature': .7, 'top_p': 1, 'max_tokens': min(4096, max(128, context // 4)), **row.get('parameters', {})}
        defaults['max_tokens'] = min(defaults['max_tokens'], context - 1)
        return defaults

    def validate_parameters(self, model, data):
        if not isinstance(data, dict) or set(data) - set(PARAMETERS): raise Conflict('Use supported generation settings.')
        standard = {k: data[k] for k in ('temperature', 'max_tokens', 'top_p', 'seed') if k in data}
        payload = self.s.validate_payload({'model': model, 'messages': [{'role': 'user', 'content': 'settings validation'}], **standard})
        result = {k: payload[k] for k in standard if k in payload}
        if 'max_tokens' in result:
            profile = self.profiles().get(model) or self.s.PROFILES.get(model, {})
            if result['max_tokens'] >= profile.get('context', 262144): raise Conflict('Maximum output must be smaller than the model’s context window.')
        caps = self.capabilities(model)
        if data.get('reasoning_effort') is not None:
            if data['reasoning_effort'] not in caps['effortLevels']: raise Conflict('This model does not support that reasoning effort.')
            result['reasoning_effort'] = data['reasoning_effort']
        if data.get('thinking') is not None:
            if type(data['thinking']) is not bool or not caps['thinking']: raise Conflict('This model does not support that thinking setting.')
            result['thinking'] = data['thinking']
        return result

    async def save_model_settings(self, model, data):
        await self.s.require_model(model)
        parameters = self.validate_parameters(model, data)
        async with self.s.RT.lock:
            self.s.DB.assert_operator()
            if self.s.RT.requests or self.s.RT.load:
                raise Conflict('A request or model operation is already running.')
            self.db.put('settings', 'model:' + model, {'parameters': parameters, 'updatedAt': time.time()})
        return {'model': model, 'parameters': self.defaults(model)}

    def thinking_key(self, source):
        """The chat template argument a qualified model reads its thinking switch from."""
        return self.s.CATALOG.get(source, {}).get('thinkingKey', 'enable_thinking')

    def top_level_reasoning(self, model):
        """Runtimes that take thinking and effort as request fields rather than template arguments."""
        row = self.db.get('profiles', model)
        if row:
            return row.get('engine') in ('mlx', 'ninfer')
        return self.s.CATALOG.get(model, {}).get('reasoning') == 'top-level'

    def reasoning_payload(self, model, parameters):
        row = self.db.get('profiles', model)
        source = self.source_model(model)
        effort, thinking = parameters.get('reasoning_effort'), parameters.get('thinking')
        result = {}
        if self.top_level_reasoning(model):
            if effort is not None: result['reasoning_effort'] = effort
            if thinking is not None: result['enable_thinking'] = thinking
            return result
        kwargs = {}
        if effort is not None: kwargs['reasoning_effort'] = effort
        if thinking is not None: kwargs[self.thinking_key(source)] = thinking
        return {'chat_template_kwargs': kwargs} if kwargs else {}

    def live_fields(self, model, data):
        """Ask the runtime for live measurements on a streamed personal request. Returns the payload and the added keys;
        a client that asked for them itself keeps its own fields."""
        if not isinstance(data, dict) or not data.get('stream'): return data, ()
        engine = self.engine(model)
        if engine not in ('llama.cpp', 'ninfer', 'vllm', 'mlx', 'tensorfold'): return data, ()
        # Every runtime is asked for prompt progress. One without it ignores the field, so a new
        # runtime that reports progress is measured without being listed anywhere.
        if engine in ('llama.cpp', 'ninfer'):
            wanted = {'return_progress': True, 'timings_per_token': True}
            return {**data, **wanted}, tuple(k for k in wanted if not data.get(k))
        options = data.get('stream_options') if isinstance(data.get('stream_options'), dict) else {}
        usage = 'continuous_usage_stats' if engine == 'vllm' else 'include_usage'
        added = () if data.get('return_progress') else ('return_progress',)
        if not options.get(usage): added += (usage,)
        return {**data, 'return_progress': True, 'stream_options': {**options, 'include_usage': True, usage: True}}, added

    def personal_defaults(self, model, data):
        """Leave tool/schema/stream fields intact; explicit client parameters win."""
        saved = (self.db.get('settings', 'model:' + model) or {}).get('parameters', {})
        standard = {k: v for k, v in saved.items() if k not in ('reasoning_effort', 'thinking')}
        if 'max_tokens' in standard: standard['max_tokens'] = self.defaults(model)['max_tokens']
        if 'max_completion_tokens' in data: standard.pop('max_tokens', None)
        result = {**standard, **data}
        reasoning = {k: saved[k] for k in ('reasoning_effort', 'thinking') if k in saved}
        caps = self.capabilities(model)
        if data.get('reasoning_effort') in caps['effortLevels']:
            reasoning['reasoning_effort'] = data['reasoning_effort']
            if not self.top_level_reasoning(model): result.pop('reasoning_effort', None)
        elif 'reasoning_effort' in data:
            # A level the template does not take fails the whole request (NInfer's Qwen refuses high and max), so
            # send the nearest one it does. 'none' asks for no thinking and is never raised to a level.
            wanted = data['reasoning_effort']
            nearest = nearest_effort(wanted, caps['effortLevels']) if wanted != 'none' and caps['effortLevels'] else None
            if nearest:
                reasoning['reasoning_effort'] = nearest
                result.pop('reasoning_effort', None)
            else:
                reasoning.pop('reasoning_effort', None)
                if wanted == 'none' and caps['thinking']:
                    reasoning['thinking'] = False
                    result.pop('reasoning_effort', None)
        for name in ('thinking', 'enable_thinking'):
            if name in data and caps['thinking']:
                # DeepSeek's and GLM's own servers take {"type": "disabled"}, and a template reads that object as on.
                switch = data[name]
                reasoning['thinking'] = switch.get('type') != 'disabled' if isinstance(switch, dict) else switch
        translated = self.reasoning_payload(model, reasoning)
        kwargs = translated.pop('chat_template_kwargs', {})
        if kwargs or 'chat_template_kwargs' in data:
            explicit = data.get('chat_template_kwargs', {})
            if not isinstance(explicit, dict): raise Conflict('chat_template_kwargs must be an object.')
            # A client naming either thinking argument itself decides thinking; the saved switch is not added beside it.
            if any(k in explicit for k in ('thinking', 'enable_thinking')):
                kwargs.pop('thinking', None)
                kwargs.pop('enable_thinking', None)
                translated.pop('enable_thinking', None)
            result['chat_template_kwargs'] = {**kwargs, **explicit}
            if ('reasoning_effort' in explicit and caps['effortLevels']) or any(k in explicit for k in ('enable_thinking', 'thinking')) and caps['thinking']:
                result.pop('reasoning_effort', None)
        for key, value in translated.items():
            # Translation already incorporates any explicit standard field.
            result[key] = value
        return result
