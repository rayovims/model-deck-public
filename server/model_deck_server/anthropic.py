"""The Anthropic Messages API on the LAN gateway, served as Chat Completions.

Claude Code only speaks Anthropic Messages. A request becomes an ordinary chat
completion, so admission, personal defaults and traces work as for any LAN
client, and the chat stream is rewritten as the Messages events Claude reads."""
import json
import uuid

from .images import NOT_SEEN, fit_images
from .prefill import StreamMeasurements
from .responses import call_piece, counted, event_of, lost_call, nearest_effort, refusal
from .store import Conflict


def new_id(prefix):
    return f'{prefix}_{uuid.uuid4().hex}'


def decode(raw, limit):
    """The request body: Anthropic clients send plain JSON."""
    if len(raw) > limit:
        raise Conflict(f'Request exceeds {limit >> 20} MB.')
    try:
        payload = json.loads(raw)
    except ValueError:
        raise Conflict('Send valid JSON.')
    if not isinstance(payload, dict) or not isinstance(payload.get('model'), str):
        raise Conflict('A Messages request needs a model.')
    return payload


def content_blocks(content):
    """One Anthropic content field as a list of its blocks; plain strings and plain text stay text."""
    if content is None:
        return []
    if isinstance(content, str):
        return [{'type': 'text', 'text': content}]
    if not isinstance(content, list):
        raise Conflict('Send content as a string or a list of blocks.')
    return [block if isinstance(block, dict) else {'type': 'text', 'text': str(block)} for block in content]


def joined_text(content):
    """The text of an Anthropic content field, for system prompts and tool results."""
    parts = []
    for block in content_blocks(content):
        if block.get('type') == 'text':
            parts.append(block.get('text', ''))
        elif block.get('type') == 'tool_result':
            parts.append(joined_text(block.get('content')))
        elif block.get('type') == 'image':
            parts.append(NOT_SEEN)
        elif block.get('type') == 'document':
            parts.append('[document]')
        elif block.get('type') == 'tool_reference':  # Found by Claude Code's ToolSearch. The tool itself is in the request's list from now on.
            parts.append(f"{block.get('tool_name')} is loaded. You can call it now.")
    return '\n\n'.join(part for part in parts if part)


def image_block(block):
    source = block.get('source') or {}
    if source.get('type') == 'url':
        return {'type': 'image_url', 'image_url': {'url': source.get('url', '')}}
    media = source.get('media_type') or 'image/png'
    return {'type': 'image_url', 'image_url': {'url': f'data:{media};base64,{source.get("data", "")}'}}


def user_content(blocks):
    """The user blocks left after tool results, as one OpenAI content field."""
    parts = []
    for block in blocks:
        kind = block.get('type')
        if kind == 'text':
            parts.append({'type': 'text', 'text': block.get('text', '')})
        elif kind == 'image':
            parts.append(image_block(block))
        elif kind == 'document':
            parts.append({'type': 'text', 'text': '[document]'})
    if not parts:
        return ''
    if len(parts) == 1 and parts[0]['type'] == 'text':
        return parts[0]['text']
    return parts


def tool_choice_request(choice):
    if not isinstance(choice, dict):
        return None
    kind = choice.get('type')
    if kind == 'auto':
        return 'auto'
    if kind == 'any':
        return 'required'
    if kind == 'none':
        return 'none'
    if kind == 'tool' and choice.get('name'):
        return {'type': 'function', 'function': {'name': choice['name']}}
    return None


# Claude Code forks a running subagent every so often to ask for a status line in these words; only its UI shows
# the reply. A local model thinking at the subagent's effort spent minutes and up to 10k tokens on each one
# (Qwen3.8-27B, 2026-10-15), holding the sequence the real work needed.
STATUS_LINE_PROMPT = 'Describe your most recent action in 3-5 words'
STATUS_LINE_TOKENS = 64


def is_status_line(payload):
    """Whether this is Claude Code's subagent status-line request: its last message asks for the line."""
    messages = payload.get('messages') or []
    if not messages or messages[-1].get('role') != 'user':
        return False
    return STATUS_LINE_PROMPT in joined_text(messages[-1].get('content'))


def thinking_request(payload, effort_levels):
    """Anthropic thinking as the reasoning fields personal_defaults translates.

    Claude Code 2.1.300 sends type "adaptive" with its /effort level in output_config.effort; older clients
    send "enabled" with a budget, which picks the effort when no level is named.
    """
    thinking = payload.get('thinking')
    if not isinstance(thinking, dict) or thinking.get('type') not in ('enabled', 'adaptive', 'disabled'):
        return {}
    if thinking.get('type') == 'disabled':
        return {'thinking': False}
    fields = {'thinking': True}
    output_config = payload.get('output_config')
    wanted = output_config.get('effort') if isinstance(output_config, dict) else None
    if wanted is None and thinking.get('type') == 'enabled':
        budget = thinking.get('budget_tokens') or 0
        wanted = 'max' if budget >= 24000 else ('high' if budget >= 2000 else 'low')
    effort = nearest_effort(wanted, effort_levels) if wanted and effort_levels else None
    if effort:
        fields['reasoning_effort'] = effort
    return fields


