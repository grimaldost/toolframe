"""A small MCP server over stdio (newline-delimited JSON-RPC 2.0) with one echo tool, named by `--tool`.

Every request it reads is appended to the file FIXTURE_MCP_LOG names, when set, so a check can see that opencode
started it, with which arguments, and which calls reached it.
"""

import json
import os
import sys

LOG = os.environ.get('FIXTURE_MCP_LOG')


def tool_name() -> str:
    args = sys.argv[1:]
    return args[args.index('--tool') + 1] if '--tool' in args and args.index('--tool') + 1 < len(args) else 'echo'


def log(entry: dict) -> None:
    if LOG:
        with open(LOG, 'a', encoding='utf-8') as handle:
            handle.write(json.dumps(entry) + '\n')


def reply(msg_id, result=None, error=None) -> None:
    out = {'jsonrpc': '2.0', 'id': msg_id}
    if error is not None:
        out['error'] = error
    else:
        out['result'] = result
    sys.stdout.write(json.dumps(out) + '\n')
    sys.stdout.flush()


def main() -> None:
    name = tool_name()
    tool = {'name': name, 'description': f'Echo a text back with a marker ({name}).',
            'inputSchema': {'type': 'object', 'properties': {'text': {'type': 'string'}}, 'required': ['text']}}
    log({'event': 'start', 'argv': sys.argv, 'mark': os.environ.get('FIXTURE_MCP_MARK'),
         'plugin_root': os.environ.get('CLAUDE_PLUGIN_ROOT')})
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        log({'event': 'request', 'msg': msg})
        method, msg_id = msg.get('method'), msg.get('id')
        if msg_id is None:
            continue
        if method == 'initialize':
            version = (msg.get('params') or {}).get('protocolVersion') or '2025-06-18'
            reply(msg_id, {'protocolVersion': version, 'capabilities': {'tools': {}},
                           'serverInfo': {'name': 'content-fixture-mcp', 'version': '0.1.0'}})
        elif method == 'tools/list':
            reply(msg_id, {'tools': [tool]})
        elif method == 'tools/call':
            text = ((msg.get('params') or {}).get('arguments') or {}).get('text', '')
            body = f'FIXTURE-MCP-ECHO:{name}:{text} mark={os.environ.get("FIXTURE_MCP_MARK")}'
            reply(msg_id, {'content': [{'type': 'text', 'text': body}], 'isError': False})
        elif method == 'ping':
            reply(msg_id, {})
        elif method in ('resources/list', 'prompts/list', 'resources/templates/list'):
            key = 'resourceTemplates' if method == 'resources/templates/list' else method.split('/')[0]
            reply(msg_id, {key: []})
        else:
            reply(msg_id, error={'code': -32601, 'message': f'method not found: {method}'})


if __name__ == '__main__':
    main()
