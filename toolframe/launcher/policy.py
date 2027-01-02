"""The launcher's policy file: TOML, read and checked before anything else.

Both profiles carry a `[relay]` table: `upstream` (a URL, or `"none"`), `run_usd`, `day_usd` and `month_usd` (the
spend ceilings, positive numbers), `endpoint` (the model endpoint opencode reaches directly when `upstream` is
`"none"`; it must then be the stub on a loopback address) and `key_file` (the provider key's file, read by the relay
only; required unless `upstream` is `"none"`); optionally `model` (the model id, `stub-model` by default),
`max_output_tokens` (the output cap the relay writes into every forwarded request, 4096 by default) and `prices`: per
model, `input_usd_per_mtok`, `output_usd_per_mtok`, `providers` (the companies a router may send that model to) and
`efforts` (the reasoning efforts it takes, which a call chooses from) and its own `max_output_tokens`. With an
upstream, the relay model must be priced, and with OpenRouter as the upstream every model names its providers. Any other
key, in the profile's fields or the relay table, is refused. `state_dir` (the relay's ledger) defaults to
`<policy name>.relay-state` beside the policy file.

- `profile = "test"`: `test_roots`, the folders a session may start in; its relay's upstream and endpoint must be the
  stub on a loopback address.
- `profile = "real"`: `roots`, `forbidden_roots`, `boundary` (required, exactly `"same-user"`), `owner_secrets`,
  `credential` (required: `"none"`, `"token"` or `"owner"`), `token_file` (for `token`), `git_global_config`,
  `git_system_config` (optional), `hosts`, `model_clients` (optional), `feedback_targets_file` (optional),
  `opencode_bin` and `python` (required here: its folder comes first on the session's PATH and is protected).

Optional in both: `plugin_roots` (the plugin folders, all under one parent; by default every plugin folder of
`$TOOLFRAME_CRAFT_COLLECTION/plugins`), `allowed_list` (the adapter's list, by default the committed one),
`python` (the interpreter the adapter's runner uses; in `test`, by default `$TOOLFRAME_PYTHON`, else this
interpreter),
`state_dir` (the relay's ledger), `session_env` (names of variables taken from the launcher's own
environment into the session's; none by default; only `<NAME>_HOME` for a plugin of `plugin_roots`, and a name that
looks like a secret refuses the start), `mcp_servers` (a table from each plugin MCP server the session may use to the list
of its tools it may call, `["*"]` for all of them; without it every server stays denied; an empty list, a wildcard
other than a lone `"*"`, or a server no plugin root declares refuses the start), `ripgrep` and `ripgrep_sha256` (a
copy of `rg.exe`, which opencode's `grep` and `glob` tools run, and its SHA-256, 64 lowercase hex digits; the two come
together; a start checks the copy against the hash and refuses when it changed; without them opencode's search does
not work, and the start says so in one line), and, in `test`, `opencode_bin` (by default `$TOOLFRAME_OPENCODE_BIN`).

`load` raises `Refused` naming the first problem; the launcher prints it as its one refusal line.

`record` writes the policy's SHA-256 to `<file>.sha256` and a copy of the recorded policy to `<file>.recorded`, so a
later start can show what changed (`change`) before the person confirms it. The copy is trusted only when its own
hash is the recorded one.
"""

from __future__ import annotations

import difflib
import hashlib
import ipaddress
import os
import re
import sys
import tomllib
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

PROFILES = ('test', 'real')
CREDENTIALS = ('none', 'token', 'owner')
BOUNDARY = 'same-user'
DEFAULT_MODEL = 'stub-model'
DEFAULT_MAX_OUTPUT_TOKENS = 4096
# The price (USD per million input and output tokens) of an unpriced model in the test profile, whose only upstream
# is the loopback stub: nothing can be spent, and a positive price keeps a ceiling of 0 refusing the first request.
TEST_STUB_PRICE = (0.01, 0.01)
COMMON_KEYS = ('profile', 'plugin_roots', 'allowed_list', 'python', 'state_dir', 'opencode_bin', 'relay',
               'mcp_servers', 'session_env', 'ripgrep', 'ripgrep_sha256')
