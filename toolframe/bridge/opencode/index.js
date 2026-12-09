// The typed bridge's opencode plugin (promise form, `{id, setup}`). It types each tool call by the bridge's type
// table and hands the calls of watched types, the completed calls and the root session's prompts to the bridge's
// runner, which runs the listed Claude Code hook entries as their plugins publish them. README.md beside this file
// states the install shape, the options and the losses. In short:
//
// - options (`ctx.options`): `plugin_roots`, `data_folder`, `python` (an absolute interpreter path), `allowed_list`,
//   and, in test homes only, `test_default_timeout_s` and `test_control`. At setup the plugin writes them to
//   `<data_folder>/bridge-options.json`, once, and runs the runner's `plan`; if setup or `plan` fails, every tool
//   call throws, and the prompt hook does nothing (a throw there is opencode 2.2.5's HTTP 500, below);
// - the files the plan is built from (the options file, the list, the type table and each plugin root's
//   `.claude-plugin/plugin.json`) are kept by their SHA-256 at setup; the runner reads them again on every call, so
//   before each runner call, and again after it answers, the plugin reads them again too, and a file that changed
//   after setup is a runner failure: the call is refused until the file is restored;
// - typing: a tool is known exactly when the plan lists it in `known_tools`; a known tool's profile is the one the
//   type table's row for the plan's opencode version gives it. That row must list every tool the plan lists, or
//   every call throws;
// - the runner is `<bridge folder>/runner.py`, the bridge folder being the parent of this file's folder. It is
//   started as `<python> -I runner.py <command> --options <options file>`, from an argument array, never through a
//   shell, with the bridge folder as its working folder; each call starts its own. The runner sets the folder its
//   entries run in. The plugin waits for it as long as the largest timeout of the plan's entries for the call's
//   event and type, plus 5 s (5 s with no such entry); past that it kills the runner's process tree and throws;
// - `execute.before`: a tool of a watched type starts `pre`, and a deny throws with the runner's reasons; a known
//   tool with no watched type passes with no runner; an unknown tool passes and is logged, unless the plan says no
//   known tool fills a watched type, and then it throws. A runner that does not start, exits non-zero, answers
//   anything but one JSON object of the expected shape, or runs past the plugin's timeout throws with
//   `[toolframe bridge]`;
// - `execute.after`: for a watched type with a listed PostToolUse entry, starts `post` and waits for it; opencode
//   offers no way to refuse there, so a failure is a written loss, not a throw;
// - the session's `prompt` hook: a root session's prompt starts `prompt` and waits for it; when the answer does not
//   report a clean run (`clean` exactly true), whatever the cause, a file changed after setup included, the plugin
//   writes the session's prompt mark and returns. The hook throws only when it cannot write that mark: opencode
//   2.2.5 answers a prompt hook that throws with an HTTP 500 before any model request, so the turn makes no tool
//   call and the refusal's reason reaches no one. A child session's prompt is not sent; nor is a prompt whose root
//   lookup failed, which marks its session. The plugin writes marks but never clears one: only the runner's clean
//   `prompt` run does. The plugin also keeps, in memory, the root session ids whose last prompt was not recorded,
//   whether or not the mark could be written, and refuses their watched calls itself until a prompt's answer is
//   clean: the call's listed entries still run, and their reasons are shown beside the refusal. Under the test-only
//   option `test_control` it refuses nothing, as the runner's mark refusal is off then too. The prompts of one
//   session are judged one after another, in the order opencode delivered them;
// - the root session: `parentID` is walked through `ctx.session.get` for at most 4 levels within 1 s; the answer is
//   kept per session for tool calls, every prompt walks it again, and a failed lookup is marked in the envelope,
//   logged and tried again on the next call.
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { appendFileSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, isAbsolute, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const TAG = "[toolframe bridge]";
const BRIDGE = dirname(dirname(fileURLToPath(import.meta.url)));
const RUNNER = join(BRIDGE, "runner.py");
const TABLE = join(BRIDGE, "tables", "opencode.toml");
const OPTION_KEYS = ["plugin_roots", "data_folder", "python", "allowed_list", "test_default_timeout_s", "test_control"];
const MARGIN_S = 5;
const LOOKUP_LEVELS = 4;
const LOOKUP_MS = 1000;
const KILL_WAIT_MS = 5000;
const SHELL_SOURCE = "config_shell: not readable by a plugin, whose context has no config domain; "
  + "env_shell: process.env.SHELL in the plugin process, the empty string when unset";
// The type table is TOML; it is read by the same interpreter as the runner, with the standard library's reader.
const TABLE_READER = "import json, sys, tomllib; print(json.dumps(tomllib.load(open(sys.argv[1], 'rb'))))";

const text = (error) => String(error?.message ?? error);
const isObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
const tail = (value) => String(value ?? "").trim().slice(-400);

// Kill a started process and everything it started: its process tree on Windows, its process group elsewhere.
const killTree = (child) => new Promise((done) => {
  const fallback = () => {
    try {
      child.kill("SIGKILL");
    } catch {
      // The process has ended already.
    }
  };
  if (!child.pid) {
    done();
    return;
  }
  if (process.platform !== "win32") {
    try {
      process.kill(-child.pid, "SIGKILL");
    } catch {
      fallback();
    }
    done();
    return;
  }
  const system = process.env.SystemRoot || process.env.windir || "C:\\Windows";
  let killer;
  try {
    killer = spawn(join(system, "System32", "taskkill.exe"), ["/F", "/T", "/PID", String(child.pid)],
      { stdio: "ignore", windowsHide: true, shell: false });
  } catch {
    fallback();
    done();
    return;
  }
  const cap = setTimeout(() => {
    fallback();
    done();
  }, KILL_WAIT_MS);
  killer.on("error", () => {
    clearTimeout(cap);
    fallback();
    done();
  });
  killer.on("close", () => {
    clearTimeout(cap);
    done();
  });
});

// Run the interpreter with `args` from the bridge folder, `input` on stdin; resolves {code, signal, stdout, stderr},
// or rejects with a `[toolframe bridge]` error when it does not start or runs past `timeoutMs`.
const runProcess = (python, args, input, timeoutMs, label) => new Promise((resolve, reject) => {
  let child;
  try {
    child = spawn(python, args, {
      cwd: BRIDGE, env: process.env, stdio: ["pipe", "pipe", "pipe"], windowsHide: true, shell: false,
      detached: process.platform !== "win32",
    });
  } catch (error) {
    reject(new Error(`${TAG} ${label} did not start: ${text(error)}`));
    return;
  }
  let stdout = "";
  let stderr = "";
  let settled = false;
  let timedOut = false;
  const settle = (fn, value) => {
    if (settled) return;
    settled = true;
    clearTimeout(timer);
    fn(value);
  };
  const timer = setTimeout(() => {
    timedOut = true;
    killTree(child).then(() => {
      for (const stream of [child.stdin, child.stdout, child.stderr]) stream?.destroy();
      settle(reject, new Error(`${TAG} ${label} did not answer within ${timeoutMs} ms (the plugin's timeout), `
        + "so it was stopped and the call is refused"));
    });
  }, timeoutMs);
  child.stdout.setEncoding("utf8");
  child.stderr.setEncoding("utf8");
  child.stdout.on("data", (chunk) => (stdout += chunk));
  child.stderr.on("data", (chunk) => (stderr += chunk));
  child.on("error", (error) => {
    if (!timedOut) settle(reject, new Error(`${TAG} ${label} did not start: ${text(error)}`));
  });
  child.on("close", (code, signal) => {
    if (!timedOut) settle(resolve, { code, signal, stdout, stderr });
  });
  child.stdin.on("error", () => {});
  child.stdin.end(input);
});

// One JSON object from a process that exited 0, or a `[toolframe bridge]` error.
const readObject = (result, label) => {
  if (result.code !== 0) {
    throw new Error(`${TAG} ${label} exited ${result.code ?? result.signal}, which is a failure: ${tail(result.stderr)}`);
  }
  let answer;
  try {
    answer = JSON.parse(result.stdout);
  } catch {
    throw new Error(`${TAG} ${label} did not answer one JSON object: ${tail(result.stdout) || "(no output)"}`);
  }
  if (!isObject(answer)) throw new Error(`${TAG} ${label} answered JSON that is not an object`);
  return answer;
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

// A file's SHA-256, or what kept it from being read: an absent file is kept as absent.
const fingerprint = (path) => {
  try {
    return createHash("sha256").update(readFileSync(path)).digest("hex");
  } catch (error) {
    return error?.code === "ENOENT" ? "absent" : `unreadable: ${error?.code ?? text(error)}`;
  }
};

// The prompt mark's file name for a root session id, or null when the id names no mark.
const markName = (id) => {
  if (typeof id !== "string") return null;
  const name = id.replace(/[^A-Za-z0-9_.-]/gu, "_");
  return /^\.*$/.test(name) ? null : name;
};

export default {
  id: "toolframe-bridge",
  async setup(ctx) {
    const options = isObject(ctx?.options) ? ctx.options : {};
    const directory = typeof ctx?.location?.directory === "string" ? ctx.location.directory : null;
    const version = typeof ctx?.app?.version === "string" && ctx.app.version ? ctx.app.version : null;
    const versionSource = version !== null ? "ctx.app.version"
      : "ctx.app.version, which the plugin context did not give as a string";
    const shellInputs = {
      config_shell: null,
      env_shell: typeof process.env.SHELL === "string" ? process.env.SHELL : "",
      source: SHELL_SOURCE,
    };
    const python = options.python;
    const data = options.data_folder;
    const optionsFile = typeof data === "string" ? join(data, "bridge-options.json") : null;
    const state = { failure: null, plan: null, typed: {}, guarded: [] };
    const roots = new Map();
    // Root session ids whose last prompt was not recorded, kept whether or not their mark could be written.
    const unrecorded = new Set();
    // Per session, the end of its last prompt run, which the next prompt of that session waits for.
    const promptRuns = new Map();

    const envelope = (event, root) => ({
      event,
      agent_folder: directory,
      harness_version: version,
      harness_version_source: versionSource,
      shell_inputs: shellInputs,
      root_session_id: root ? root.id : null,
      root_lookup: root ? root.lookup : "not-needed",
    });

    // A file the plan was built from that no longer has its setup SHA-256 is a runner failure: checked before the
    // runner starts and again after it answers, since the runner reads the files while it runs.
    const checkGuarded = (label, consequence) => {
      const changed = state.guarded.find(([path, digest]) => fingerprint(path) !== digest);
      if (!changed) return;
      throw new Error(`${TAG} ${changed[0]} changed after the plugin set up; the plan the plugin keeps was `
        + `built from it, so ${consequence} and the call is refused until the file is restored`);
    };

    const runRunner = async (command, body, timeoutMs) => {
      const label = `the runner's ${command}`;
      if (command !== "plan") checkGuarded(label, `${label} is not started`);
      const result = await runProcess(python, ["-I", RUNNER, command, "--options", optionsFile],
        JSON.stringify(body), timeoutMs, label);
      const answer = readObject(result, label);
      if (command !== "plan") checkGuarded(label, `the answer of ${label} is not accepted`);
      return answer;
    };

    const log = (command, event, root, callId, tool) => {
      const line = {
        time: new Date().toISOString(), source: "plugin", command,
        native_session_id: isObject(event) ? event.sessionID ?? null : null,
        root_session_id: root ? root.id : null, root_lookup: root ? root.lookup : null,
        call_id: callId ?? null, tool: tool ?? null, type: null, entries: [], decision: null,
        losses: state.plan?.losses ?? [], refusals: [], test_options: state.plan?.test_options ?? {},
      };
      try {
        appendFileSync(join(data, "bridge-log.jsonl"), JSON.stringify(line) + "\n");
      } catch {
        // The log is evidence beside the decision; losing a line changes no decision.
      }
    };

    const writeMark = (id, cause) => {
      const name = markName(id);
      if (name === null) {
        throw new Error(`${TAG} the root session id names no prompt mark (it is empty, only dots, or not a string), `
          + "so the session's prompt cannot be recorded and the prompt is refused");
      }
      try {
        mkdirSync(join(data, "prompt-marks"), { recursive: true });
        writeFileSync(join(data, "prompt-marks", name), JSON.stringify({ time: new Date().toISOString(), cause }));
      } catch (error) {
        throw new Error(`${TAG} the prompt mark of session ${id} could not be written: ${text(error)}`);
      }
    };

    const prepare = async () => {
      if (typeof python !== "string" || !isAbsolute(python)) {
        return "the option python is not an absolute interpreter path";
      }
      if (typeof data !== "string" || !isAbsolute(data)) return "the option data_folder is not an absolute folder";
      try {
        mkdirSync(data, { recursive: true });
        const kept = {};
        for (const key of OPTION_KEYS) if (key in options) kept[key] = options[key];
        writeFileSync(optionsFile, JSON.stringify(kept));
      } catch (error) {
        return `the options file ${optionsFile} could not be written: ${text(error)}`;
      }
      // The files the plan is built from, as the runner reads them (a relative path from the bridge folder, its
      // working folder). Every later runner call first checks that none of them changed.
      const guarded = [optionsFile, TABLE];
      if (typeof options.allowed_list === "string") guarded.push(resolve(BRIDGE, options.allowed_list));
      for (const root of Array.isArray(options.plugin_roots) ? options.plugin_roots : []) {
        if (typeof root === "string") guarded.push(resolve(BRIDGE, root, ".claude-plugin", "plugin.json"));
      }
      state.guarded = guarded.map((path) => [path, fingerprint(path)]);
      const plan = await runRunner("plan", envelope(null, null), MARGIN_S * 1000);
      const problem = planProblem(plan);
      if (problem) return problem;
      const label = "the type table reader";
      const table = readObject(await runProcess(python, ["-I", "-c", TABLE_READER, TABLE], "", MARGIN_S * 1000,
        label), label);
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
      state.plan = plan;
      state.typed = row && isObject(row.typed) ? row.typed : {};
      return null;
    };

    const ready = prepare().then((failure) => {
      state.failure = failure;
    }, (error) => {
      const message = text(error);
      state.failure = message.startsWith(TAG) ? message.slice(TAG.length + 1) : message;
    });

    const fail = () => {
      throw new Error(`${TAG} ${state.failure}; every call is refused`);
    };

    const profileOf = (tool) => {
      const spec = Object.hasOwn(state.typed, tool) ? state.typed[tool] : null;
      return isObject(spec) && typeof spec.profile === "string" ? spec.profile : null;
    };

    const budgetMs = (eventName, profile) => {
      let largest = 0;
      for (const entry of state.plan.entries) {
        if (entry.event !== eventName) continue;
        if (eventName !== "UserPromptSubmit" && !entry.types.includes(profile)) continue;
        largest = Math.max(largest, entry.timeout_s);
      }
      return Math.round((largest + MARGIN_S) * 1000);
    };

    const walk = async (sessionID) => {
      // A failed lookup judges the call under the event's own session id, or null when that id is not a string.
      const failed = (why) => ({ id: typeof sessionID === "string" ? sessionID : null, lookup: "failed", why });
      if (typeof sessionID !== "string" || !sessionID) return failed("the event names no session");
      let timer;
      const late = new Promise((done) => {
        timer = setTimeout(() => done(failed(`the lookup took more than ${LOOKUP_MS} ms`)), LOOKUP_MS);
      });
      const climb = (async () => {
        let id = sessionID;
        for (let level = 0; level <= LOOKUP_LEVELS; level += 1) {
          const info = await ctx.session.get({ sessionID: id });
          if (!isObject(info)) return failed(`ctx.session.get gave no session for ${id}`);
          const parent = info.parentID;
          if (typeof parent !== "string" || parent === "") return { id, lookup: level === 0 ? "not-needed" : "ok" };
          id = parent;
        }
        return failed(`the session has more than ${LOOKUP_LEVELS} levels of parents`);
      })().catch((error) => failed(text(error)));
      try {
        return await Promise.race([climb, late]);
      } finally {
        clearTimeout(timer);
      }
    };

    // The root session of an event's session: kept per session for tool calls; `fresh` walks it again (a prompt
    // does, since a session first seen as a root may later have a parent) and keeps the new answer.
    const rootOf = async (event, callId, tool, fresh = false) => {
      const sessionID = event.sessionID;
      let found = typeof sessionID === "string" && !fresh ? roots.get(sessionID) : undefined;
      if (!found) {
        found = walk(sessionID);
        if (typeof sessionID === "string") roots.set(sessionID, found);
      }
      const root = await found;
      if (root.lookup === "failed") {
        if (typeof sessionID === "string" && roots.get(sessionID) === found) roots.delete(sessionID);
        log("lookup-failed", event, root, callId, tool);
      }
      return root;
    };

    await ctx.tool.hook("execute.before", async (event) => {
      await ready;
      if (state.failure) fail();
      if (!isObject(event) || typeof event.tool !== "string" || !event.tool) {
        throw new Error(`${TAG} the call's event names no tool, so it cannot be typed and is refused`);
      }
      const plan = state.plan;
      const tool = event.tool;
      if (!plan.known_tools.includes(tool)) {
        if (plan.unfilled_watched_types.length) {
          throw new Error(`${TAG} opencode ${version ?? "(version not read)"}: no known tool fills the watched types `
            + `${plan.unfilled_watched_types.join(", ")}, so the unknown tool ${tool} is refused`);
        }
        log("unknown-tool", event, null, event.id, tool);
        return;
      }
      const profile = profileOf(tool);
      if (profile === null || !plan.watched_types.includes(profile)) return;
      const root = await rootOf(event, event.id, tool);
      // A session whose last prompt was not recorded: its listed entries still run, and the call is refused with
      // their reasons beside this one. Under the test-only control option this refusal is off, as the runner's is.
      const unrecordedRefusal = unrecorded.has(root.id) && state.plan.test_options?.test_control !== true
        ? `${TAG} prompt not recorded: the last prompt of session ${root.id} was not recorded by every listed `
          + "UserPromptSubmit entry, so calls of watched types are refused until a later prompt is recorded"
        : null;
      let answer;
      try {
        answer = await runRunner("pre", envelope(event, root), budgetMs("PreToolUse", profile));
      } catch (error) {
        if (unrecordedRefusal === null) throw error;
        throw new Error(`${text(error)}\n${unrecordedRefusal}`);
      }
      const reasons = Array.isArray(answer.reasons) ? answer.reasons.filter((r) => typeof r === "string" && r) : null;
      if (unrecordedRefusal !== null) {
        // The runner's own mark refusal says it already; it is not repeated.
        const said = (reasons ?? []).some((r) => r.includes("prompt not recorded"));
        const shown = said ? [...reasons] : [unrecordedRefusal, ...(reasons ?? [])];
        if (reasons === null) shown.push(`${TAG} the runner's pre answered no decision the plugin reads`);
        throw new Error(shown.join("\n"));
      }
      if (answer.decision === "none" && reasons !== null) return;
      if (answer.decision === "deny" && reasons !== null) {
        throw new Error(reasons.length ? reasons.join("\n") : `${TAG} the runner denied the call with no reason`);
      }
      throw new Error(`${TAG} the runner's pre answered no decision the plugin reads, so the call is refused`);
    });

    await ctx.tool.hook("execute.after", async (event) => {
      await ready;
      // After the call opencode offers no way to refuse: a failure here leaves its state unwritten, a written loss.
      if (state.failure || !isObject(event) || typeof event.tool !== "string") return;
      const plan = state.plan;
      if (!plan.known_tools.includes(event.tool)) return;
      const profile = profileOf(event.tool);
      if (profile === null || !plan.watched_types.includes(profile)) return;
      if (!plan.entries.some((e) => e.event === "PostToolUse" && e.types.includes(profile))) return;
      const root = await rootOf(event, event.id, event.tool);
      try {
        await runRunner("post", envelope(event, root), budgetMs("PostToolUse", profile));
      } catch {
        // See above: nothing can be refused after the call.
      }
    });

    // The prompt hook throws only when it cannot write the session's mark: opencode 2.2.5 answers a prompt hook that
    // throws with an HTTP 500 before any model request, so no tool call is made and the refusal's reason reaches no
    // one. After a failed setup it does nothing, since every tool call throws then.
    const judgePrompt = async (event) => {
      await ready;
      if (state.failure) return;
      const prompt = isObject(event) ? event : {};
      const root = await rootOf(prompt, prompt.messageID, null, true);
      if (root.lookup === "ok") {
        // A child session's prompt, which opencode writes: not sent.
        log("prompt-not-sent", prompt, root, prompt.messageID, null);
        return;
      }
      if (root.lookup === "failed") {
        log("prompt-not-sent", prompt, root, prompt.messageID, null);
        unrecorded.add(root.id);
        writeMark(root.id, `the prompt was not sent, since the root session lookup failed: ${root.why}`);
        return;
      }
      let cause = null;
      try {
        const answer = await runRunner("prompt", envelope(event, root), budgetMs("UserPromptSubmit", null));
        if (answer.clean !== true) cause = "the runner's prompt answer did not report a clean run";
      } catch (error) {
        // A file changed after setup is one such failure: the mark is written, and the next watched call is refused
        // naming the file.
        cause = text(error);
      }
      if (cause === null) {
        unrecorded.delete(root.id);
        return;
      }
      unrecorded.add(root.id);
      writeMark(root.id, cause);
    };

    // The prompts of one session run one after another, in the order opencode delivered them, so the last delivered
    // prompt's outcome is the last mark written and the last change to the unrecorded set. They are keyed by the
    // event's session id, which is the root id of every prompt that is sent or marks its session.
    await ctx.session.hook("prompt", (event) => {
      const key = isObject(event) ? event.sessionID : undefined;
      const run = (promptRuns.get(key) ?? Promise.resolve()).then(() => judgePrompt(event));
      const done = run.then(() => {}, () => {});
      promptRuns.set(key, done);
      done.then(() => {
        if (promptRuns.get(key) === done) promptRuns.delete(key);
      });
      return run;
    });

    await ready;
  },
};
