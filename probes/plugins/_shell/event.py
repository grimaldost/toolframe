"""The frame probe's contract-event module, a stand-in of the contract event's shape, standard library only.

The event carries the hook event's common fields (`hook_event_name`, `session_id`, `cwd`, `tool_use_id`), the native
`tool_name` and `tool_input` as the harness gave them, the command in the `shell` tool profile, and the provenance
of each field: `given` when the native input holds it, `derived` when the map fills it from the harness's context or
a fixed value, `unknown` when neither does. Where each field comes from is the per-harness map's (`map.toml`):

    [fields.<name>]
    from = "<dotted path in the native input>"    # or: value = "<fixed value>"
    provenance = "derived"                         # optional: the field comes from the harness's context

    [shell_profile]
    tools = ["<native tool name>", ...]
    command = "<key of tool_input holding the command>"

A call of a shell tool whose command the input does not give gets the profile `{"unknown": true}`; a call of any
other tool gets no profile, which puts it outside the uv rule.
"""

from __future__ import annotations

COMMON = ('hook_event_name', 'session_id', 'cwd', 'tool_use_id')
NATIVE = ('tool_name', 'tool_input')


def _lookup(native: dict, dotted: str):
    node = native
    for part in dotted.split('.'):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def build(native, mapping: dict) -> dict:
    """The contract's event from the harness's native input, as `mapping` (the parsed `map.toml`) reads it."""
    if not isinstance(native, dict):
        return {'hook_event_name': 'PreToolUse', 'tool_profile': {'unknown': True},
                'provenance': {'all': 'unknown'}}
    fields = mapping.get('fields', {})
    event: dict = {}
    provenance: dict = {}
    for name in COMMON + NATIVE:
        rule = fields.get(name, {})
        if 'value' in rule:
            value, mark = rule['value'], 'derived'
        else:
            value = _lookup(native, rule['from']) if 'from' in rule else None
            mark = 'unknown' if value is None else rule.get('provenance', 'given')
        event[name] = value
        provenance[name] = mark
    if not isinstance(event['tool_input'], dict):
        event['tool_input'] = {}
    profile = mapping.get('shell_profile', {})
    if event['tool_name'] in profile.get('tools', ()):
        command = event['tool_input'].get(profile.get('command', 'command'))
        event['tool_profile'] = {'shell': {'command': command}} if isinstance(command, str) else {'unknown': True}
    else:
        event['tool_profile'] = None
    event['provenance'] = provenance
    return event