SHA256_HEX = re.compile(r'[0-9a-f]{64}')
# A variable name that looks like a secret: never carried into a session unless the credential mode sets it. The
# secret words match with or without an underscore before them (`APIKEY`, `PGPASSWORD`, `MYSQL_PWD`) and with words
# after them (`GITHUB_TOKEN_FILE`, `DB_PASSWORD_PATH`, `AWS_ACCESS_KEY_ID`), but not with a number after them
# (`GIT_CONFIG_KEY_0`, the none mode's command-scope reset); `PWD` and `OLDPWD`, the shells' working folders, are not
# secrets.
SECRET_NAME = re.compile(r'^(?!(?:OLD)?PWD$)(?:GH_(?!CONFIG_DIR$)|.*(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|PASSPHRASE|'
                         r'SSHPASS|PWD|CREDENTIALS?|AUTH|JWT|PEM)(?:_[A-Z][A-Z0-9]*)*$)', re.IGNORECASE)
VARIABLE_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
PROFILE_KEYS = {
    'test': COMMON_KEYS + ('test_roots',),
    'real': COMMON_KEYS + ('roots', 'forbidden_roots', 'boundary', 'owner_secrets', 'credential', 'token_file',
                           'git_global_config', 'git_system_config', 'hosts', 'model_clients', 'feedback_targets_file'),
}
RELAY_KEYS = ('upstream', 'endpoint', 'key_file', 'run_usd', 'day_usd', 'month_usd', 'model', 'max_output_tokens',
              'prices')
ROUTER = 'openrouter.ai'
# The optional lists of a model's table, and what each holds.
MODEL_LISTS = {'providers': 'company names', 'efforts': 'reasoning efforts'}
CAP = 'max_output_tokens'
PRICE_KEYS = ('input_usd_per_mtok', 'output_usd_per_mtok')
INSTALLATION = Path(__file__).resolve().parents[2]
COMMITTED_LIST = INSTALLATION / 'toolframe' / 'bridge' / 'allowed' / 'opencode.toml'


class Refused(Exception):
    """A start the launcher refuses; the message is the reason printed."""


@dataclass(frozen=True)
class Relay:
    upstream: str | None
    run_usd: float
    day_usd: float
    month_usd: float
    endpoint: str | None
    key_file: Path | None
    model: str = DEFAULT_MODEL
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS
    # model id -> (USD per million input tokens, USD per million output tokens)
    prices: dict = field(default_factory=dict)
    # model id -> its own output cap, for a model whose table has one
    output_caps: dict = field(default_factory=dict)
    # model id -> the companies a router may send it to
    providers: dict = field(default_factory=dict)
    # model id -> the reasoning efforts it takes
    efforts: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Policy:
    path: Path
    sha256: str
    profile: str
    relay: Relay
    plugin_roots: tuple[Path, ...]
    allowed_list: Path
    python: Path
    opencode_bin: Path
    state_dir: Path | None
    test_roots: tuple[Path, ...] = ()
    roots: tuple[Path, ...] = ()
    # The policy's own roots, where a call narrowed them to its one folder.
    wide_roots: tuple[Path, ...] = ()
    forbidden_roots: tuple[Path, ...] = ()
    boundary: str | None = None
    owner_secrets: tuple[Path, ...] = ()
    credential: str | None = None
    token_file: Path | None = None
    git_global_config: Path | None = None
    git_system_config: Path | None = None
    hosts: tuple[str, ...] = ()
    model_clients: tuple[str, ...] = ()
    feedback_targets_file: Path | None = None
    # The plugins' MCP servers the session may use, each with the tools it may call (`('*',)` for all of them);
    # empty when the policy names none (all denied).
    mcp_servers: dict = field(default_factory=dict)
    # Names of variables taken from the launcher's environment into the session's.
    session_env: tuple[str, ...] = ()
    # The copy of ripgrep opencode's grep and glob run, and its SHA-256; None when the policy names none.
    ripgrep: Path | None = None
    ripgrep_sha256: str | None = None
    raw: dict = field(default_factory=dict, repr=False)
    # The policy file's bytes as read, the ones its hash is taken of.
    data: bytes = field(default=b'', repr=False)

    @property
    def real(self) -> bool:
        return self.profile == 'real'

    @property
    def start_roots(self) -> tuple[Path, ...]:
        """The folders a session may start in: the test roots or the roots."""
        return self.roots if self.real else self.test_roots

    @property
    def written_roots(self) -> tuple[Path, ...]:
        """Every folder some session of this policy may write in, an earlier call's too: nothing the launcher runs,
        reads or trusts may lie there."""
        return self.wide_roots or self.start_roots


