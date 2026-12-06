// The bridge path's opencode bridge (promise form, `{id, setup}`): it runs engineering-discipline's PreToolUse
// entries, as the plugin's own hooks file holds them, on opencode's `execute.before`, the only hook it uses, and reads
// no other plugin's hooks. The mappings are stated in README.md beside this file; in short:
//
// - the plugin's root is the plugin option `root`, an absolute path the session's opencode config gives
//   (`{"package": <this folder>, "options": {"root": ...}}`); its data folder is the option `data`, else
//   `<root>/.plugin-data`. In each entry's command and arguments `${CLAUDE_PLUGIN_ROOT}` and `${CLAUDE_PLUGIN_DATA}`
//   are expanded to them, and the entry's process gets both as environment variables;
// - the hooks file is read once, at the plugin's setup, from `<root>/hooks/hooks.json`;
// - a group's `matcher` is a regular expression read whole against the Claude Code name of the tool: opencode's
//   `bash` and `shell` are Claude Code's `Bash` (opencode 2.2.5 runs a `bash` call as `shell`), and any other tool
//   keeps its own name;
// - each entry gets on stdin a Claude Code-shaped payload: `hook_event_name` `PreToolUse`, `session_id` (the event's
//   `sessionID`), `tool_name`, `tool_input` (the event's `input`, as given), `tool_use_id` (the event's `id`), `cwd`
//   (the plugin context's `location.directory`), and the harness marker `harness: "opencode"`; Claude Code's other
//   fields, which opencode does not supply, are left out. The process runs in that `cwd`;
// - exit 0 lets the call through, and its output is not read; exit 2 is a throw with stderr as the reason; any
//   other end (a spawn failure, another exit code, a run past the entry's `timeout`, an entry of a type other than
//   `command`, a hooks file that cannot be read) is a failure, thrown with a text that begins
//   `[toolframe hook-bridge]` unless the option `throw_on_failure` is false (a paired control);
// - the matching entries run in sequence, in the hooks file's order, and the first block ends the call.
//
// The option `trace`, when given, names a file to which the bridge appends one JSON line per entry it runs.
import { spawn } from "node:child_process";
import { appendFileSync, mkdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

const TAG = "[toolframe hook-bridge]";
const TOOL_NAMES = { bash: "Bash", shell: "Bash" };
const DEFAULT_TIMEOUT_S = 60;

const run = (argv, input, options, timeoutMs) =>
  new Promise((resolve) => {
    const started = Date.now();
    let child;
    try {
      child = spawn(argv[0], argv.slice(1), { ...options, stdio: ["pipe", "pipe", "pipe"], windowsHide: true });
    } catch (error) {
      resolve({ spawnError: String(error?.message ?? error), ms: Date.now() - started });
      return;
    }
    let stdout = "";
    let stderr = "";
    let done = false;
    const finish = (result) => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      resolve({ ...result, stdout, stderr, ms: Date.now() - started });
    };
    const timer = setTimeout(() => {
      try {
        child.kill();
      } catch {
        // The process has ended already; the timeout stands.
      }
      finish({ timedOut: true });
    }, timeoutMs);
    child.stdout.on("data", (chunk) => (stdout += chunk));
    child.stderr.on("data", (chunk) => (stderr += chunk));
    child.on("error", (error) => finish({ spawnError: String(error?.message ?? error) }));
    child.on("close", (code) => finish({ code }));
    child.stdin.on("error", () => {});
    child.stdin.end(input);
  });

// The groups of the hooks file's PreToolUse entries, or the failure that stops every call.
const readHooks = (root) => {
  if (typeof root !== "string" || !root) {
    return { failure: `${TAG} the plugin option root is not set, so engineering-discipline's hooks file cannot be read` };
  }
  const file = join(root, "hooks", "hooks.json");
  try {
    const groups = JSON.parse(readFileSync(file, "utf8"))?.hooks?.PreToolUse ?? [];
    return { groups: Array.isArray(groups) ? groups : [] };
  } catch (error) {
    return { failure: `${TAG} the hooks file ${file} could not be read: ${String(error?.message ?? error)}` };
  }
};

