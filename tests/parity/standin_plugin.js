// A stand-in opencode adapter for the parity tests: a plugin that keeps the adapter contract for every event the
// fixture plugins use, so the parity replay's classes can be shown to pass against it and to fail against a broken
// copy of it. It runs the listed entries itself (no runner), writes the runner's log lines to the data folder, and
// delivers context by the contract's routes: the prompt route appends `<hook-context entry="...">` blocks to the
// prompt text, the session route puts an instruction entry under the entry's key (`keyOf`), a Stop block or context
// continues through `ctx.session.synthetic`, and a step's batch runs at the next `context` hook or at idle.
// Each line a broken copy replaces ends with a `// break:` marker.
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { appendFileSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { basename, join } from "node:path";

const SUFFIX = { PreToolUse: "pre", PostToolUse: "post", UserPromptSubmit: "prompt", SessionStart: "session-start",
  Stop: "stop", PostToolBatch: "post-tool-batch" };
const COMMAND = { PreToolUse: "pre", PostToolUse: "post", UserPromptSubmit: "prompt", SessionStart: "session-start",
  Stop: "stop", PostToolBatch: "batch" };
const TOOL = { shell: "Bash", write: "Write", edit: "Edit" };

// The adapter's key of one entry and source: opencode 2.2.5 takes no slash in it.
const keyOf = (id, source) => ["toolframe", id.toLowerCase().replaceAll("/", ".").replace(/[^a-z0-9._-]/gu, "-"),
  createHash("sha256").update(id).digest("hex").slice(0, 8), source].join(".");

const readList = (path) => {
  const rows = [];
  let current = null;
  for (const line of readFileSync(path, "utf8").split(/\r?\n/u)) {
    if (line === "[[row]]") {
      current = {};
      rows.push(current);
    } else if (current) {
      const match = /^(\w+) = (.*)$/u.exec(line);
      if (match) current[match[1]] = JSON.parse(match[2]);
    }
  }
  return rows;
};

const readEntries = (root) => {
  const meta = JSON.parse(readFileSync(join(root, ".claude-plugin", "plugin.json"), "utf8"));
  const hooks = JSON.parse(readFileSync(join(root, "hooks", "hooks.json"), "utf8")).hooks ?? {};
  const found = [];
  for (const [event, groups] of Object.entries(hooks)) {
    for (const group of groups) {
      for (const item of group.hooks ?? []) {
        const script = [...(item.args ?? [])].reverse().find((arg) => arg.endsWith(".py")) ?? item.command;
        const stem = basename(script).replace(/\.py$/u, "");
        found.push({ id: `${meta.name}/${stem}-${SUFFIX[event]}`, plugin: meta.name, version: meta.version, root,
          event, matcher: group.matcher ?? "", command: item.command, args: item.args ?? [],
          timeout: item.timeout ?? 60 });
      }
    }
  }
  return found;
};

const ending = (entry, done) => {
  const result = { entry: entry.id, ending: "failure", exit_code: done.status, reason: "", context: null,
    continue: null };
  const stdout = (done.stdout ?? "").toString();
  const stderr = (done.stderr ?? "").toString();
  if (done.status === 2) {
    result.ending = "deny";
    result.reason = stderr.trim();
    if (entry.event === "Stop") result.continue = result.reason;
    return result;
  }
  if (done.status !== 0) {
    result.reason = `exited ${done.status}`;
    return result;
  }
  result.ending = "no-opinion";
  let answer = null;
  let parsed = false;
  try {
    answer = stdout.trim() ? JSON.parse(stdout) : null;
    parsed = answer !== null;
  } catch {
    parsed = false;
  }
  const specific = answer && typeof answer === "object" ? answer.hookSpecificOutput ?? {} : {};
  if (entry.event === "PreToolUse") {
    if (specific.permissionDecision === "deny" || answer?.decision === "block") {
      result.ending = "deny";
      result.reason = specific.permissionDecisionReason ?? answer?.reason ?? "denied";
    }
    return result;
  }
  if (entry.event === "UserPromptSubmit" || entry.event === "SessionStart") {
    if (parsed && typeof answer === "object") result.context = specific.additionalContext ?? null;
    else if (stdout.trim()) result.context = stdout.trim();
    return result;
  }
  if (entry.event === "Stop") {
    if (answer?.decision === "block") result.continue = String(answer.reason ?? "");
    else if (typeof specific.additionalContext === "string") result.continue = specific.additionalContext;
    return result;
  }
  return result;
};

export default {
  id: "parity-standin",
  async setup(ctx) {
    const options = ctx.options;
    const data = options.data_folder;
    const directory = ctx.location.directory;
    mkdirSync(data, { recursive: true });
    const rows = readList(options.allowed_list);
    const entries = options.plugin_roots.flatMap(readEntries).filter((entry) => rows.some(
      (row) => row.entry === entry.id && row.plugin_version === entry.version));
    const typesOf = (entry) => rows.find((row) => row.entry === entry.id)?.types ?? [];
    writeFileSync(join(data, "last-plan.json"), JSON.stringify({
      ok: true, harness_version: ctx.app.version, losses: [], refusals: [], test_options: {},
      entries: entries.map((entry) => ({ entry: entry.id, event: entry.event, types: typesOf(entry),
        timeout_s: entry.timeout })),
    }));
    const log = (command, callId, endings, decision = null) => appendFileSync(join(data, "bridge-log.jsonl"),
      JSON.stringify({ source: "runner", command, call_id: callId, entries: endings, decision, refusals: [] }) + "\n");
    const run = (event, subject, body, profile) => entries.filter((entry) => {
      if (entry.event !== event) return false;
      if (event === "PreToolUse" || event === "PostToolUse") return typesOf(entry).includes(profile);
      if (event === "SessionStart") return !entry.matcher || new RegExp(`^(?:${entry.matcher})$`, "u").test(subject);
      return true;
    }).map((entry) => {
      const store = join(data, "plugins", entry.plugin);
      mkdirSync(store, { recursive: true });
      const expand = (value) => value.replaceAll("${CLAUDE_PLUGIN_ROOT}", entry.root)
        .replaceAll("${CLAUDE_PLUGIN_DATA}", store);
      const done = spawnSync(entry.command, entry.args.map(expand), { input: JSON.stringify(body), cwd: directory,
        env: { ...process.env, CLAUDE_PLUGIN_ROOT: entry.root, CLAUDE_PLUGIN_DATA: store }, timeout: entry.timeout * 1000 });
      return ending(entry, done);
    });
    const rootOf = async (sessionID) => {
      let id = sessionID;
      for (let i = 0; i < 10; i++) {
        const info = await ctx.session.get({ sessionID: id });
        if (!info?.parentID) return id;
        id = info.parentID;
      }
      return id;
    };
    const seen = new Set();
    const steps = new Map();
    const compactions = new Map();
    const continued = new Map();
    const toolCall = (event) => ({ tool_name: TOOL[event.tool] ?? event.tool, tool_input: event.input,
      tool_use_id: event.id });
    const sessionStart = async (sessionID, source, callId) => {
      const body = { session_id: sessionID, hook_event_name: "SessionStart", cwd: directory, source };
      const endings = run("SessionStart", source, body);
      for (const item of endings) {
        if (item.context !== null) {
          await ctx.session.instructions.entry.put({ sessionID, key: keyOf(item.entry, source), value: item.context }); // break: session route
        }
      }
      log("session-start", callId, endings);
    };
    const runBatches = async (sessionID) => {
      for (const [messageID, calls] of steps) {
        if (calls.sessionID !== sessionID) continue;
        steps.delete(messageID);
        const body = { session_id: sessionID, hook_event_name: "PostToolBatch", cwd: directory,
          tool_calls: calls.items };
        log("batch", messageID, run("PostToolBatch", null, body)); // break: batch
      }
    };

    await ctx.tool.hook("execute.before", async (event) => {
      if (event.tool !== "shell") return;
      const root = await rootOf(event.sessionID);
      const body = { session_id: root, hook_event_name: "PreToolUse", cwd: directory, ...toolCall(event) };
      const endings = run("PreToolUse", null, body, "shell");
      const denying = endings.filter((item) => item.ending !== "no-opinion");
      log("pre", event.id, endings, denying.length ? "deny" : "none");
      if (denying.length) throw new Error(denying.map((item) => item.reason).join("; ")); // break: deny
    });
    await ctx.tool.hook("execute.after", async (event) => {
      const root = await rootOf(event.sessionID);
      const step = steps.get(event.messageID) ?? { sessionID: root, items: [] };
      const text = event.result?.content?.[0]?.text ?? event.error?.message ?? "";
      step.items.push({ ...toolCall(event), tool_response: text });
      steps.set(event.messageID, step);
      if (event.tool !== "shell") return;
      const output = event.result?.output ?? {};
      const body = { session_id: root, hook_event_name: "PostToolUse", cwd: directory, ...toolCall(event),
        tool_response: output.exit === 0 ? { stdout: output.output === "(no output)" ? "" : output.output }
          : output.output };
      log("post", event.id, run("PostToolUse", null, body, "shell")); // break: post
    });
    await ctx.session.hook("prompt", async (event) => {
      const info = await ctx.session.get({ sessionID: event.sessionID });
      if (info?.parentID) return;
      if (!seen.has(event.sessionID)) {
        seen.add(event.sessionID);
        const history = await ctx.session.context({ sessionID: event.sessionID });
        await sessionStart(event.sessionID, history.length ? "resume" : "startup", event.messageID); // break: source
      }
      const raw = event.prompt.text;
      const prompt = raw.length >= 2 && raw.startsWith('"') && raw.endsWith('"') ? raw.slice(1, -1) : raw;
      const body = { session_id: event.sessionID, hook_event_name: "UserPromptSubmit", cwd: directory, prompt };
      const endings = run("UserPromptSubmit", null, body);
      for (const item of endings) {
        if (item.context !== null) {
          event.prompt.text += `\n\n<hook-context entry="${item.entry}">${item.context}</hook-context>`; // break: prompt route
        }
      }
      log("prompt", event.messageID, endings);
    });
    await ctx.session.hook("context", async (event) => {
      const pending = compactions.get(event.sessionID);
      if (pending) {
        compactions.delete(event.sessionID);
        await pending;
      }
      await runBatches(event.sessionID);
    });
    await ctx.session.hook("experimental.idle", async (event) => {
      const info = await ctx.session.get({ sessionID: event.sessionID });
      if (info?.parentID) return;
      await runBatches(event.sessionID);
      const messages = await ctx.session.context({ sessionID: event.sessionID });
      const last = [...messages].reverse().find((message) => message.type === "assistant");
      const text = (last?.content ?? []).filter((part) => part.type === "text").map((part) => part.text).join("");
      const count = continued.get(event.sessionID) ?? 0;
      const body = { session_id: event.sessionID, hook_event_name: "Stop", cwd: directory,
        last_assistant_message: text, stop_hook_active: count > 0, background_tasks: event.background ?? [] };
      const endings = run("Stop", null, body);
      log("stop", null, endings);
      const reasons = endings.map((item) => item.continue).filter((reason) => reason !== null);
      if (reasons.length && count < 3) {
        continued.set(event.sessionID, count + 1);
        await ctx.session.synthetic({ sessionID: event.sessionID, text: reasons.join("\n\n") }); // break: stop
      } else {
        continued.set(event.sessionID, 0);
      }
    });
    const listen = async () => {
      for await (const event of ctx.event.subscribe({})) {
        if (event?.type === "session.compaction.ended") {
          const sessionID = event.data?.sessionID;
          compactions.set(sessionID, sessionStart(sessionID, "compact", event.id));
        }
      }
    };
    listen();
  },
};