def is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    if host.lower() == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host.strip('[]')).is_loopback
    except ValueError:
        return False


def is_loopback_http(url: object) -> bool:
    """Whether `url` is an `http://` URL on a loopback address."""
    if not isinstance(url, str):
        return False
    parts = urlsplit(url)
    return parts.scheme == 'http' and is_loopback_host(parts.hostname) and not parts.username


def _path(value: object, where: str, base: Path) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise Refused(f'the policy field {where} is not a path')
    path = Path(os.path.expanduser(value)) if value.startswith('~') else Path(value)
    if not path.is_absolute():
        raise Refused(f'the policy field {where} is not an absolute path: {value}')
    return Path(os.path.abspath(path))


def _paths(raw: dict, key: str, base: Path, *, required: bool = False) -> tuple[Path, ...]:
    value = raw.get(key)
    if value is None:
        if required:
            raise Refused(f'the policy has no {key}')
        return ()
    if not isinstance(value, list):
        raise Refused(f'the policy field {key} is not a list')
    return tuple(_path(item, key, base) for item in value)


def _strings(raw: dict, key: str) -> tuple[str, ...]:
    value = raw.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise Refused(f'the policy field {key} is not a list of strings')
    return tuple(value)


ALL_TOOLS = '*'
WILDCARDS = ('*', '?', '[', ']')
# opencode 2.2.5 names an MCP tool `<server>_<tool>`, each part with every character outside this set turned into
# `_` (read in its binary, not measured), and matches the permission names case-blind
PLAIN_NAME = re.compile(r'[A-Za-z0-9_-]+')