const matches = (matcher, toolName) => {
  if (matcher === undefined || matcher === "" || matcher === "*") return true;
  try {
    return new RegExp(`^(?:${matcher})$`).test(toolName);
  } catch {
    return false;
  }
};

const expand = (value, root, data) =>
  String(value).split("${CLAUDE_PLUGIN_ROOT}").join(root).split("${CLAUDE_PLUGIN_DATA}").join(data);

// What one entry's run says: {deny: reason}, {failure: text}, or {} to let the call through.
const read = (result, timeoutMs) => {
  if (result.spawnError) return { failure: `${TAG} the hook command did not start: ${result.spawnError}` };
  if (result.timedOut) return { failure: `${TAG} the hook command ran past its ${timeoutMs} ms timeout` };
  const stderr = result.stderr.trim();
  if (result.code === 0) return {};
  if (result.code === 2) return { deny: stderr || `${TAG} the hook command exited 2 with no reason` };
  return { failure: `${TAG} the hook command exited ${result.code}, which is not a decision: ${stderr.slice(-400)}` };
};

export default {
  id: "toolframe-hook-bridge",
  async setup(ctx) {
    const directory = ctx.location?.directory ?? null;
    const options = ctx.options ?? {};
    const root = options.root;
    const data = typeof options.data === "string" && options.data ? options.data
      : typeof root === "string" && root ? join(root, ".plugin-data") : "";
    const throwOnFailure = options.throw_on_failure !== false;
    const trace = options.trace;
    const hooks = readHooks(root);
    const note = (line) => {
      if (!trace) return;
      try {
        appendFileSync(trace, JSON.stringify(line) + "\n");
      } catch {
        // The trace is evidence beside the session's logs; losing it changes no decision.
      }
    };

    await ctx.tool.hook("execute.before", async (event) => {
      const toolName = TOOL_NAMES[event?.tool] ?? String(event?.tool ?? "");
      const base = { id: event?.id ?? null, tool: event?.tool ?? null, command: event?.input?.command ?? null };
      if (hooks.failure) {
        note({ ...base, failure: hooks.failure, thrown: throwOnFailure });
        if (throwOnFailure) throw new Error(hooks.failure);
        return;
      }
      const payload = {
        hook_event_name: "PreToolUse",
        session_id: event?.sessionID,
        tool_name: toolName,
        tool_input: event?.input,
        tool_use_id: event?.id,
        cwd: directory,
        harness: "opencode",
      };
      for (const group of hooks.groups) {
        if (!matches(group?.matcher, toolName)) continue;
        for (const entry of group?.hooks ?? []) {
          let answer;
          let result = {};
          let argv = null;
          const timeoutMs = Math.round((Number(entry?.timeout) || DEFAULT_TIMEOUT_S) * 1000);
          if (entry?.type !== "command") {
            answer = { failure: `${TAG} a PreToolUse entry of type ${entry?.type} cannot run here` };
          } else {
            if (data) {
              try {
                mkdirSync(data, { recursive: true });
              } catch {
                // A data folder that cannot be made is the entry's to find; the bridge decides nothing on it.
              }
            }
            const env = { ...process.env, CLAUDE_PLUGIN_ROOT: root, CLAUDE_PLUGIN_DATA: data };
            const spawnOptions = { cwd: directory ?? undefined, env };
            if (Array.isArray(entry.args)) {
              argv = [expand(entry.command, root, data), ...entry.args.map((a) => expand(a, root, data))];
            } else {
              argv = [expand(entry.command, root, data)];
              spawnOptions.shell = true;
            }
            result = await run(argv, JSON.stringify(payload), spawnOptions, timeoutMs);
            answer = read(result, timeoutMs);
          }
          const thrown = Boolean(answer.deny || (answer.failure && throwOnFailure));
          note({
            ...base, entry: argv, code: result.code ?? null, ms: result.ms ?? null,
            spawn_error: result.spawnError ?? null, timed_out: Boolean(result.timedOut), deny: answer.deny ?? null,
            failure: answer.failure ?? null, thrown, payload,
          });
          if (answer.deny) throw new Error(answer.deny);
          if (answer.failure && throwOnFailure) throw new Error(answer.failure);
        }
      }
    });
  },
};
