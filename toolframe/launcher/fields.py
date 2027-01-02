"""What a request may carry to the provider: text, images held in it, the functions the model may call, and how it
answers.

A router or a provider also takes fields that make it act for whoever wrote the request: open an address, search the
web, use another model, read a document page by page. A program the session runs can write a request of its own, so
each of those would be a way out to the internet, with what the session read in the address, or a cost no reservation
counted. The list is closed at every level a provider reads: what is not in it is refused by name, never dropped, so a
client that starts to send something new is heard of. Left open are the texts, and the schema of a function but for its
addresses.
"""

from __future__ import annotations

import base64
import re

# What an image sent at the detail `high` costs at most, in tokens, whatever its bytes: a blank one of a thousand bytes
# is billed by its size. By the makers' pages of January 2027: 4,784 at Anthropic, 3,000 at OpenAI from GPT-5.4 on, and
# 2,240 at Google from Gemini 3 on. Their older models may bill more.
IMAGE_TOKENS = 5_000
IMAGE = re.compile(r'data:image/(?:png|jpeg|jpg|webp|gif);base64,', re.IGNORECASE)
IMAGE_BYTES = re.compile(rb'\x89PNG\r\n|\xff\xd8\xff|GIF8|RIFF....WEBP', re.DOTALL)

NUMBER, TEXT = (int, float), (str,)
REASONING = {'effort': TEXT, 'max_tokens': NUMBER, 'enabled': (bool,), 'exclude': (bool,), 'summary': TEXT}
# Each field that holds one value, or an object of such values, and the types they may have.
PLAIN: dict[str, object] = {
    'model': TEXT, 'stream': (bool,), 'stream_options': {'include_usage': (bool,)}, 'usage': {'include': (bool,)},
    'max_tokens': NUMBER, 'max_completion_tokens': NUMBER, 'parallel_tool_calls': (bool,), 'temperature': NUMBER,
    'top_p': NUMBER, 'top_k': NUMBER, 'frequency_penalty': NUMBER, 'presence_penalty': NUMBER, 'seed': NUMBER,
    'reasoning': REASONING, 'reasoning_effort': TEXT, 'verbosity': TEXT, 'user': TEXT, 'prompt_cache_key': TEXT}
MESSAGE = {'role', 'content', 'name', 'tool_calls', 'tool_call_id', 'reasoning', 'reasoning_content', 'reasoning_text',
           'reasoning_details', 'refusal', 'cache_control'}
THOUGHTS = ('reasoning.text', 'reasoning.summary', 'reasoning.encrypted', 'summary', 'encrypted')
CACHE = {'type': TEXT, 'ttl': TEXT}
FUNCTION = {'name': TEXT, 'description': TEXT, 'strict': (bool,)}


def refused(body: dict) -> str | None:
    """What of `body` is not sent on, in words; None when all of it is."""
    for name, value in body.items():
        if name in PLAIN:
            if not _fits(value, PLAIN[name]):
                return f'what the field {name!r} holds'
        elif name not in CHECKS:
            return f'the field {name!r}'
    if 'messages' not in body:
        return 'a request without messages'
    return next((what for name, check in CHECKS.items() if name in body and (what := check(body[name]))), None)


def images(body: dict) -> int:
    """How many images a request that is not refused holds; each is set to the detail its reservation is made for."""
    found = [part['image_url'] for message in body['messages'] if isinstance(message.get('content'), list)
             for part in message['content'] if part['type'] == 'image_url']
    for image in found:
        image['detail'] = 'low' if image.get('detail') == 'low' else 'high'
    return len(found)


def _fits(value: object, wanted: object) -> bool:
    if value is None:
        return True
    if isinstance(wanted, dict):
        return isinstance(value, dict) and all(key in wanted and _fits(value[key], wanted[key]) for key in value)
    return isinstance(value, wanted) and (bool in wanted or not isinstance(value, bool))


def _messages(value: object) -> str | None:
    if not isinstance(value, list):
        return 'messages that are not a list'
    for message in value:
        if not isinstance(message, dict):
            return 'a message that is not an object'
        for name, held in message.items():
            if name not in MESSAGE:
                return f'the field {name!r} of a message'
            if name == 'content':
                what = _content(held)
            elif name == 'tool_calls':
                what = None if _every(held, _call) else 'a call of no function'
            elif name == 'reasoning_details':
                what = None if _every(held, _thought) else 'an unknown kind'
            else:
                what = None if _fits(held, CACHE if name == 'cache_control' else TEXT) else 'something else than text'
            if what:
                return f'{what} in the field {name!r} of a message'
    return None