def _mcp_servers(value: object) -> dict:
    """The policy's `mcp_servers`: a table from server name to the list of its tools the session may call."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise Refused('the policy field mcp_servers is not a table of MCP server names to lists of tool names')
    found = {}
    for server, tools in value.items():
        if not server or any(mark in server for mark in WILDCARDS):
            raise Refused(f'the policy field mcp_servers names the server {server!r}, which is not a server name')
        if not PLAIN_NAME.fullmatch(server):
            raise Refused(f'the policy field mcp_servers names the server {server!r}, which holds a character '
                          'outside A-Za-z0-9_- (opencode would rewrite it, and its rules would not match)')
        if not isinstance(tools, list) or not all(isinstance(tool, str) and tool for tool in tools):
            raise Refused(f'the policy field mcp_servers.{server} is not a list of tool names')
        if not tools:
            raise Refused(f'the policy field mcp_servers.{server} lists no tool; write ["*"] to allow all of them')
        if tools != [ALL_TOOLS] and any(mark in tool for tool in tools for mark in WILDCARDS):
            raise Refused(f'the policy field mcp_servers.{server} holds a wildcard; only a lone "*" allows all of '
                          "the server's tools")
        for tool in tools:
            if tools != [ALL_TOOLS] and not PLAIN_NAME.fullmatch(tool):
                raise Refused(f'the policy field mcp_servers.{server} names the tool {tool!r}, which holds a character '
                              'outside A-Za-z0-9_- (opencode would rewrite it, and its rules would not match)')
        found[server] = tuple(tools)
    for server in found:
        for other in found:
            if other is server:
                continue
            if server.lower() == other.lower():
                raise Refused(f'the policy field mcp_servers names the servers {server!r} and {other!r}, equal up to '
                              'case; opencode matches tool names case-blind, so their rules would overlap')
            if other.lower().startswith(server.lower() + '_'):
                raise Refused(f'the policy field mcp_servers names the servers {server!r} and {other!r}: {server!r} '
                              f'followed by "_" begins {other!r}, so the rules of one would match the tools of the '
                              'other')
    return found


def _session_env(value: object) -> tuple[str, ...]:
    """The policy's `session_env`: names of variables taken from the launcher's environment."""
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(name, str) and VARIABLE_NAME.fullmatch(name)
                                              for name in value):
        raise Refused('the policy field session_env is not a list of environment variable names')
    for name in value:
        if SECRET_NAME.search(name):
            raise Refused(f'the policy field session_env names {name}, which looks like a secret; a secret never '
                          'reaches the session')
    return tuple(value)


def ripgrep_fields(raw: dict, base: Path) -> tuple[Path | None, str | None]:
    """The policy's `ripgrep` and `ripgrep_sha256`: both or neither."""
    path, digest = raw.get('ripgrep'), raw.get('ripgrep_sha256')
    if path is None and digest is None:
        return None, None
    if digest is None:
        raise Refused('the policy names ripgrep and no ripgrep_sha256 (the SHA-256 a start checks the copy against)')
    if path is None:
        raise Refused('the policy names ripgrep_sha256 and no ripgrep')
    if not isinstance(digest, str) or not SHA256_HEX.fullmatch(digest):
        raise Refused('the policy field ripgrep_sha256 is not a SHA-256 (64 lowercase hex digits)')
    return _path(path, 'ripgrep', base), digest


def start_roots_of(raw: dict, base: Path) -> tuple[Path, ...]:
    """The folders a session may start in, read from a policy's raw table: `roots` in `real`, else `test_roots`."""
    return _paths(raw, 'roots' if raw.get('profile') == 'real' else 'test_roots', base)


def ripgrep_problem(path: Path, digest: str) -> str | None:
    """Why the ripgrep copy at `path` is not the one whose SHA-256 is `digest`, or None when it is."""
    try:
        data = Path(path).read_bytes()
    except OSError as error:
        return f'the ripgrep copy {path} the policy names cannot be read: {type(error).__name__}'
    if hashlib.sha256(data).hexdigest() != digest:
        return f'the ripgrep copy {path} differs from the SHA-256 the policy records (ripgrep_sha256)'
    return None


def _usd(table: dict, key: str) -> float:
    value = table.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not value > 0:
        raise Refused(f'the policy field relay.{key} is not a positive number')
    return float(value)


def spending(path: Path, data: bytes) -> tuple[Path, dict[str, float]]:
    """The folder of the relay's ledger and the ceilings (`run`, `day`, `month`) of the policy text `data` read from
    `path`, without the rest of its checks; Refused when they cannot be read."""
    path = Path(os.path.abspath(path))
    try:
        raw = tomllib.loads(data.decode('utf-8'))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise Refused(f'the policy file {path} is not TOML: {error}') from None
    table = raw.get('relay')
    if not isinstance(table, dict):
        raise Refused('the policy has no [relay] table')
    return _state_dir(raw, path), {name: _usd(table, f'{name}_usd') for name in ('run', 'day', 'month')}


def _state_dir(raw: dict, path: Path) -> Path:
    if 'state_dir' in raw:
        return _path(raw['state_dir'], 'state_dir', path.parent)
    return path.parent / f'{path.stem}.relay-state'