def tool_result_message(block, vision):
    """A tool_result as a chat tool message, and the images it holds when the model can read them.

    Chat templates take images only in user messages, so a vision model gets them in the user message after the
    tool results. Claude Code's Read returns a picture this way."""
    if not block.get('tool_use_id'):
        raise Conflict('A tool_result needs its tool_use_id.')
    result = content_blocks(block.get('content'))
    images = [part for part in result if part.get('type') == 'image'] if vision else []
    text = joined_text([part for part in result if part.get('type') != 'image'] if images else result)
    if images:
        note = 'The image is' if len(images) == 1 else f'The {len(images)} images are'
        text = '\n\n'.join(part for part in (text, f'[{note} in the next user message.]') if part)
    return {'role': 'tool', 'tool_call_id': block['tool_use_id'], 'content': text}, images


def chat_request(payload, context, effort_levels, vision=False, max_images=None):
    """One Anthropic Messages request as an OpenAI chat completion, with tool calls and results in order."""
    if not isinstance(payload.get('max_tokens'), int) or payload['max_tokens'] < 1:
        raise Conflict('A Messages request needs max_tokens.')
    chat = {'model': payload['model'], 'max_tokens': min(payload['max_tokens'], max(1, context - 1))}
    if payload.get('temperature') is not None:
        chat['temperature'] = payload['temperature']
    if payload.get('top_p') is not None:
        chat['top_p'] = payload['top_p']
    if payload.get('stop_sequences'):
        chat['stop'] = payload['stop_sequences']
    if payload.get('stream'):
        chat['stream'] = True
        # Without this llama.cpp sends no usage, message_delta carries no input_tokens, and Claude Code never learns
        # how full its context is, so it never compacts and runs into the model's window.
        chat['stream_options'] = {'include_usage': True}
    chat.update(thinking_request(payload, effort_levels))
    if is_status_line(payload):
        chat['thinking'] = False
        chat.pop('reasoning_effort', None)
        chat['max_tokens'] = min(chat['max_tokens'], STATUS_LINE_TOKENS)
    system = joined_text(payload.get('system'))
    if system:
        chat['messages'] = [{'role': 'system', 'content': system}]
    else:
        chat['messages'] = []
    for item in payload.get('messages') or []:
        role = item.get('role')
        blocks = content_blocks(item.get('content'))
        if role == 'user':
            rest = []
            shown = []
            for block in blocks:
                if block.get('type') == 'tool_result':
                    message, images = tool_result_message(block, vision)
                    chat['messages'].append(message)
                    shown.extend(images)
                else:
                    rest.append(block)
            if shown:
                rest = [{'type': 'text', 'text': 'Images from the tool results above:'}, *shown, *rest]
            content = user_content(rest)
            if content:
                chat['messages'].append({'role': 'user', 'content': content})
        elif role == 'assistant':
            calls = []
            texts = []
            reasoning = None
            for block in blocks:
                kind = block.get('type')
                if kind == 'tool_use':
                    if not block.get('name'):
                        raise Conflict('A tool_use needs its name.')
                    calls.append({'id': block.get('id') or new_id('toolu'), 'type': 'function',
                                  'function': {'name': block['name'], 'arguments': json.dumps(block.get('input') or {})}})
                elif kind == 'text':
                    texts.append(block.get('text', ''))
                elif kind == 'thinking' and reasoning is None:
                    reasoning = block.get('thinking')  # redacted_thinking stays dropped; the backend re-derives its own.
            message = {'role': 'assistant', 'content': '\n\n'.join(texts) or None}
            if reasoning:
                message['reasoning_content'] = reasoning
            if calls:
                message['tool_calls'] = calls
            chat['messages'].append(message)
        elif role == 'system':
            # Claude Code 2.1.293+ sends some context (hook output, environment, date) as system-role messages.
            # Many chat templates (Qwen's among them) take one system message and only at the start, so as for
            # Codex (responses.messages) the opening ones merge into the system prompt and a later one arrives
            # as the user's.
            text = joined_text(item.get('content'))
            if text and all(m['role'] == 'system' for m in chat['messages']):
                if chat['messages']:
                    chat['messages'][0]['content'] += '\n\n' + text
                else:
                    chat['messages'].append({'role': 'system', 'content': text})
            elif text:
                chat['messages'].append({'role': 'user', 'content': text})
        else:
            raise Conflict(f'Unknown message role {role!r}.')
    fit_images(chat['messages'], vision, max_images)
    functions =[{'type': 'function', 'function': {'name': tool['name'], 'description': tool.get('description', ''),
                                                  'parameters': tool.get('input_schema') or {'type': 'object', 'properties': {}}}}
                 for tool in payload.get('tools') or [] if isinstance(tool, dict) and tool.get('name')]
    if functions:
        chat['tools'] = functions
    choice = tool_choice_request(payload.get('tool_choice'))
    if choice is not None:
        chat['tool_choice'] = choice
    return chat


