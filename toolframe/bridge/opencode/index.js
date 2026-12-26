// The typed bridge's opencode plugin (promise form, `{id, setup}`). It types each tool call by the bridge's type
// table and hands the calls of watched types, the completed calls, the root session's prompts and the session events
// (a session's start, the end of its turn, each model step's calls) to the bridge's runner, which runs the listed
// Claude Code hook entries as their plugins publish them. README.md beside this file states the install shape, the
// options and the losses. This file keeps setup, the options, the plan and one
// registration of every opencode point the adapter uses, each dispatching to a module: `events/` holds the
// handlers, `lib/` the runner calls, the root lookup and the launch check, and `content.js` content delivery.
//
// - options (`ctx.options`): `plugin_roots`, `data_folder`, `python` (an absolute interpreter path), `allowed_list`;
//   the launcher's `launch_token`, `real_guard`, `forbidden_roots`, `allowed_roots`, `protected_paths`,
//   `model_clients`, `config_shell` and `env_shell`; and, in test homes only, `test_default_timeout_s`,
//   `test_control`, `test_no_launcher` and `test_margin_s`. At setup the plugin first asks `lib/launch.js` whether the launch is
//   sound, then writes the options to `<data_folder>/bridge-options.json`, once, and runs the runner's `plan`; if
//   the launch check, setup or `plan` fails, every tool call throws, and the prompt hook does nothing (a throw there
//   is opencode 2.2.5's HTTP 500); a setup failure is written to the bridge log as a `setup-failed` line;
// - the files the plan is built from (the options file, the list, the type table and each plugin root's
//   `.claude-plugin/plugin.json`) are kept by their SHA-256 at setup; the runner reads them again on every call, so
//   before each runner call, and again after it answers, the plugin reads them again too, and a file that changed
//   after setup is a runner failure: the call is refused until the file is restored (`lib/runner_call.js`);
// - typing: a tool is known exactly when the plan lists it in `known_tools`; a known tool's profile is the one the
//   type table's row for the plan's opencode version gives it. That row must list every tool the plan lists, or
//   every call throws;
// - the runner is `<bridge folder>/runner.py`, started as `<python> -I -B runner.py <command> --options <options
//   file>`, never through a shell, with the bridge folder as its working folder. The plugin waits for it as long as
//   the largest timeout of the plan's entries for the call's event and type, plus 30 s (30 s with no such entry;
//   the test option `test_margin_s` replaces the 30 s); past that it kills the runner's process tree and throws;
// - `execute.before` (`events/pre.js`), `execute.after` (`events/post.js`) and the session's `prompt` hook
//   (`events/prompt.js`) carry the hook entries; with the guard option `real_guard` true, every call of a typed tool
//   goes to the runner's `pre` whatever the list watches;
// - the session's `context` hook (`events/context.js`: the compaction's SessionStart wait and PostToolBatch, then
//   `content.onContext`), `experimental.idle` (`events/idle.js`: PostToolBatch for the last step, then Stop), the bus
//   subscription (`events/session.js`: the compaction's SessionStart), `shell.create.before` (`lib/launch.js`'s
//   `onShellCreate`, then `content.onShellCreate`) and the skill, command, agent and MCP transforms
//   (`content.register`) are registered where the context offers them; the transforms after the plan, since the
//   content read they start is synchronous and would otherwise run while the plan's deadline runs;
// - the copied shell rule's inputs are opencode's config key, which a plugin cannot read, and `SHELL` in the plugin
//   process; when the options hold the launcher's `config_shell` and `env_shell` and `lib/launch.js` accepts the
//   launch token, those two values are the inputs instead;
// - the root session: `parentID` is walked through `ctx.session.get` (`lib/roots.js`).
import { appendFileSync, mkdirSync, writeFileSync } from "node:fs";
import { isAbsolute, join, resolve } from "node:path";
import * as content from "./content.js";
import { onContext } from "./events/context.js";
import { onIdle } from "./events/idle.js";
import { onExecuteAfter } from "./events/post.js";
import { onExecuteBefore } from "./events/pre.js";
import { onPrompt } from "./events/prompt.js";
import { note, onBusEvent } from "./events/session.js";
import * as launch from "./lib/launch.js";
import { createRoots } from "./lib/roots.js";
import {
  BRIDGE, TABLE, TAG, createRunner, fingerprint, isObject, marginOf, readTable, text,
} from "./lib/runner_call.js";

const OPTION_KEYS = ["plugin_roots", "data_folder", "python", "allowed_list", "test_default_timeout_s", "test_control",
  "test_no_launcher", "launch_token", "real_guard", "forbidden_roots", "allowed_roots", "protected_paths",
  "model_clients", "config_shell", "env_shell", "test_margin_s"];
const SHELL_SOURCE = "config_shell: not readable by a plugin, whose context has no config domain; "
  + "env_shell: process.env.SHELL in the plugin process, the empty string when unset";
const LAUNCH_SHELL_SOURCE = "config_shell and env_shell: the launcher's options of the same names, with the launch "
  + "token accepted";
const TRANSFORMS = ["skill", "command", "agent", "mcp"];

