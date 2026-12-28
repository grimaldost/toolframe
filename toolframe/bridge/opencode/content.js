// Content delivery of Claude Code plugins: skills, commands, agents, MCP servers and output styles. The plugin
// calls `register` from each of opencode's skill, command, agent and MCP transforms, `onContext` from the `context`
// hook and `onShellCreate` from `shell.create.before`. README.md beside this file writes the losses.
//
// - The content is the runner's `content` answer (`content.py`), asked once per plugin instance, synchronously, the
//   first time any of the three needs it: opencode calls a transform's callback and does not wait for a promise it
//   returns, so every edit is made before `register` returns. The runner reads `<data_folder>/content-options.json`,
//   which holds the plugin roots, the data folder, the list and the interpreter from the plugin's options. The
//   plugin registers the transforms after its plan, so this read never runs while the plan's deadline runs; the
//   content log line says when the read started (`started`) and how long it took (`ms`).
// - `${CLAUDE_PLUGIN_ROOT}` and `${CLAUDE_PLUGIN_DATA}` are expanded in every registered text to the plugin's root
//   and its data folder (`<data_folder>/plugins/<name>`, as its hook entries get it), with forward slashes.
// - Skills: id and name `<plugin>:<skill>`, the path of the `SKILL.md` in the plugin folder, the body;
//   `disable-model-invocation: true` becomes `autoinvoke: false` (left out of the model's list, still loaded by id).
// - Commands: `<plugin>:<command>`, and the bare name too when no other loaded plugin has a command of that name; an
//   `argument-hint` is folded into the description. Running one expands its arguments by Claude Code's rules
//   (`expandArguments`) and sends the result through the plugin's `sendPrompt` with origin `plugin` and the
//   command line as it was run; that is the only way content reaches a hook entry. The origin is `plugin`, not
//   `command`: any client of opencode's server API can run a command, so its arguments are no proof of the person.
// - Agents: id the agent's name, mode `subagent`, its description, the body as `system`; a tool list becomes
//   permissions (deny everything, then allow each tool `TOOL_MAP` maps); a model alias becomes a model through the
//   option `agent_models` (`{"<alias>": "<provider>/<model>"}`); a temperature is set on the agent's requests from
//   the `context` hook; effort and unmapped tools are written losses. An agent name two plugins share fails setup.
// - MCP servers: set by name with `codemode: false`, a command server as `local` (its command and arguments, its
//   environment plus the two plugin variables), a URL server as `remote`. With the launcher's option `mcp_servers`,
//   only the servers it names are set, and each other server is a written loss; without it, every server is set.
//   With the launcher's option `mcp_startup_ms`, each server set carries it as `timeout.startup`: opencode applies
//   the `mcp.timeout` of its configuration only to the servers that configuration declares.
// - Output styles: a style with `keep-coding-instructions: true` is pushed as a system part on every request, the
//   main agent's and subagents'; any other style is a written loss.
// - Shells: with exactly one plugin root, the two variables are set in `shell.create.before`; with several, neither,
//   since the event names no call to choose a root by.
// Every loss and failure of the content is logged once, in a plugin line with the command `content`.
import { spawnSync } from "node:child_process";
import { appendFileSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { isAbsolute, join } from "node:path";
import { BRIDGE, PYTHON_FLAGS, RUNNER, TAG, isObject, text } from "./lib/runner_call.js";

const CONTENT_OPTIONS = "content-options.json";
const OPTION_KEYS = ["plugin_roots", "data_folder", "allowed_list", "python"];
const CONTENT_TIMEOUT_MS = 30000;
// The runner's answer carries every plugin body; Node's default buffer (1 MiB) would cut a large one.
const CONTENT_MAX_BUFFER = 64 * 1024 * 1024;
// Claude Code's tool names to opencode 2.2.5's tool ids, for an agent's tool list.
export const TOOL_MAP = {
  Read: "read", Grep: "grep", Glob: "glob", Bash: "shell", Edit: "edit", Write: "write", WebFetch: "webfetch",
  WebSearch: "websearch", Task: "subagent",
};
const EDITOR_METHOD = { skill: "add", command: "add", agent: "update", mcp: "set" };

const slashed = (path) => String(path).replace(/\\/g, "/");
// A missing description stays missing rather than becoming the text "undefined".
const expandVariables = (value, root, data) => (typeof value !== "string" ? value
  : value.replaceAll("${CLAUDE_PLUGIN_ROOT}", root).replaceAll("${CLAUDE_PLUGIN_DATA}", data));
const stripLeadingBlank = (body) => String(body ?? "").replace(/^(?:[ \t]*\r?\n)+/, "");

// The arguments split into words, a double-quoted run of text being one word without its quotes.
export const splitArguments = (args) => {
  const words = [];
  let current = "";
  let quoted = false;
  let started = false;
  for (const char of String(args ?? "")) {
    if (char === '"') {
      quoted = !quoted;
      started = true;
    } else if (!quoted && /\s/.test(char)) {
      if (started) words.push(current);
      current = "";
      started = false;
    } else {
      current += char;
      started = true;
    }
  }
  if (started) words.push(current);
  return words;
};

// The argument names a command declares in its frontmatter `arguments`: a list, or one space-separated string.
const argumentNames = (declared) => {
  const items = Array.isArray(declared) ? declared : typeof declared === "string" ? declared.split(/\s+/) : [];
  return items.filter((name) => typeof name === "string" && /^[A-Za-z_]\w*$/.test(name));
};

const escapeRegExp = (value) => value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

// A command's template with its arguments expanded by Claude Code's rules: `$ARGUMENTS` is the argument text as
// typed, quotes kept; `$0`, `$1`, ... and `$ARGUMENTS[0]`, `$ARGUMENTS[1]`, ... are its words counted from 0, and one
// with no word stays as written; `$<name>`, for a name the command declares in its frontmatter `arguments`, is the
// word at that name's position, or nothing. A single backslash right before one of these placeholders yields it with
// a literal `$` (`\$1.00` is `$1.00`); a backslash before any other `$` stays, and with two backslashes both stay and
// the placeholder expands. A template with no unescaped placeholder gets the arguments as a final line
// `ARGUMENTS: <args>`, when there are any.
export const expandArguments = (template, args, names = []) => {
  const given = String(args ?? "").trim();
  const words = splitArguments(given);
  const declared = argumentNames(names);
  // The longest name first, so `$issue_id` is not read as `$issue`; a name ends where no name character follows.
  const alternatives = [...declared].sort((a, b) => b.length - a.length).map(escapeRegExp);
  // With no declared name the name group is one that never matches, so the groups keep their positions.
  const named = alternatives.length ? `(${alternatives.join("|")})(?!\\w)` : "((?!))";
  const placeholder = new RegExp(`(\\\\*)\\$(?:ARGUMENTS\\[(\\d+)\\]|(ARGUMENTS)|(\\d+)|${named})`, "g");
  let unescaped = 0;
  const body = String(template ?? "").replace(placeholder, (whole, slashes, indexed, all, positional, name) => {
    if (slashes.length === 1) return whole.slice(1);
    unescaped += 1;
    if (all !== undefined) return slashes + given;
    if (name !== undefined) return slashes + (words[declared.indexOf(name)] ?? "");
    const word = words[Number(indexed ?? positional)];
    return word === undefined ? whole : slashes + word;
  });
  return !unescaped && given ? `${body.replace(/\s+$/, "")}\n\nARGUMENTS: ${given}` : body;
};

const logContent = (bridge, losses, detail) => {
  if (typeof bridge.data !== "string" || !isAbsolute(bridge.data)) return;
  const line = {
    time: new Date().toISOString(), source: "plugin", command: "content", native_session_id: null,
    root_session_id: null, root_lookup: null, call_id: null, tool: null, type: null, entries: [], decision: null,
    losses, refusals: [], test_options: bridge.state?.plan?.test_options ?? {}, content: detail,
  };
  try {
    mkdirSync(bridge.data, { recursive: true });
    appendFileSync(join(bridge.data, "bridge-log.jsonl"), JSON.stringify(line) + "\n");
  } catch {
    // The log is evidence beside the content; losing a line changes nothing delivered.
  }
};

// Fail the plugin's setup with `reason`, as a failed plan does: every later call is refused.
const failSetup = (bridge, reason) => {
  const fail = () => {
    if (bridge.state && !bridge.state.failure) bridge.state.failure = reason;
  };
  fail();
  bridge.ready = Promise.resolve(bridge.ready).then(fail, fail);
};

// The runner's `content` answer, asked synchronously.
const askRunner = (bridge) => {
  const options = isObject(bridge.options) ? bridge.options : {};
  // As the plugin's setup refuses them: a relative path would resolve against wherever opencode runs.
  if (typeof bridge.python !== "string" || !isAbsolute(bridge.python)) {
    throw new Error("the option python is not an absolute interpreter path");
  }
  if (typeof bridge.data !== "string" || !isAbsolute(bridge.data)) {
    throw new Error("the option data_folder is not an absolute folder");
  }
  mkdirSync(bridge.data, { recursive: true });
  const file = join(bridge.data, CONTENT_OPTIONS);
  const kept = {};
  for (const key of OPTION_KEYS) if (key in options) kept[key] = options[key];
  writeFileSync(file, JSON.stringify(kept));
  const done = spawnSync(bridge.python, [...PYTHON_FLAGS, RUNNER, "content", "--options", file], {
    cwd: BRIDGE, env: process.env, input: "{}", encoding: "utf8", windowsHide: true, shell: false,
    // `contentTimeoutMs` is a test seam on the bridge object; the plugin never sets it.
    timeout: bridge.contentTimeoutMs ?? CONTENT_TIMEOUT_MS, maxBuffer: CONTENT_MAX_BUFFER,
  });
  if (done.error) throw new Error(`the runner's content did not run: ${text(done.error)}`);
  if (done.status !== 0) throw new Error(`the runner's content exited ${done.status ?? done.signal}`);
  const answer = JSON.parse(done.stdout);
  if (!isObject(answer) || answer.ok !== true || !Array.isArray(answer.plugins)) {
    throw new Error(`the runner's content failed: ${isObject(answer) ? answer.error : "no object"}`);
  }
  return answer.plugins;
};

const modelOf = (alias, table) => {
  if (typeof alias !== "string" || !isObject(table)) return null;
  const target = table[alias];
  if (typeof target !== "string" || !target.includes("/")) return null;
  const [providerID, ...rest] = target.split("/");
  return { providerID, id: rest.join("/") };
};

const mcpConfig = (config, root, data) => {
  // Arguments and environment values reach the server as text, numbers included.
  const expand = (value) => expandVariables(String(value), root, data);
  const expandMap = (map) => Object.fromEntries(Object.entries(isObject(map) ? map : {})
    .map(([key, value]) => [key, expand(value)]));
  if (typeof config.command === "string") {
    const args = Array.isArray(config.args) ? config.args.map(expand) : [];
    return {
      type: "local", command: [expand(config.command), ...args],
      environment: { ...expandMap(config.env), CLAUDE_PLUGIN_ROOT: root, CLAUDE_PLUGIN_DATA: data },
      codemode: false,
    };
  }
  if (typeof config.url === "string") {
    return { type: "remote", url: expand(config.url), headers: expandMap(config.headers), codemode: false };
  }
  return null;
};

// What every domain registers, built once from the runner's answer.
const build = (plugins, bridge) => {
  const losses = [];
  const found = { skills: [], commands: [], agents: [], mcp: [], styles: [], roots: [], failure: null };
  const bareCount = new Map();
  for (const plugin of plugins) {
    for (const command of plugin.commands) bareCount.set(command.command, (bareCount.get(command.command) ?? 0) + 1);
  }
  const agentOwner = new Map();
  const serverOwner = new Map();
  // The launcher's option `mcp_servers` names the servers the session may use; a value that is not a list names
  // none. Without the option (a test session without the launcher) every server is registered.
  const options = isObject(bridge.options) ? bridge.options : {};
  const allowedServers = !("mcp_servers" in options) ? null
    : Array.isArray(options.mcp_servers) ? options.mcp_servers : [];
  const startupMs = Number.isInteger(options.mcp_startup_ms) && options.mcp_startup_ms > 0
    ? options.mcp_startup_ms : null;
  for (const plugin of plugins) {
    const root = slashed(plugin.root);
    const data = slashed(plugin.data);
    const expand = (value) => expandVariables(value, root, data);
    found.roots.push({ name: plugin.name, root, data });
    for (const problem of plugin.problems) losses.push(`${plugin.name}: ${problem}`);
    for (const skill of plugin.skills) {
      const id = `${plugin.name}:${skill.skill}`;
      const info = { id, name: id, description: expand(skill.description), path: skill.path,
        content: expand(skill.body) };
      if (skill.disable_model_invocation) info.autoinvoke = false;
      found.skills.push(info);
    }
    for (const command of plugin.commands) {
      const description = command.argument_hint
        ? `${expand(command.description)} (arguments: ${expand(command.argument_hint)})` : expand(command.description);
      const template = expand(stripLeadingBlank(command.body));
      const names = [`${plugin.name}:${command.command}`];
      if (bareCount.get(command.command) === 1) names.push(command.command);
      const argumentsDeclared = argumentNames(command.frontmatter?.arguments);
      for (const name of names) found.commands.push({ name, description, template, argumentsDeclared });
    }
    for (const agent of plugin.agents) {
      if (agentOwner.has(agent.name)) {
        found.failure = `the agent name ${agent.name} is declared by both plugin ${agentOwner.get(agent.name)} and `
          + `plugin ${plugin.name}, so the content cannot be registered`;
        continue;
      }
      agentOwner.set(agent.name, plugin.name);
      const tools = Array.isArray(agent.tools) ? agent.tools : null;
      const mapped = tools ? tools.filter((tool) => Object.hasOwn(TOOL_MAP, tool)).map((tool) => TOOL_MAP[tool]) : [];
      for (const tool of tools ?? []) {
        if (!Object.hasOwn(TOOL_MAP, tool)) losses.push(`the agent ${agent.name}'s tool ${tool} has no opencode tool`);
      }
      if (agent.effort) losses.push(`the agent ${agent.name}'s effort ${agent.effort} is not delivered`);
      const model = modelOf(agent.model, bridge.options?.agent_models);
      if (agent.model && agent.model !== "inherit" && !model) {
        losses.push(`the agent ${agent.name}'s model ${agent.model} has no entry in the option agent_models`);
      }
      found.agents.push({ id: agent.name, description: expand(agent.description),
        system: expand(stripLeadingBlank(agent.body)),
        tools: tools ? mapped : null, model, temperature: agent.temperature });
    }
    for (const server of plugin.mcp_servers) {
      if (allowedServers && !allowedServers.includes(server.name)) {
        losses.push(`the MCP server ${server.name} of ${plugin.name} is left out: the launcher's option mcp_servers `
          + "does not name it, so opencode denies it");
        continue;
      }
      if (serverOwner.has(server.name)) {
        losses.push(`the MCP server ${server.name} of ${plugin.name} is left out: ${serverOwner.get(server.name)} `
          + "declares one of that name");
        continue;
      }
      const config = mcpConfig(server.config, root, data);
      if (!config) {
        losses.push(`the MCP server ${server.name} of ${plugin.name} has neither a command nor a URL`);
        continue;
      }
      if (startupMs) config.timeout = { startup: startupMs };
      serverOwner.set(server.name, plugin.name);
      found.mcp.push([server.name, config]);
    }
    for (const style of plugin.output_styles) {
      if (style.keep_coding_instructions) found.styles.push(expand(stripLeadingBlank(style.body)).trim());
      else losses.push(`the output style ${style.name} of ${plugin.name} replaces the coding instructions, which `
        + "the adapter does not do, so it is not delivered");
    }
  }
  return { found, losses };
};

// The content of this plugin instance, read once.
const loaded = (bridge) => {
  if (bridge.content) return bridge.content;
  let plugins = [];
  const losses = [];
  const started = new Date();
  try {
    plugins = askRunner(bridge);
  } catch (error) {
    losses.push(`${TAG} no content is delivered: ${text(error)}`);
  }
  const ms = Date.now() - started.getTime();
  let built;
  try {
    built = build(plugins, bridge);
  } catch (error) {
    built = build([], bridge);
    losses.push(`${TAG} no content is delivered: the runner's answer cannot be read: ${text(error)}`);
  }
  bridge.content = built.found;
  if (built.found.failure) failSetup(bridge, built.found.failure);
  logContent(bridge, [...losses, ...built.losses, ...(built.found.failure ? [built.found.failure] : [])], {
    skills: built.found.skills.length, commands: built.found.commands.length, agents: built.found.agents.length,
    mcp_servers: built.found.mcp.length, output_styles: built.found.styles.length,
    started: started.toISOString(), ms,
  });
  return bridge.content;
};

const commandOf = (command, bridge) => ({
  name: command.name,
  description: command.description,
  execute: async (input) => {
    const args = typeof input?.prompt?.text === "string" ? input.prompt.text.trim() : "";
    const expanded = expandArguments(command.template, args, command.argumentsDeclared);
    const commandLine = args ? `/${command.name} ${args}` : `/${command.name}`;
    await bridge.sendPrompt(input?.sessionID, expanded, { origin: "plugin", commandLine });
  },
});

const agentEdit = (spec) => (agent) => {
  agent.description = spec.description;
  agent.mode = "subagent";
  agent.system = spec.system;
  if (spec.model) agent.model = spec.model;
  if (spec.tools) {
    if (!Array.isArray(agent.permissions)) agent.permissions = [];
    agent.permissions.push({ action: "*", resource: "*", effect: "deny" });
    for (const tool of spec.tools) agent.permissions.push({ action: tool, resource: "*", effect: "allow" });
  }
};

// `domain` is one of "skill", "command", "agent" and "mcp"; `editor` is what opencode's transform hands over. Every
// edit is made before this returns (no await comes first).
export const register = async (domain, editor, bridge) => {
  try {
    const method = EDITOR_METHOD[domain];
    if (!method) return;
    const content = loaded(bridge);
    if (typeof editor?.[method] !== "function") {
      logContent(bridge, [`the ${domain} transform's editor has no ${method}, so no ${domain} is registered`], null);
      return;
    }
    if (domain === "skill") for (const info of content.skills) editor.add({ ...info });
    if (domain === "command") for (const command of content.commands) editor.add(commandOf(command, bridge));
    if (domain === "agent") for (const agent of content.agents) editor.update(agent.id, agentEdit(agent));
    if (domain === "mcp") for (const [name, config] of content.mcp) editor.set(name, structuredClone(config));
  } catch (error) {
    logContent(bridge, [`${TAG} the ${domain} registration failed: ${text(error)}`], null);
  }
};

const agentIdOf = (event) => (isObject(event?.agent) ? event.agent.id : event?.agent);

export const onContext = async (event, bridge) => {
  if (!isObject(event) || !bridge.content) return;
  const content = bridge.content;
  if (Array.isArray(event.system)) {
    for (const style of content.styles) event.system.push({ type: "text", text: style });
  }
  const id = agentIdOf(event);
  const agent = content.agents.find((spec) => spec.id === id);
  if (agent && typeof agent.temperature === "number" && isObject(event.options)) {
    event.options.temperature = agent.temperature;
  }
};

// The plugin's name and data folder for a root, from the content when it was read, else from its manifest.
const rootOf = (bridge, rootText) => {
  const known = bridge.content?.roots?.find((entry) => entry.root === slashed(rootText));
  if (known) return known;
  const manifest = JSON.parse(readFileSync(join(rootText, ".claude-plugin", "plugin.json"), "utf8"));
  return { name: manifest.name, root: slashed(rootText), data: slashed(join(bridge.data, "plugins", manifest.name)) };
};

export const onShellCreate = async (event, bridge) => {
  if (!isObject(event) || !isObject(event.env)) return;
  const roots = Array.isArray(bridge.options?.plugin_roots) ? bridge.options.plugin_roots : [];
  if (roots.length === 1 && typeof roots[0] === "string" && typeof bridge.data === "string") {
    try {
      const { root, data } = rootOf(bridge, roots[0]);
      event.env.CLAUDE_PLUGIN_ROOT = root;
      event.env.CLAUDE_PLUGIN_DATA = data;
      return;
    } catch {
      // A root whose manifest cannot be read gets neither variable.
    }
  }
  delete event.env.CLAUDE_PLUGIN_ROOT;
  delete event.env.CLAUDE_PLUGIN_DATA;
};
