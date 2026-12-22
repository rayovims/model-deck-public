"""Conservative controls from bounded local model metadata."""
import json
import re
import struct
from pathlib import Path
from jinja2 import Environment, TemplateError, meta as jinja_meta
from helpers.deck_transfer import inside
from . import ninfer as deck_ninfer

def gguf_metadata(path):
    """Read selected metadata without mapping weights or trusting file lengths."""
    values = {}
    with open(path, 'rb') as f:
        limit = 64 * 1024 * 1024
        def read(n):
            if n < 0 or f.tell() + n > limit: raise ValueError('Metadata limit')
            out = f.read(n)
            if len(out) != n: raise ValueError('Truncated metadata')
            return out
        def integer(fmt): return struct.unpack('<' + fmt, read(struct.calcsize(fmt)))[0]
        def string(keep=True):
            size = integer('Q')
            data = read(size)
            return data.decode('utf8', 'strict') if keep else None
        def value(kind, keep, depth=0):
            formats = {0:'B', 1:'b', 2:'H', 3:'h', 4:'I', 5:'i', 6:'f', 7:'?', 10:'Q', 11:'q', 12:'d'}
            if kind in formats: return integer(formats[kind])
            if kind == 8: return string(keep)
            if kind != 9 or depth > 1: raise ValueError('Invalid metadata type')
            subtype, count = integer('I'), integer('Q')
            if count > 2000000: raise ValueError('Metadata array limit')
            if subtype in formats:
                # Hybrid models (Inkling 2) store per-layer counts as arrays; a kept one reads as its largest value.
                if keep and subtype in (0, 1, 2, 3, 4, 5, 10, 11) and 0 < count <= 4096:
                    return max(integer(formats[subtype]) for _ in range(count))
                read(count * struct.calcsize(formats[subtype]))
            else:
                for _ in range(count): value(subtype, False, depth + 1)
            return None
        if read(4) != b'GGUF' or integer('I') not in (2, 3): raise ValueError('Unsupported GGUF')
        integer('Q')
        count = integer('Q')
        if count > 100000: raise ValueError('Metadata count limit')
        for _ in range(count):
            key = string()
            keep = key in ('general.architecture', 'tokenizer.chat_template') or key.endswith(('.context_length', '.block_count', '.embedding_length', '.attention.head_count', '.attention.head_count_kv', '.attention.key_length', '.attention.value_length'))
            item = value(integer('I'), keep)
            if keep: values[key] = item
    return values


def json_file(path):
    if path.stat().st_size > 8 * 1024 * 1024: raise ValueError('Metadata limit')
    value = json.loads(path.read_text())
    if not isinstance(value, dict): raise ValueError('Invalid metadata')
    return value


QWEN35 = ('qwen3_5', 'qwen3_5_text', 'qwen3_5_moe', 'qwen3_5_moe_text')


def artifact_capabilities(root, artifact):
    if artifact.get('format') == 'ninfer':
        return deck_ninfer.capabilities(artifact)
    levels, thinking, maximum, tools, vision, parser = [], False, 262144, False, False, None
    try:
        folder = inside(root, artifact['id'])
        if artifact['format'] == 'gguf':
            vision = sum('mmproj' in f['name'].lower() and f['name'].lower().endswith('.gguf') and inside(folder, f['name']).is_file() for f in artifact['files']) == 1
            first = next(f['name'] for f in artifact['files'] if f['name'].endswith('.gguf') and 'mmproj' not in f['name'].lower() and
                         (not re.search(r'-\d{5}-of-\d{5}\.gguf$', f['name']) or '-00001-of-' in f['name']))
            meta = gguf_metadata(inside(folder, first))
            arch, template = meta.get('general.architecture', ''), meta.get('tokenizer.chat_template', '')
            context = meta.get(arch + '.context_length')
        else:
            config = json_file(inside(folder, 'config.json'))
            vision = isinstance(config.get('vision_config'), dict)
            text = config.get('text_config') or config
            if not isinstance(text, dict): raise ValueError('Invalid text configuration')
            arch, context = text.get('model_type', ''), text.get('max_position_embeddings')
            tok = inside(folder, 'tokenizer_config.json')
            template = json_file(tok).get('chat_template', '') if tok.exists() else ''
            for name in ('chat_template.jinja', 'chat_template.jinja2'):
                path = inside(folder, name)
                if path.exists() and path.stat().st_size < 1024 * 1024:
                    template = path.read_text(); break
        if type(context) is int and context >= 512: maximum = min(262144, context)
        if isinstance(template, str) and len(template) <= 1024 * 1024:
            # Transformers' {% generation %} ... {% endgeneration %} marks assistant tokens for training masks; plain Jinja
            # has no such tag (Inkling 2's template uses it), and dropping it leaves the template's variables unchanged.
            template = re.sub(r'{%-?\s*(?:end)?generation\s*-?%}', '', template)
            inputs = jinja_meta.find_undeclared_variables(Environment().parse(template))
            tools = 'tools' in inputs
            if artifact['format'] != 'gguf':
                parser = 'hermes' if arch in ('qwen3', 'qwen3_moe', 'qwen2', 'qwen2_vl', 'qwen2_5_vl') else None
                if arch in ('qwen4_exp', 'qwen4_exp_text'): parser = 'qwen3_xml'
                # MLX exports of Qwen 3.5 to 3.8 name the text model qwen3_5_text (or qwen3_5_moe_text).
                if arch in QWEN35: parser = 'qwen3_xml' if '<function=' in template else 'hermes'
                tools = tools and parser is not None
            if arch in ('gpt-oss', 'gptoss', 'gpt_oss') and 'reasoning_effort' in inputs:
                levels = ['low', 'medium', 'high']
            if arch in ('qwen3', 'qwen3moe', 'qwen3_moe', 'qwen35') + QWEN35 and 'enable_thinking' in inputs:
                thinking = True
            # llama.cpp names the architecture qwen4exp in its GGUF headers.
            if arch in ('qwen4_exp', 'qwen4_exp_text', 'qwen4exp') + QWEN35:
                thinking = 'enable_thinking' in inputs
                if 'reasoning_effort' in inputs: levels = ['low', 'medium', 'xhigh']
            # DeepSeek V4's template takes enable_thinking and adds a system instruction for high or max effort only.
            if arch == 'deepseek4':
                thinking = 'enable_thinking' in inputs
                if 'reasoning_effort' in inputs: levels = ['high', 'max']
            # Inkling 2's template (GGUF arch inkling2_loop) maps reasoning_effort, none to max, to a thinking budget;
            # unset, it thinks at high. It has no enable_thinking switch, and none still leaves a short reasoning block.
            if arch.startswith('inkling') and 'reasoning_effort' in inputs:
                levels = ['none', 'low', 'medium', 'high', 'max']
    except (OSError, ValueError, KeyError, StopIteration, TypeError, UnicodeError, RecursionError, TemplateError):
        tools, vision, parser = False, False, None
    return {'effortLevels': levels, 'thinking': thinking, 'contextMax': maximum, 'tools': tools, 'vision': vision, 'toolParser': parser}
