"""The launcher's policy file: every field the two profiles require, the relay's endpoint rules, the recorded hash."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.launcher.helpers import ROOT, write_policy
from toolframe.launcher import policy
from toolframe.launcher.policy import Refused

ENV = {'TOOLFRAME_OPENCODE_BIN': ROOT + '/Users/me/bin/opencode.exe', 'TOOLFRAME_PYTHON': ROOT + '/Users/me/python.exe'}


def roots(tmp_path: Path) -> list[str]:
    from tests.launcher.helpers import plugin_root

    return [str(plugin_root(tmp_path / 'plugins', 'demo'))]


def make_test_policy(tmp_path: Path, **fields) -> Path:
    base = {'profile': 'test', 'test_roots': [str(tmp_path / 'probes')], 'plugin_roots': roots(tmp_path)}
    return write_policy(tmp_path / 'policy.toml', {**base, **fields})


def real_policy(tmp_path: Path, relay: dict | None = None, **fields) -> Path:
    base = {'profile': 'real', 'roots': [str(tmp_path / 'daily')], 'forbidden_roots': [str(tmp_path / 'docs')],
            'boundary': 'same-user', 'credential': 'none', 'opencode_bin': ROOT + '/Users/me/bin/opencode.exe',
            'plugin_roots': roots(tmp_path), 'python': ROOT + '/Users/me/python/python.exe'}
    return write_policy(tmp_path / 'policy.toml', {**base, **fields}, relay)


def test_a_test_policy_loads(tmp_path):
    found = policy.load(make_test_policy(tmp_path), ENV)
    assert found.profile == 'test' and not found.real
    assert found.relay.upstream is None and found.relay.endpoint == 'http://127.0.0.1:9'
    assert found.opencode_bin == Path(ROOT + '/Users/me/bin/opencode.exe')
    assert found.allowed_list == policy.COMMITTED_LIST


@pytest.mark.parametrize('profile', ['production', None, 'Real'])
def test_a_profile_other_than_test_or_real_is_refused(tmp_path, profile):
    with pytest.raises(Refused, match='profile'):
        policy.load(make_test_policy(tmp_path, profile=profile), ENV)


def test_a_test_policy_without_test_roots_is_refused(tmp_path):
    with pytest.raises(Refused, match='test_roots'):
        policy.load(make_test_policy(tmp_path, test_roots=None), ENV)


@pytest.mark.parametrize('endpoint', ['http://example.invalid:9', 'https://127.0.0.1:9', None, 'http://10.0.0.1:9'])
def test_relay_none_with_an_endpoint_that_is_not_the_loopback_stub_is_refused(tmp_path, endpoint):
    path = write_policy(tmp_path / 'policy.toml', {'profile': 'test', 'test_roots': [str(tmp_path)],
                                                   'plugin_roots': roots(tmp_path)},
                        {'upstream': 'none', 'endpoint': endpoint})
    with pytest.raises(Refused, match='loopback'):
        policy.load(path, ENV)


def test_a_test_relay_whose_upstream_is_not_the_loopback_stub_is_refused(tmp_path):
    path = write_policy(tmp_path / 'policy.toml', {'profile': 'test', 'test_roots': [str(tmp_path)],
                                                   'plugin_roots': roots(tmp_path)},
                        {'upstream': 'https://provider.example.invalid/api', 'key_file': str(tmp_path / 'key')})
    with pytest.raises(Refused, match='test profile'):
        policy.load(path, ENV)


def test_a_test_relay_pointed_at_the_loopback_stub_loads(tmp_path):
    path = write_policy(tmp_path / 'policy.toml', {'profile': 'test', 'test_roots': [str(tmp_path)],
                                                   'plugin_roots': roots(tmp_path)},
                        {'upstream': 'http://127.0.0.1:7', 'key_file': str(tmp_path / 'key'),
                         'prices': {'stub-model': {'input_usd_per_mtok': 1.0, 'output_usd_per_mtok': 2.0}}})
    assert policy.load(path, ENV).relay.upstream == 'http://127.0.0.1:7'


@pytest.mark.parametrize('key', ['run_usd', 'day_usd', 'month_usd'])
def test_each_ceiling_is_required_and_positive(tmp_path, key):
    path = write_policy(tmp_path / 'policy.toml', {'profile': 'test', 'test_roots': [str(tmp_path)],
                                                   'plugin_roots': roots(tmp_path)}, {key: 0})
    with pytest.raises(Refused, match=key):
        policy.load(path, ENV)


def test_a_real_policy_loads(tmp_path):
    found = policy.load(real_policy(tmp_path), ENV)
    assert found.real and found.credential == 'none' and found.boundary == 'same-user'


@pytest.mark.parametrize('field', ['boundary', 'credential'])
def test_a_real_policy_without_boundary_or_credential_is_refused(tmp_path, field):
    with pytest.raises(Refused, match=f'no {field}'):
        policy.load(real_policy(tmp_path, **{field: None}), ENV)


@pytest.mark.parametrize('boundary', ['separate-user', 'separate_user', 'Same-User', ''])
def test_any_boundary_but_same_user_is_refused(tmp_path, boundary):
    with pytest.raises(Refused, match='boundary'):
        policy.load(real_policy(tmp_path, boundary=boundary), ENV)


def test_a_credential_outside_the_three_modes_is_refused(tmp_path):
    with pytest.raises(Refused, match='credential'):
        policy.load(real_policy(tmp_path, credential='ssh'), ENV)


def test_token_mode_without_a_token_file_is_refused(tmp_path):
    with pytest.raises(Refused, match='token_file'):
        policy.load(real_policy(tmp_path, credential='token'), ENV)


def test_a_real_policy_with_an_upstream_and_no_key_file_is_refused(tmp_path):
    with pytest.raises(Refused, match='key_file'):
        policy.load(real_policy(tmp_path, relay={'upstream': 'https://provider.example.invalid/api'}), ENV)


def test_a_real_policy_without_opencode_bin_is_refused(tmp_path):
    with pytest.raises(Refused, match='opencode_bin'):
        policy.load(real_policy(tmp_path, opencode_bin=None), ENV)


def test_record_policy_writes_the_sha256_beside_the_file(tmp_path):
    path = real_policy(tmp_path)
    written = policy.record(path)
    assert written == Path(str(path) + '.sha256')
    found = policy.load(path, ENV)
    assert written.read_text(encoding='ascii').strip() == found.sha256
    policy.check_recorded(found)


def test_a_policy_whose_hash_differs_from_the_record_is_refused(tmp_path):
    path = real_policy(tmp_path)
    policy.record(path)
    path.write_text(path.read_text(encoding='utf-8') + '\n# changed\n', encoding='utf-8')
    with pytest.raises(Refused, match='differs from its recorded hash'):
        policy.check_recorded(policy.load(path, ENV))


def test_a_real_policy_with_no_recorded_hash_is_refused(tmp_path):
    with pytest.raises(Refused, match='not recorded'):
        policy.check_recorded(policy.load(real_policy(tmp_path), ENV))


def test_a_test_policy_with_no_record_passes_the_hash_check(tmp_path):
    policy.check_recorded(policy.load(make_test_policy(tmp_path), ENV))


def test_without_plugin_roots_the_craft_collection_plugins_are_the_default(tmp_path):
    from tests.launcher.helpers import plugin_root

    craft = tmp_path / 'craft'
    for name in ('a', 'b'):
        plugin_root(craft / 'plugins', name)
    (craft / 'plugins' / 'not-a-plugin').mkdir()
    found = policy.load(make_test_policy(tmp_path, plugin_roots=None), {**ENV, 'TOOLFRAME_CRAFT_COLLECTION': str(craft)})
    assert [p.name for p in found.plugin_roots] == ['a', 'b']


@pytest.mark.parametrize('url, loopback', [('http://127.0.0.1:9', True), ('http://localhost:9', True),
                                           ('http://[::1]:9', True), ('http://127.5.0.1:9', True),
                                           ('https://127.0.0.1:9', False), ('http://example.invalid', False),
                                           ('http://u:p@127.0.0.1:9', False), (None, False)])
def test_loopback_http(url, loopback):
    assert policy.is_loopback_http(url) is loopback


# ---- review round: owner mode, unknown keys, prices, the state folder


def test_owner_mode_without_git_system_config_is_refused(tmp_path):
    with pytest.raises(Refused, match='git_system_config'):
        policy.load(real_policy(tmp_path, credential='owner', git_global_config=str(tmp_path / 'g')), ENV)


@pytest.mark.parametrize('profile', ['test', 'real'])
def test_an_unknown_top_level_key_is_refused_in_each_profile(tmp_path, profile):
    path = (make_test_policy if profile == 'test' else real_policy)(tmp_path, credentail='none')
    with pytest.raises(Refused, match='credentail'):
        policy.load(path, ENV)


def test_a_real_only_key_in_a_test_policy_is_refused(tmp_path):
    with pytest.raises(Refused, match='forbidden_roots'):
        policy.load(make_test_policy(tmp_path, forbidden_roots=[str(tmp_path / 'docs')]), ENV)


def test_an_unknown_relay_key_is_refused(tmp_path):
    with pytest.raises(Refused, match='relay.reserve'):
        policy.load(write_policy(
            tmp_path / 'policy.toml', {'profile': 'test', 'test_roots': [str(tmp_path / 'probes')],
                                       'plugin_roots': roots(tmp_path)}, {'reserve': 0.1}), ENV)


def test_a_real_upstream_whose_model_has_no_price_is_refused(tmp_path):
    relay = {'upstream': 'https://provider.example.invalid/api', 'key_file': str(tmp_path / 'outside' / 'k')}
    with pytest.raises(Refused, match='price'):
        policy.load(real_policy(tmp_path, relay=relay), ENV)


def test_an_unpriced_model_on_the_test_stub_takes_the_fixed_stub_price(tmp_path):
    # The test profile reaches only the loopback stub, so nothing can be spent; a positive price keeps a ceiling of 0
    # refusing the first request.
    relay = {'upstream': 'http://127.0.0.1:9', 'endpoint': None, 'key_file': str(tmp_path / 'k')}
    found = policy.load(write_policy(
        tmp_path / 'policy.toml', {'profile': 'test', 'test_roots': [str(tmp_path / 'probes')],
                                   'plugin_roots': roots(tmp_path)}, relay), ENV)
    assert found.relay.prices == {policy.DEFAULT_MODEL: policy.TEST_STUB_PRICE}
    assert all(price > 0 for price in policy.TEST_STUB_PRICE)


def test_prices_and_the_output_cap_load(tmp_path):
    relay = {'upstream': 'http://127.0.0.1:9', 'endpoint': None, 'key_file': str(tmp_path / 'k'),
             'max_output_tokens': 1000,
             'prices': {'stub-model': {'input_usd_per_mtok': 3.0, 'output_usd_per_mtok': 15.0}}}
    found = policy.load(write_policy(tmp_path / 'policy.toml', {'profile': 'test', 'test_roots': [str(tmp_path / 'p')],
                                                                'plugin_roots': roots(tmp_path)}, relay), ENV)
    assert found.relay.prices == {'stub-model': (3.0, 15.0)} and found.relay.max_output_tokens == 1000


def routed(tmp_path: Path, upstream: str, *models: dict) -> policy.Relay:
    """The relay of a policy with one priced model for each of `models`, the fields beside its price."""
    prices = {f'a/{n}': {'input_usd_per_mtok': 1.0, 'output_usd_per_mtok': 1.0, **more} for n, more in enumerate(models)}
    table = {'upstream': upstream, 'run_usd': 1, 'day_usd': 1, 'month_usd': 1, 'key_file': str(tmp_path / 'k'),
             'model': 'a/0', 'prices': prices}
    return policy._relay({'relay': table}, tmp_path, 'real')


@pytest.mark.parametrize('host', ['openrouter.ai', 'OpenRouter.AI', 'openrouter.ai.', 'eu.openrouter.ai',
                                  'openrouter.ai:443'])
def test_with_a_router_each_model_needs_its_providers(tmp_path, host):
    one, two = {'providers': ['one']}, {'providers': ['two', 'three']}
    with pytest.raises(policy.Refused, match="'a/1' in relay.prices names no providers.*add providers = "):
        routed(tmp_path, f'https://{host}/api', one, {})
    assert routed(tmp_path, f'https://{host}/api', one, two).providers == {'a/0': ('one',), 'a/1': ('two', 'three')}


def test_another_upstream_needs_no_providers_and_keeps_those_named(tmp_path):
    found = routed(tmp_path, 'https://notopenrouter.ai/api', {}, {'providers': ['one']})
    assert found.providers == {'a/1': ('one',)} and set(found.prices) == {'a/0', 'a/1'}


@pytest.mark.parametrize('bad', ['one', [], [''], [' '], [1], {'only': ['one']}])
def test_providers_that_are_not_names_are_refused(tmp_path, bad):
    with pytest.raises(policy.Refused, match='relay.prices.a/0.providers is not a list of company names'):
        routed(tmp_path, 'https://provider.invalid', {'providers': bad})


def test_the_state_folder_defaults_beside_the_policy(tmp_path):
    found = policy.load(make_test_policy(tmp_path), ENV)
    assert found.state_dir == tmp_path / 'policy.relay-state'


# ---- the MCP servers a policy allows, each with the tools it may use


@pytest.mark.parametrize('profile', ['test', 'real'])
def test_without_mcp_servers_no_server_is_allowed(tmp_path, profile):
    path = make_test_policy(tmp_path) if profile == 'test' else real_policy(tmp_path)
    assert policy.load(path, ENV).mcp_servers == {}


@pytest.mark.parametrize('profile', ['test', 'real'])
def test_mcp_servers_maps_each_allowed_server_to_its_allowed_tools_in_each_profile(tmp_path, profile):
    table = {'convoy': ['convoy_gate', 'convoy_status'], 'fathom': ['*']}
    path = make_test_policy(tmp_path, mcp_servers=table) if profile == 'test' else real_policy(tmp_path,
                                                                                             mcp_servers=table)
    assert policy.load(path, ENV).mcp_servers == {'convoy': ('convoy_gate', 'convoy_status'), 'fathom': ('*',)}


@pytest.mark.parametrize('value', [['convoy'], 'convoy', {'convoy': 'convoy_gate'}, {'convoy': [1]},
                                   {'convoy': ['']}])
def test_mcp_servers_that_is_not_a_table_of_tool_lists_is_refused(tmp_path, value):
    with pytest.raises(Refused, match=r'mcp_servers(\.\S+)? is not a (table|list of tool names)'):
        policy.load(make_test_policy(tmp_path, mcp_servers=value), ENV)


def test_an_mcp_server_with_an_empty_tool_list_is_refused_naming_it(tmp_path):
    with pytest.raises(Refused, match='convoy.*no tool'):
        policy.load(make_test_policy(tmp_path, mcp_servers={'convoy': []}), ENV)


@pytest.mark.parametrize('tools', [['*', 'convoy_gate'], ['convoy_*'], ['convoy?']])
def test_a_wildcard_other_than_a_lone_star_is_refused(tmp_path, tools):
    with pytest.raises(Refused, match='convoy'):
        policy.load(make_test_policy(tmp_path, mcp_servers={'convoy': tools}), ENV)


# ---- names opencode would rewrite, or whose rules would overlap another server's (opencode names a server's tool
# `<server>_<tool>`, each part with every character outside [A-Za-z0-9_-] turned into `_`, and matches case-blind)

@pytest.mark.parametrize('server', ['my.server', 'my server', 'my/srv', 'srv:1', 'ação'])
def test_a_server_name_outside_the_plain_characters_is_refused_naming_it(tmp_path, server):
    with pytest.raises(Refused, match=re.escape(repr(server)) + '.*A-Za-z0-9_-'):
        policy.load(make_test_policy(tmp_path, mcp_servers={server: ['echo']}), ENV)


@pytest.mark.parametrize('tool', ['echo.x', 'echo x', 'echo/x'])
def test_a_tool_name_outside_the_plain_characters_is_refused_naming_it(tmp_path, tool):
    with pytest.raises(Refused, match=re.escape(repr(tool)) + '.*A-Za-z0-9_-'):
        policy.load(make_test_policy(tmp_path, mcp_servers={'convoy': [tool]}), ENV)


@pytest.mark.parametrize('table', [{'a': ['b_c'], 'a_b': ['x']}, {'a_b': ['x'], 'a': ['*']}, {'A': ['*'], 'a_b': ['x']},
                                   {'a': ['*'], 'A_B': ['x']}])
def test_a_server_name_that_with_an_underscore_prefixes_another_is_refused_naming_both(tmp_path, table):
    short, long = sorted(table, key=len)
    with pytest.raises(Refused, match=f'{re.escape(repr(short))}.*{re.escape(repr(long))}|'
                                      f'{re.escape(repr(long))}.*{re.escape(repr(short))}'):
        policy.load(make_test_policy(tmp_path, mcp_servers=table), ENV)


def test_two_server_names_equal_up_to_case_are_refused_naming_both(tmp_path):
    with pytest.raises(Refused, match="'Convoy'.*'convoy'|'convoy'.*'Convoy'"):
        policy.load(make_test_policy(tmp_path, mcp_servers={'Convoy': ['*'], 'convoy': ['convoy_gate']}), ENV)


def test_plain_server_and_tool_names_that_do_not_overlap_load(tmp_path):
    table = {'a': ['b_c'], 'ab': ['x'], 'a-b': ['y'], 'convoy_2': ['gate-1', 'status_x'], 'b_a': ['*']}
    found = policy.load(make_test_policy(tmp_path, mcp_servers=table), ENV).mcp_servers
    assert found == {k: tuple(v) for k, v in table.items()}


def test_a_real_policy_without_python_is_refused(tmp_path):
    with pytest.raises(Refused, match='python'):
        policy.load(real_policy(tmp_path, python=None), ENV)


def test_a_test_policy_without_python_takes_the_variable(tmp_path):
    assert policy.load(make_test_policy(tmp_path), ENV).python == Path(ROOT + '/Users/me/python.exe')
