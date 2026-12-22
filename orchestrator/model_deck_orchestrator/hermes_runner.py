"""One isolated Hermes session. JSON lines connect its Model Deck tools to the host.

Only this adapter depends on Hermes's Python API. No built-in host tools,
personal profiles, cloud credentials, memory or gateway are enabled.
"""
import json
import os
import sys
import threading


def main():
    spec = json.loads(sys.stdin.readline())
    wire = sys.stdout
    sys.stdout = sys.stderr
    sys.path.insert(0, spec['hermesSource'])
    from run_agent import AIAgent
    from tools.registry import registry
    from toolsets import TOOLSETS

    lock = threading.Lock()

    def call(name, arguments):
        with lock:
            wire.write(json.dumps({'kind': 'tool', 'name': name, 'arguments': arguments}) + '\n')
            wire.flush()
            reply = sys.stdin.readline()
            if not reply:
                raise RuntimeError('The task service disconnected.')
            return json.dumps(json.loads(reply), ensure_ascii=False)

    names = []
    for tool in spec['tools']:
        name = tool['name']
        names.append(name)
        registry.register(name=name, toolset='model-deck', schema=tool,
                          handler=lambda args, _name=name, **kwargs: call(_name, args))
    TOOLSETS['model-deck'] = {'description': 'Task-scoped Model Deck tools', 'tools': names, 'includes': []}
    agent = AIAgent(
        base_url=spec['baseUrl'], api_key='model-deck-local', provider='custom',
        api_mode='chat_completions', model=spec['model'],
        enabled_toolsets=['model-deck'], max_iterations=spec.get('maxIterations', 35),
        max_tokens=spec.get('maxTokens', 32768), quiet_mode=True, save_trajectories=False,
        verbose_logging=False, skip_context_files=True, skip_memory=True,
        load_soul_identity=False, session_id=spec['sessionId'],
        fallback_model=None, request_overrides=spec.get('requestOverrides', {}),
    )
    # Fail closed if an upstream change enables tools outside this adapter.
    actual = {item.get('function', item).get('name') for item in agent.tools}
    if actual != set(names):
        raise RuntimeError('Hermes tool isolation did not match the requested task tools.')
    try:
        def delta(text):
            if spec.get('stream') and text:
                with lock:
                    wire.write(json.dumps({'kind': 'delta', 'text': text}) + '\n')
                    wire.flush()
        result = agent.run_conversation(spec['prompt'], system_message=spec['instructions'],
            conversation_history=spec.get('history'), stream_callback=delta if spec.get('stream') else None)
        # Retain the final evidence, never the private chain of thought.
        wire.write(json.dumps({'kind': 'result', 'summary': result.get('final_response') or '',
                               'interrupted': result.get('interrupted', False),
                               'completed': result.get('completed', False),
                               'apiCalls': result.get('api_calls', 0),
                               'partial': result.get('partial', False),
                               'error': result.get('error') or ''}) + '\n')
        wire.flush()
    finally:
        agent.close()


if __name__ == '__main__':
    try:
        main()
    except Exception as failure:
        # No provider credentials are accepted by the runner.
        print(type(failure).__name__ + ': ' + str(failure)[:1500], file=sys.stderr)
        raise SystemExit(1)