// The context of the last plugin set up, for `sendPrompt`.
let promptContext = null;

// Send a prompt to a session as the adapter's own. The third argument names its origin: `{origin: "plugin",
// commandLine}` for a command's expansion, no origin for `adapter`, and any other origin is recorded as `plugin`.
// The prompt is recorded in the process's pending list first (`events/prompt.js`), so the session's prompt hook
// gives its entries that origin and, for a command's expansion, the command line as `prompt`.
export const sendPrompt = async (sessionID, promptText, extra = {}) => {
  if (!promptContext) throw new Error(`${TAG} no plugin has set up, so no prompt can be sent`);
  const { recordPending } = await import("./events/prompt.js");
  recordPending(sessionID, promptText, extra);
  return promptContext.session.prompt({ sessionID, text: promptText });
};

const planProblem = (plan) => {
  if (plan.ok !== true) return `the plan failed: ${typeof plan.error === "string" ? plan.error : "it is not ok"}`;
  for (const key of ["entries", "watched_types", "known_tools", "unfilled_watched_types"]) {
    if (!Array.isArray(plan[key])) return `the plan's answer has no list ${key}`;
  }
  for (const entry of plan.entries) {
    if (!isObject(entry) || typeof entry.event !== "string" || !Array.isArray(entry.types)
      || typeof entry.timeout_s !== "number" || !Number.isFinite(entry.timeout_s)) {
      return "the plan's answer holds an entry without its event, types and timeout";
    }
  }
  return null;
};

// The launch check's answer (awaited) as a problem's text, or null when the launch is sound; a throw or a rejected
// promise is a problem.
const launchProblem = async (options) => {
  let answer;
  try {
    answer = await launch.checkLaunch(options);
  } catch (error) {
    return `the launch check failed: ${text(error)}`;
  }
  if (isObject(answer) && answer.ok === true) return null;
  const reason = isObject(answer) && typeof answer.reason === "string" ? answer.reason : "it did not answer ok";
  return `the launch check refused the session: ${reason}`;
};

// The copied shell rule's inputs: the launcher's options when it gave both and its token is accepted, else what the
// plugin reads itself. The token answer is awaited; a throw or a rejected promise is a refusal.
const shellInputsOf = async (options) => {
  const given = (typeof options.config_shell === "string" || options.config_shell === null)
    && typeof options.env_shell === "string";
  let accepted = false;
  if (given) {
    try {
      accepted = (await launch.acceptsLaunchToken(options)) === true;
    } catch {
      accepted = false;
    }
  }
  if (given && accepted) {
    return { config_shell: options.config_shell, env_shell: options.env_shell, source: LAUNCH_SHELL_SOURCE };
  }
  return {
    config_shell: null,
    env_shell: typeof process.env.SHELL === "string" ? process.env.SHELL : "",
    source: SHELL_SOURCE,
  };
};