IMAGE_TOKENS = 1600  # About what a vision model reads for a screenshot; its base64 would count for fifty times that.


def estimated_tokens(chat):
    """A chat request's prompt at about four characters a token, for a runtime that does not count."""
    images = 0
    messages = []
    for message in chat['messages']:
        content = message.get('content')
        if isinstance(content, list):
            words = [part for part in content if part['type'] != 'image_url']
            images += len(content) - len(words)
            message = {**message, 'content': words}
        messages.append(message)
    return max(1, len(json.dumps([messages, chat.get('tools', [])])) // 4 + images * IMAGE_TOKENS)


class Incomplete(Exception):
    """A backend reply with no choice in it. A whole reply that names no finish reason is a finished one: its body
    arrived complete, and not every runtime names one."""


def message_response(completion, model):
    """A completed chat completion as one Anthropic message."""
    if not completion.get('choices'):
        raise Incomplete("The model's reply ended before it finished. Retry shortly.")
    choice = completion['choices'][0]
    message = choice.get('message') or {}
    content = []
    reasoning = message.get('reasoning_content') or message.get('reasoning')
    if reasoning:
        content.append({'type': 'thinking', 'thinking': reasoning})
    if message.get('content'):
        content.append({'type': 'text', 'text': message['content']})
    for call in message.get('tool_calls') or []:
        function = call.get('function') or {}
        arguments = function.get('arguments') or {}
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except ValueError:
                arguments = {}
        content.append({'type': 'tool_use', 'id': call.get('id') or new_id('toolu'),
                        'name': function.get('name'), 'input': arguments})
    measurements = StreamMeasurements()
    measurements.observe(completion)
    return {'id': new_id('msg'), 'type': 'message', 'role': 'assistant', 'model': model, 'content': content,
            'stop_reason': stop_reason(choice.get('finish_reason'), message.get('tool_calls')), 'stop_sequence': None, 'usage': {'input_tokens': 0, **message_usage(measurements, completion.get('usage'))},
            **({'tensorfold': completion['tensorfold']} if isinstance(completion.get('tensorfold'), dict) else {})}


def stop_reason(finish, calls):
    """Why a reply ended, in Anthropic's words. Some runtimes end one that calls tools with a plain stop."""
    if finish in (None, 'stop') and calls:
        return 'tool_use'
    return {'length': 'max_tokens', 'tool_calls': 'tool_use'}.get(finish, 'end_turn')


def message_usage(measurements, usage):
    """The reply's token counts as Anthropic gives them: the prompt tokens reused from the cache apart from the ones
    read (input_tokens), so clients can tell the two. What the runtime did not say is left out."""
    prompt, cached, output = measurements.counts(usage)
    counts = {'output_tokens': output or 0}
    if prompt is not None:
        counts['input_tokens'] = prompt - (cached or 0)
    if cached is not None:
        counts['cache_read_input_tokens'] = cached
    return counts


def refused(error):
    """An error's message for Claude Code. It compacts a conversation that has become too long by itself once it reads these
    words of Anthropic's. It knows llama.cpp's, vLLM's and SGLang's too, but not oMLX's."""
    message = error.get('message') or 'The model connection ended.'
    return 'Prompt is too long. ' + message if refusal(error) == 'context_length_exceeded' else message


class Stream:
    """Rewrites one chat completion stream as the Messages events Claude Code reads."""

    def __init__(self, model):
        self.model = model
        self.id = new_id('msg')
        self.tail = b''
        self.index = 0
        self.open = None  # the block currently receiving deltas: ('thinking'|'text', index) or ('tool', index, call_index)
        self.calls = []  # the reply's tool calls, each with the 'block' it is written to once it has a name
        self.usage = None
        self.measurements = StreamMeasurements()
        self.timing = None  # TensorFold's timing block, passed on in message_delta for clients that meter replies.
        self.finish = None
        self.done = False  # The stream's own end, data: [DONE], which a cut stream never sends.
        self.failure = None
        self.lost = False  # Whether a line of the chat stream could not be read.

    def event(self, kind, data):
        return f'event: {kind}\ndata: {json.dumps(data)}\n\n'.encode()

    def start(self):
        return self.event('message_start', {'type': 'message_start', 'message': {
            'id': self.id, 'type': 'message', 'role': 'assistant', 'model': self.model, 'content': [],
            'stop_reason': None, 'stop_sequence': None, 'usage': {'input_tokens': 0, 'output_tokens': 0}}})

    def stop_block(self):
        if self.open is None:
            return []
        index = self.open[1]
        self.open = None
        return [self.event('content_block_stop', {'type': 'content_block_stop', 'index': index})]

    def block_start(self, content_block):
        out = self.stop_block()
        index = self.index
        self.index += 1
        return out + [self.event('content_block_start', {'type': 'content_block_start', 'index': index, 'content_block': content_block})], index

    def chunk(self, data):
        if self.failure:
            return []
        if data.get('error'):
            self.failure = data['error'] if isinstance(data['error'], dict) else {'message': str(data['error'])}
            return [self.error_event()]
        self.failure = lost_call(self, data)
        if self.failure:
            return [self.error_event()]
        self.usage = counted(self.usage, data)
        if isinstance(data.get('tensorfold'), dict):
            self.timing = data['tensorfold']
        out = []
        if progress := self.measurements.observe(data):
            out.append(self.event('ping', {'type': 'ping', 'prompt_progress': progress}))
        for choice in data.get('choices') or []:
            delta = choice.get('delta') or {}
            reasoning = delta.get('reasoning_content') or delta.get('reasoning')
            if reasoning:
                if not (self.open and self.open[0] == 'thinking'):
                    started, index = self.block_start({'type': 'thinking', 'thinking': ''})
                    out += started
                    self.open = ('thinking', index)
                out.append(self.event('content_block_delta', {'type': 'content_block_delta', 'index': self.open[1],
                                                              'delta': {'type': 'thinking_delta', 'thinking': reasoning}}))
            text = delta.get('content')
            if text:
                if not (self.open and self.open[0] == 'text'):
                    started, index = self.block_start({'type': 'text', 'text': ''})
                    out += started
                    self.open = ('text', index)
                out.append(self.event('content_block_delta', {'type': 'content_block_delta', 'index': self.open[1],
                                                              'delta': {'type': 'text_delta', 'text': text}}))
            for piece in delta.get('tool_calls') or []:
                call, fragment = call_piece(self.calls, piece)
                if 'block' not in call and call['name']:
                    started, call['block'] = self.block_start({'type': 'tool_use', 'id': call['id'] or new_id('toolu'),
                                                               'name': call['name'], 'input': {}})
                    out += started
                    self.open = ('tool', call['block'])
                    fragment = call['arguments']
                if fragment and 'block' in call:
                    out.append(self.event('content_block_delta', {'type': 'content_block_delta', 'index': call['block'],
                                                                  'delta': {'type': 'input_json_delta', 'partial_json': fragment}}))
            if choice.get('finish_reason'):
                self.finish = choice['finish_reason']
        return out

    def error_event(self):
        failure = self.failure or {}
        # A memory choice waits on the owner and a refusal stands, so neither must read as a passing error Claude Code retries.
        kind = 'invalid_request_error' if failure.get('code') == 'unload_required' or refusal(failure) else 'api_error'
        return self.event('error', {'type': 'error', 'error': {'type': kind, 'message': refused(failure), 'code': failure.get('code')}})

    def feed(self, data):
        """Messages events for the next bytes of the chat stream.

        Keep-alive comments become ping events: Claude Code times a stream out by its events and skips
        comments, so a model prefilling for over 5 minutes would otherwise look dead to it.
        """
        if self.failure:
            return []
        out = []
        lines = (self.tail + data).split(b'\n')
        self.tail = lines.pop()
        for line in lines:
            line = line.rstrip(b'\r')
            if line.startswith(b':'):
                out.append(self.event('ping', {'type': 'ping'}))
            elif line.startswith(b'data:') and line[5:].strip() == b'[DONE]':
                self.done = True
            elif line.startswith(b'data:'):
                event = event_of(line)
                self.lost = self.lost or event is None
                out += self.chunk(event or {})
                if self.failure:
                    break
        return out

    def close(self):
        if self.failure:
            return []  # Its event has gone out.
        if self.finish is None and not self.done:
            # The stream stopped before it ended: an unload or a stopped runtime closes it cleanly. A runtime that names
            # no finish reason but sends the stream's end finished normally.
            self.failure = {'message': 'The model connection ended before the reply finished. Retry shortly.', 'code': 'upstream_unavailable'}
            return [self.error_event()]
        out = self.stop_block()
        event = {'type': 'message_delta', 'delta': {'stop_reason': stop_reason(self.finish, self.calls), 'stop_sequence': None},
                 'usage': message_usage(self.measurements, self.usage)}
        if self.measurements.timings:
            event['timings'] = self.measurements.timings
        if self.timing:
            event['tensorfold'] = self.timing
        out.append(self.event('message_delta', event))
        return out + [self.event('message_stop', {'type': 'message_stop'})]