def _relay(raw: dict, base: Path, profile: str) -> Relay:
    table = raw.get('relay')
    if not isinstance(table, dict):
        raise Refused('the policy has no [relay] table')
    unknown = sorted(set(table) - set(RELAY_KEYS))
    if unknown:
        raise Refused(f'the policy field relay.{unknown[0]} is not a relay field ({", ".join(RELAY_KEYS)})')
    upstream = table.get('upstream')
    if not isinstance(upstream, str) or not upstream:
        raise Refused('the policy field relay.upstream is not a URL or "none"')
    endpoint = table.get('endpoint')
    if endpoint is not None and not isinstance(endpoint, str):
        raise Refused('the policy field relay.endpoint is not a URL')
    key_file = table.get('key_file')
    none = upstream == 'none'
    if none:
        if not is_loopback_http(endpoint):
            raise Refused(f'relay.upstream is "none" and relay.endpoint {endpoint!r} is not the stub on a loopback '
                          'address')
    else:
        parts = urlsplit(upstream)
        if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username or parts.password:
            raise Refused(f'the policy field relay.upstream {upstream!r} is not an http or https URL')
        if parts.scheme == 'http' and not is_loopback_host(parts.hostname):
            raise Refused(f'relay.upstream {upstream!r} is plain http to a host that is not loopback')
        if profile == 'test' and not is_loopback_http(upstream):
            raise Refused(f'in the test profile the relay upstream {upstream!r} is not the stub on a loopback address')
        if key_file is None:
            raise Refused('the policy has a relay upstream and no relay.key_file')
    if profile == 'test' and endpoint is not None and not is_loopback_http(endpoint):
        raise Refused(f'in the test profile relay.endpoint {endpoint!r} is not the stub on a loopback address')
    model = table.get('model', DEFAULT_MODEL)
    if not isinstance(model, str) or not model:
        raise Refused('the policy field relay.model is not a model id')
    cap = _cap(table.get(CAP, DEFAULT_MAX_OUTPUT_TOKENS), f'the policy field relay.{CAP}')
    prices, lists = _prices(table.get('prices', {}))
    providers = lists['providers']
    host = '' if none else upstream
    unnamed = [name for name in prices if name not in providers]
    if is_router(host) and unnamed:
        raise Refused(f'the model {unnamed[0]!r} in relay.prices names no providers, so {ROUTER} would choose who serves '
                      "it, which may bill the account's own credits and go on after an answer is stopped; add "
                      'providers = ["<company>"] to its table')
    if not none and model not in prices and profile == 'test':
        prices[model] = TEST_STUB_PRICE
    if not none and model not in prices:
        raise Refused(f'the relay model {model!r} has no price in relay.prices; the relay refuses unpriced models')
    return Relay(
        upstream=None if none else upstream.rstrip('/'),
        run_usd=_usd(table, 'run_usd'),
        day_usd=_usd(table, 'day_usd'),
        month_usd=_usd(table, 'month_usd'),
        endpoint=endpoint.rstrip('/') if isinstance(endpoint, str) else None,
        key_file=_path(key_file, 'relay.key_file', base) if key_file is not None else None,
        model=model,
        max_output_tokens=cap,
        prices=prices,
        providers=providers,
        efforts=lists['efforts'],
        output_caps=lists[CAP],
    )


def is_router(upstream: str | None) -> bool:
    """Whether `upstream` is OpenRouter."""
    host = (urlsplit(upstream or '').hostname or '').rstrip('.')
    return host == ROUTER or host.endswith(f'.{ROUTER}')