def _content(value: object) -> str | None:
    if value is None or isinstance(value, str):
        return None
    return None if _every(value, _part) else 'a part that is neither text nor an image held in the request'


def _every(value: object, good) -> bool:
    return value is None or (isinstance(value, list) and all(map(good, value)))


def _part(part: object) -> bool:
    """A text, or an image whose bytes are in the request."""
    if not isinstance(part, dict) or not _fits(part.get('cache_control'), CACHE):
        return False
    rest = {key: value for key, value in part.items() if key != 'cache_control'}
    if rest.get('type') == 'text':
        return set(rest) == {'type', 'text'} and isinstance(rest['text'], str)
    image = rest.get('image_url')
    return (set(rest) == {'type', 'image_url'} and rest['type'] == 'image_url' and isinstance(image, dict)
            and image.get('detail') in (None, 'auto', 'low', 'high') and set(image) <= {'url', 'detail'}
            and _is_image(image.get('url')))


def _is_image(url: object) -> bool:
    """Whether `url` holds an image by its first bytes too: a provider may bill a document by what it is."""
    label = IMAGE.match(url) if isinstance(url, str) else None
    try:
        return label is not None and IMAGE_BYTES.match(base64.b64decode(url[label.end():label.end() + 16])) is not None
    except ValueError:
        return False


def _call(call: object) -> bool:
    if not isinstance(call, dict) or call.get('type') != 'function':
        return False
    return _fits({key: value for key, value in call.items() if key != 'extra_content'},
                 {'id': TEXT, 'type': TEXT, 'index': NUMBER, 'function': {'name': TEXT, 'arguments': TEXT}}) and _fits(
        call.get('extra_content'), {'google': {'thought_signature': TEXT}})


# What a part of a model's reasoning may hold, as the router gives it and opencode gives it back.
THOUGHT = frozenset({'type', 'text', 'summary', 'data', 'signature', 'id', 'format', 'index'})


def _thought(thought: object) -> bool:
    return (isinstance(thought, dict) and thought.get('type') in THOUGHTS and THOUGHT.issuperset(thought)
            and all(isinstance(value, (str, int, type(None))) for value in thought.values()))


def _tools(value: object) -> str | None:
    for tool in value if isinstance(value, list) else [] if value is None else [value]:
        plain = isinstance(tool, dict) and tool.get('type') == 'function' and _fits(tool.get('cache_control'), CACHE)
        if not plain or set(tool) - {'type', 'function', 'cache_control'}:
            return 'a tool that is no plain function'
        function = tool.get('function')
        function = function if isinstance(function, dict) else {}
        rest = {key: held for key, held in function.items() if key != 'parameters'}
        parameters = function.get('parameters')
        if not (rest and _fits(rest, FUNCTION) and isinstance(parameters, (dict, type(None)))):
            return 'a function with more than its name, its description and its parameters'
        if not _local(parameters):
            return 'a function whose parameters name another address'
    return None


def _choice(value: object) -> str | None:
    plain = value in (None, 'auto', 'none', 'required') or (
        isinstance(value, dict) and value.get('type') == 'function'
        and _fits(value, {'type': TEXT, 'function': {'name': TEXT}}))
    return None if plain else "a 'tool_choice' that is no plain one"


def _format(value: object) -> str | None:
    plain = value is None or (isinstance(value, dict) and value.get('type') in ('text', 'json_object', 'json_schema')
                              and set(value) <= {'type', 'json_schema'} and _schema(value.get('json_schema')))
    return None if plain else "a 'response_format' that is no plain one"


def _schema(value: object) -> bool:
    if value is None:
        return True
    return isinstance(value, dict) and _local(value.get('schema')) and _fits(
        {key: held for key, held in value.items() if key != 'schema'}, FUNCTION)


def _stop(value: object) -> str | None:
    texts = value if isinstance(value, list) else [value]
    return None if all(_fits(text, TEXT) for text in texts) else "a 'stop' that is no text"


REFERENCES = ('$ref', '$dynamicRef', '$recursiveRef')


def _local(schema: object) -> bool:
    """Whether every reference of a JSON schema stays inside it."""
    if isinstance(schema, dict):
        return all(_local(value) and not (key in REFERENCES and isinstance(value, str) and not value.startswith('#'))
                   for key, value in schema.items())
    return not isinstance(schema, list) or all(map(_local, schema))


CHECKS = {'messages': _messages, 'tools': _tools, 'tool_choice': _choice, 'response_format': _format, 'stop': _stop}
