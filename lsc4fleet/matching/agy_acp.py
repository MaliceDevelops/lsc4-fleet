"""One isolated Antigravity ACP v1 text turn. Never authenticate interactively or replay a prompt."""
import json, os
from pathlib import Path
from lsc4fleet.matching import cli_process


class Unavailable(RuntimeError):
    """No compatible session was established. No prompt was sent."""


EFFORTS = ('none', 'low', 'medium', 'high', 'xhigh', 'max')
EFFORT_ALIASES = {'max': 'xhigh'}   # Antigravity's model effort suffixes top out at xhigh


def split_model(model):
    """(base, effort) for a model id that carries its effort in its name, such as gemini-4-neon-high."""
    base, sep, suffix = (model or '').rpartition('-')
    if sep and base and suffix in EFFORTS:
        return base, suffix
    return model or '', ''


def selection(model, effort='', *, use_model_effort=False):
    """The base model and effort to send. A suffixed model never conflicts with a different explicit effort."""
    base, embedded = split_model(model)
    chosen = effort or (embedded if use_model_effort else '')
    if not chosen:
        return model, ''
    return base, EFFORT_ALIASES.get(chosen, chosen)


def configure(request, session, model, effort):
    model, effort = selection(model, effort, use_model_effort=True)
    options = session.get('configOptions', [])
    for category, value in (('model', model), ('thought_level', effort)):
        if not value:
            continue
        names = ('model',) if category == 'model' else ('thought_level', 'thinking', 'thinking_level', 'effort')
        option = next((o for o in options if o.get('category') == category or o.get('id') in names), None)
        if not option:
            if category == 'model' and session.get('models'):
                if session['models'].get('currentModelId') != value:
                    request('session/set_model', modelId=value)
                continue
            raise Unavailable('agy ACP does not advertise ' + category)
        if option.get('currentValue') == value:
            continue
        choices = [v for group in option.get('options', []) for v in group.get('options', [group])]
        if not any(v.get('value') == value for v in choices):
            raise Unavailable('agy ACP does not support the selected ' + category)
        result = request('session/set_config_option', configId=option['id'], value=value)
        options = result.get('configOptions', options)


def run(exe, cwd, env, settings, prompt, options, usage, first, failure, *, verify_only=False):
    """Verify sign-in by opening the same empty session as a worker, stopping before model selection."""
    gemini = Path(env['HOME'], '.gemini')
    profile = gemini / 'antigravity-cli'
    profile.mkdir(parents=True, exist_ok=True)
    (profile / 'settings.json').write_text(settings, encoding='utf8')
    cmd = [exe, 'acp', '--sandbox', '--gemini-dir', str(gemini), '--app-data-dir', profile.name,
           '--disable-telemetry', '--include-default-customizations=false']
    with cli_process.channel(cmd, cwd, env, options) as io:
        lines = io.output()
        session_id, seq = None, 0
        text = []

        def request(method, **params):
            nonlocal seq
            seq += 1
            if session_id:
                params['sessionId'] = session_id
            io.send(dict(jsonrpc='2.0', id=seq, method=method, params=params))
            for line in lines:
                event = json.loads(line)
                if 'method' in event:
                    if 'id' in event:
                        # No permission, file, terminal, elicitation or extension requests are permitted.
                        raise RuntimeError('agy ACP requested a client action during text generation')
                    if event['method'] != 'session/update':
                        continue
                    data = event['params']
                    update = data['update']
                    kind = update['sessionUpdate']
                    if kind in ('tool_call', 'tool_call_update'):
                        raise RuntimeError('agy ACP attempted tool use')
                    if method != 'session/prompt' or data.get('sessionId') != session_id:
                        continue
                    if kind == 'agent_message_chunk' and update['content']['type'] == 'text':
                        chunk = update['content']['text']
                        if chunk:
                            first()
                            text.append(chunk)
                    continue
                if event.get('id') != seq:
                    raise RuntimeError('Unexpected agy ACP response ID')
                if error := event.get('error'):
                    if (method == 'session/new' and error.get('code') == -32000
                            and error.get('message', '').lower().strip() == 'authentication required'):
                        raise Unavailable('agy ACP authentication required')
                    failure('agy-cli', error, io.error())
                return event['result']
            failure('agy-cli', io.error(), 'agy ACP exited before replying')

        hello = request('initialize', protocolVersion=1, clientCapabilities={})
        if hello.get('protocolVersion') != 1:
            raise Unavailable('Unsupported agy ACP version')
        session = request('session/new', cwd=os.path.abspath(cwd), mcpServers=[])
        session_id = session.get('sessionId')
        if not isinstance(session_id, str) or not session_id:
            raise RuntimeError('Missing agy ACP session ID')
        if verify_only:
            return
        configure(request, session, options['api_model'], options.get('effort'))
        try:
            result = request('session/prompt', prompt=[dict(type='text', text=prompt)])
        except BaseException:
            io.send(dict(jsonrpc='2.0', method='session/cancel', params=dict(sessionId=session_id)), wait=True)
            raise
        reply = ''.join(text)
        if result.get('stopReason') != 'end_turn' or not reply.strip():
            raise RuntimeError('agy ACP did not return a complete answer')
        if os.listdir(cwd):
            raise RuntimeError('agy ACP wrote files during text generation')
        tokens = result.get('usage') or {}
        usage[0] += tokens.get('inputTokens', 0)
        usage[1] += tokens.get('outputTokens', 0)
        options['metrics']['usage_reported'] = bool(tokens)
        return reply