def _cap(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise Refused(f'{name} is not a positive integer')
    return value


def _prices(table: object) -> tuple[dict, dict]:
    """Each model's price, and, by optional field, what each model that has the field gives it."""
    if not isinstance(table, dict):
        raise Refused('the policy field relay.prices is not a table of model prices')
    found, lists = {}, {name: {} for name in (*MODEL_LISTS, CAP)}
    for model, entry in table.items():
        if not isinstance(entry, dict) or set(entry) - {*MODEL_LISTS, CAP} != set(PRICE_KEYS):
            raise Refused(f'the price of {model!r} in relay.prices needs exactly {" and ".join(PRICE_KEYS)}, and '
                          f'may name its providers, its efforts and its {CAP}')
        values = []
        for key in PRICE_KEYS:
            value = entry[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                raise Refused(f'relay.prices.{model}.{key} is not a number of at least 0')
            values.append(float(value))
        found[model] = tuple(values)
        for name, what in MODEL_LISTS.items():
            if name in entry:
                names = entry[name]
                if not isinstance(names, list) or not names or not all(isinstance(n, str) and n.strip() for n in names):
                    raise Refused(f'relay.prices.{model}.{name} is not a list of {what}')
                lists[name][model] = tuple(names)
        if CAP in entry:
            lists[CAP][model] = _cap(entry[CAP], f'relay.prices.{model}.{CAP}')
    return found, lists


def default_plugin_roots(environ: dict) -> tuple[Path, ...]:
    craft = environ.get('TOOLFRAME_CRAFT_COLLECTION')
    if not craft:
        raise Refused('the policy names no plugin_roots and TOOLFRAME_CRAFT_COLLECTION is unset')
    parent = Path(craft) / 'plugins'
    try:
        found = sorted(p for p in parent.iterdir() if (p / '.claude-plugin' / 'plugin.json').is_file())
    except OSError:
        found = []
    if not found:
        raise Refused(f'no plugin folder under {parent}')
    return tuple(Path(os.path.abspath(p)) for p in found)


def read_bytes(path: Path) -> bytes:
    try:
        return Path(path).read_bytes()
    except OSError as error:
        raise Refused(f'the policy file {path} cannot be read: {type(error).__name__}') from None


def load(path: Path | str, environ: dict | None = None) -> Policy:
    environ = dict(os.environ if environ is None else environ)
    path = Path(os.path.abspath(path))
    data = read_bytes(path)
    try:
        raw = tomllib.loads(data.decode('utf-8'))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise Refused(f'the policy file {path} is not TOML: {error}') from None
    base = path.parent
    profile = raw.get('profile')
    if profile not in PROFILES:
        raise Refused(f'the policy field profile is {profile!r}, not "test" or "real"')
    unknown = sorted(set(raw) - set(PROFILE_KEYS[profile]))
    if unknown:
        raise Refused(f'the policy field {unknown[0]} is not a field of the {profile} profile')
    relay = _relay(raw, base, profile)
    plugin_roots = _paths(raw, 'plugin_roots', base) or default_plugin_roots(environ)
    allowed = raw.get('allowed_list')
    python = raw.get('python') or environ.get('TOOLFRAME_PYTHON') or sys.executable
    ripgrep, ripgrep_sha256 = ripgrep_fields(raw, base)
    common = dict(
        path=path,
        sha256=hashlib.sha256(data).hexdigest(),
        profile=profile,
        relay=relay,
        plugin_roots=plugin_roots,
        allowed_list=_path(allowed, 'allowed_list', base) if allowed is not None else COMMITTED_LIST,
        python=_path(str(python), 'python', base),
        state_dir=_state_dir(raw, path),
        mcp_servers=_mcp_servers(raw.get('mcp_servers')),
        session_env=_session_env(raw.get('session_env')),
        ripgrep=ripgrep,
        ripgrep_sha256=ripgrep_sha256,
        raw=raw,
        data=data,
    )
    if profile == 'test':
        binary = raw.get('opencode_bin') or environ.get('TOOLFRAME_OPENCODE_BIN')
        if not binary:
            raise Refused('the policy names no opencode_bin and TOOLFRAME_OPENCODE_BIN is unset')
        roots = _paths(raw, 'test_roots', base, required=True)
        if not roots:
            raise Refused('the policy field test_roots is empty')
        return Policy(**common, opencode_bin=_path(binary, 'opencode_bin', base), test_roots=roots)
    if 'boundary' not in raw:
        raise Refused('the policy has no boundary (it is required: "same-user")')
    if raw['boundary'] != BOUNDARY:
        raise Refused(f'the policy field boundary is {raw["boundary"]!r}; this launcher builds only "same-user"')
    if 'credential' not in raw:
        raise Refused('the policy has no credential (it is required: "none", "token" or "owner")')
    credential = raw['credential']
    if credential not in CREDENTIALS:
        raise Refused(f'the policy field credential is {credential!r}, not "none", "token" or "owner"')
    roots = _paths(raw, 'roots', base, required=True)
    if not roots:
        raise Refused('the policy field roots is empty')
    if 'opencode_bin' not in raw:
        raise Refused('the policy has no opencode_bin')
    if not raw.get('python'):
        raise Refused('the policy has no python (required in the real profile: its folder comes first on the '
                      "session's PATH, so the policy names it and the launcher protects it)")
    token_file = raw.get('token_file')
    if credential == 'token' and token_file is None:
        raise Refused('credential is "token" and the policy has no token_file')
    if credential == 'owner' and raw.get('git_global_config') is None:
        raise Refused('credential is "owner" and the policy has no git_global_config')
    if credential == 'owner' and raw.get('git_system_config') is None:
        raise Refused('credential is "owner" (the loopback-only test path) and the policy has no git_system_config, '
                      "so git would read this machine's system configuration and its credential helper")

    def optional(key: str) -> Path | None:
        return _path(raw[key], key, base) if raw.get(key) is not None else None

    return Policy(
        **common,
        opencode_bin=_path(raw['opencode_bin'], 'opencode_bin', base),
        roots=roots,
        forbidden_roots=_paths(raw, 'forbidden_roots', base),
        boundary=BOUNDARY,
        owner_secrets=_paths(raw, 'owner_secrets', base),
        credential=credential,
        token_file=optional('token_file') if credential == 'token' else None,
        git_global_config=optional('git_global_config'),
        git_system_config=optional('git_system_config'),
        hosts=_strings(raw, 'hosts'),
        model_clients=_strings(raw, 'model_clients'),
        feedback_targets_file=optional('feedback_targets_file'),
    )


def hash_record(path: Path) -> Path:
    return Path(str(path) + '.sha256')


def recorded_copy(path: Path) -> Path:
    return Path(str(path) + '.recorded')


def record(path: Path | str) -> Path:
    """Write the policy file's SHA-256 beside it, and a copy of what was recorded; the record written."""
    path = Path(os.path.abspath(path))
    return record_bytes(path, read_bytes(path))


def _write_fresh(path: Path, data: bytes) -> None:
    """Write `data` to a new file at `path`: a file, a hard link or a link already there is unlinked first, so the
    write never goes through it to another file."""
    path.unlink(missing_ok=True)
    with open(path, 'xb') as handle:
        handle.write(data)


def record_bytes(path: Path, data: bytes) -> Path:
    """Record `data` as the policy at `path`: its SHA-256 in `<file>.sha256`, the bytes in `<file>.recorded`. A copy
    is trusted only when its own hash is the recorded one, so a stop between the two writes leaves no trusted copy."""
    path = Path(os.path.abspath(path))
    _write_fresh(recorded_copy(path), data)
    out = hash_record(path)
    _write_fresh(out, (hashlib.sha256(data).hexdigest() + '\n').encode('ascii'))
    return out


def recorded_hash(path: Path) -> str | None:
    """The hash `<file>.sha256` records, or None when there is no record; Refused when the record cannot be read or
    holds no hash."""
    record_path = hash_record(Path(os.path.abspath(path)))
    try:
        data = record_path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise Refused(f'the policy hash record {record_path} cannot be read: {type(error).__name__}') from None
    text = data.strip()
    if not re.fullmatch(rb'[0-9a-f]{64}', text):
        raise Refused(f'the policy hash record {record_path} holds no SHA-256 (64 lowercase hex digits)')
    return text.decode('ascii')


def changed(policy: Policy) -> bool:
    """Whether a record exists and names another hash than the policy's."""
    recorded = recorded_hash(policy.path)
    return recorded is not None and recorded != policy.sha256


def shown(line: str) -> str:
    """`line` with every control and format character and every line or paragraph separator (Unicode categories Cc,
    Cf, Zl and Zp) escaped, so what the terminal shows is what the file holds: no escape sequence moves the cursor, no
    direction mark reorders the text and no separator breaks a line TOML reads as one."""
    out = []
    for char in line:
        if unicodedata.category(char) in ('Cc', 'Cf', 'Zl', 'Zp'):
            code = ord(char)
            out.append(f'\\x{code:02x}' if code < 0x100 else f'\\u{code:04x}' if code < 0x10000 else f'\\U{code:08x}')
        else:
            out.append(char)
    return ''.join(out)


def toml_lines(data: bytes) -> list[str]:
    """The lines of the policy text `data` as TOML reads them: broken at a newline (LF or CRLF) only, never at another
    separator `str.splitlines` breaks at (U+0085, U+2028, U+2029 and others), which TOML takes inside a comment."""
    lines = [line.removesuffix('\r') for line in data.decode('utf-8', errors='replace').split('\n')]
    if lines and lines[-1] == '':
        lines.pop()
    return lines


def change(path: Path, data: bytes) -> str:
    """What changed since the policy was recorded, as a unified diff of the recorded copy and `data`. The copy is used
    only when its hash is the recorded one; otherwise (no record, no copy, or a copy that does not match) the whole
    file is shown as added, saying why. Lines are TOML's (`toml_lines`); control and format characters and line
    separators are escaped on both sides. A change no line shows (line endings alone) is said in words."""
    path = Path(os.path.abspath(path))
    new = [shown(line) for line in toml_lines(data)]
    recorded = recorded_hash(path)
    old: list[str] = []
    try:
        copy = recorded_copy(path).read_bytes()
    except OSError:
        copy = None
    if recorded is None:
        before = f'{path.name} (no record: the whole file is shown)'
    elif copy is None:
        before = f'{path.name} (no copy of the recorded policy is kept: the whole file is shown)'
    elif hashlib.sha256(copy).hexdigest() != recorded:
        before = (f'{path.name} (the kept copy does not match the recorded hash, so it is not shown: the whole file '
                  'is shown)')
    else:
        old = [shown(line) for line in toml_lines(copy)]
        before = f'{path.name} (as recorded)'
    lines = list(difflib.unified_diff(old, new, fromfile=before, tofile=f'{path.name} (now)', lineterm=''))
    if not lines:
        lines = [f'--- {before}', f'+++ {path.name} (now)',
                 'the two differ only in line endings or in bytes the diff does not show']
    return '\n'.join(lines) + '\n'


def check_recorded(policy: Policy) -> None:
    """The policy's hash against its record: required in `real`, checked in `test` when a record exists."""
    record_path = hash_record(policy.path)
    recorded = recorded_hash(policy.path)
    if recorded is None:
        if policy.real:
            raise Refused(f'the policy hash is not recorded ({record_path}); run record-policy')
        return
    if recorded != policy.sha256:
        raise Refused(f'the policy file differs from its recorded hash ({record_path})')


def read_profile(path: Path, data: bytes) -> str:
    """The `profile` of the policy text `data` read from `path`, without the rest of its checks; Refused when it is
    not TOML. The caller passes the bytes it read, so the profile and whatever it does with the text come from one
    read of the file."""
    try:
        raw = tomllib.loads(data.decode('utf-8'))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise Refused(f'the policy file {path} is not TOML: {error}') from None
    profile = raw.get('profile')
    if profile not in PROFILES:
        raise Refused(f'the policy field profile is {profile!r}, not "test" or "real"')
    return profile