export default {
  id: "toolframe-bridge",
  async setup(ctx) {
    promptContext = ctx;
    const options = isObject(ctx?.options) ? ctx.options : {};
    const directory = typeof ctx?.location?.directory === "string" ? ctx.location.directory : null;
    const version = typeof ctx?.app?.version === "string" && ctx.app.version ? ctx.app.version : null;
    const versionSource = version !== null ? "ctx.app.version"
      : "ctx.app.version, which the plugin context did not give as a string";
    const shellInputs = await shellInputsOf(options);
    const data = options.data_folder;
    const bridge = {
      ctx, options, directory, version, python: options.python, data, sendPrompt, marginS: marginOf(options),
      optionsFile: typeof data === "string" ? join(data, "bridge-options.json") : null,
      state: { failure: null, plan: null, typed: {}, guarded: [] },
      roots: new Map(),
      // Root session ids whose last prompt was not recorded, kept whether or not their mark could be written.
      unrecorded: new Set(),
      // Per session, the end of its last prompt run, which the next prompt of that session waits for.
      promptRuns: new Map(),
    };
    bridge.envelope = (event, root) => ({
      event,
      agent_folder: directory,
      harness_version: version,
      harness_version_source: versionSource,
      shell_inputs: shellInputs,
      root_session_id: root ? root.id : null,
      root_lookup: root ? root.lookup : "not-needed",
    });
    bridge.log = (command, event, root, callId, tool) => {
      const line = {
        time: new Date().toISOString(), source: "plugin", command,
        native_session_id: isObject(event) ? event.sessionID ?? null : null,
        root_session_id: root ? root.id : null, root_lookup: root ? root.lookup : null,
        call_id: callId ?? null, tool: tool ?? null, type: null, entries: [], decision: null,
        losses: bridge.state.plan?.losses ?? [], refusals: [], test_options: bridge.state.plan?.test_options ?? {},
      };
      try {
        appendFileSync(join(data, "bridge-log.jsonl"), JSON.stringify(line) + "\n");
      } catch {
        // The log is evidence beside the decision; losing a line changes no decision.
      }
    };
    Object.assign(bridge, createRunner(bridge), createRoots(bridge));
    bridge.fail = () => {
      throw new Error(`${TAG} ${bridge.state.failure}; every call is refused`);
    };
    bridge.profileOf = (tool) => {
      const typed = bridge.state.typed;
      const spec = Object.hasOwn(typed, tool) ? typed[tool] : null;
      return isObject(spec) && typeof spec.profile === "string" ? spec.profile : null;
    };
    bridge.budgetMs = (eventName, profile) => {
      let largest = 0;
      for (const entry of bridge.state.plan.entries) {
        if (entry.event !== eventName) continue;
        if (eventName !== "UserPromptSubmit" && !entry.types.includes(profile)) continue;
        largest = Math.max(largest, entry.timeout_s);
      }
      return Math.round((largest + bridge.marginS) * 1000);
    };

    const prepare = async () => {
      const refused = await launchProblem(options);
      if (refused) return refused;
      if (typeof bridge.python !== "string" || !isAbsolute(bridge.python)) {
        return "the option python is not an absolute interpreter path";
      }
      if (typeof data !== "string" || !isAbsolute(data)) return "the option data_folder is not an absolute folder";
      try {
        mkdirSync(data, { recursive: true });
        const kept = {};
        for (const key of OPTION_KEYS) if (key in options) kept[key] = options[key];
        writeFileSync(bridge.optionsFile, JSON.stringify(kept));
      } catch (error) {
        return `the options file ${bridge.optionsFile} could not be written: ${text(error)}`;
      }
      // The files the plan is built from, as the runner reads them (a relative path from the bridge folder, its
      // working folder). Every later runner call first checks that none of them changed.
      const guarded = [bridge.optionsFile, TABLE];
      if (typeof options.allowed_list === "string") guarded.push(resolve(BRIDGE, options.allowed_list));
      for (const root of Array.isArray(options.plugin_roots) ? options.plugin_roots : []) {
        if (typeof root === "string") guarded.push(resolve(BRIDGE, root, ".claude-plugin", "plugin.json"));
      }
      bridge.state.guarded = guarded.map((path) => [path, fingerprint(path)]);
      const plan = await bridge.runRunner("plan", bridge.envelope(null, null), bridge.marginS * 1000);
      const problem = planProblem(plan);
      if (problem) return problem;
      const table = await readTable(bridge.python, bridge.marginS);
      // A tool is known exactly when the plan lists it; its profile is the one the table's row for the plan's
      // version gives. The row may list more tools than the plan, never fewer. With no row for that version no tool
      // is typed, and a plan that still lists a known tool is refused as one the row does not list.
      const planVersion = plan.harness_version;
      const row = typeof planVersion === "string" && Array.isArray(table.version)
        ? table.version.find((r) => isObject(r) && r.opencode === planVersion) ?? null : null;
      const rowKnown = row && Array.isArray(row.known) ? row.known : [];
      const missing = plan.known_tools.filter((tool) => !rowKnown.includes(tool));
      if (missing.length) {
        return `the plan lists known tools that the type table's row for opencode ${planVersion ?? "(no version)"} `
          + `does not list: ${missing.join(", ")}`;
      }
      bridge.state.plan = plan;
      bridge.state.typed = row && isObject(row.typed) ? row.typed : {};
      return null;
    };

    bridge.ready = prepare().then((failure) => {
      bridge.state.failure = failure;
    }, (error) => {
      const message = text(error);
      bridge.state.failure = message.startsWith(TAG) ? message.slice(TAG.length + 1) : message;
    }).then(() => {
      // The launcher's canary reads the reason from here: a throw only reaches opencode.
      if (bridge.state.failure) note(bridge, "setup-failed", null, null, { reason: bridge.state.failure });
    });

    await ctx.tool.hook("execute.before", (event) => onExecuteBefore(bridge, event));
    await ctx.tool.hook("execute.after", (event) => onExecuteAfter(bridge, event));
    await ctx.session.hook("prompt", (event) => onPrompt(bridge, event));
    await ctx.session.hook("context", async (event) => {
      await onContext(bridge, event);
      await content.onContext(event, bridge);
    });
    await ctx.session.hook("experimental.idle", (event) => onIdle(bridge, event));
    if (typeof ctx.shell?.hook === "function") {
      await ctx.shell.hook("create.before", async (event) => {
        await launch.onShellCreate(event, bridge);
        await content.onShellCreate(event, bridge);
      });
    }
    if (typeof ctx.event?.subscribe === "function") {
      (async () => {
        try {
          for await (const event of ctx.event.subscribe({ signal: new AbortController().signal })) {
            await onBusEvent(bridge, event);
          }
        } catch {
          // A subscription that ends or fails delivers no more compaction events; a compaction after that runs no
          // SessionStart with the source `compact`.
        }
      })();
    }
    await bridge.ready;
    // After the plan: the first transform's callback reads the content synchronously, which blocks every timer of
    // the plugin, the plan's deadline included.
    for (const domain of TRANSFORMS) {
      if (typeof ctx[domain]?.transform === "function") {
        await ctx[domain].transform((editor) => content.register(domain, editor, bridge));
      }
    }
  },
};
