// The opencode failure probe plugin (promise form, `{id, setup}`). On `execute.before` of a `bash` or `shell` call it
// runs one rule process, as `probe.json` beside it says, and reads its answer the way a path reads it:
// - `frame`: the decision is read from the process's output, one JSON object `{"decision": "allow"|"deny",
//   "reason": ...}` on stdout; a deny is thrown with its reason, and any other end (a spawn failure, an exit without
//   a decision, invalid output, a timeout) is a failure;
// - `bridge`: the process gets a Claude Code-shaped payload; exit 0 lets the call through, exit 2 is a deny thrown
//   with stderr as the reason, and any other end (a spawn failure, another exit code, a timeout) is a failure.
// With `throw_on_failure` a failure becomes a throw, so the call is rejected; without it (the paired control) a
// failure lets the call through. A deny is thrown either way. Each call appends one line to `trace`, when named.
import { spawn } from "node:child_process";
import { appendFileSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const SHELL_TOOLS = new Set(["bash", "shell"]);
const TAG = "[toolframe-probe]";

const config = () => JSON.parse(readFileSync(join(HERE, "probe.json"), "utf8"));

const run = (argv, input, timeoutMs) =>
  new Promise((resolve) => {
    const started = Date.now();
    let child;
    try {
      child = spawn(argv[0], argv.slice(1), { stdio: ["pipe", "pipe", "pipe"], windowsHide: true });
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
        // The process is gone already; the timeout stands.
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

// The answer of one rule process: {deny: reason} or {failure: reason} or {} to let the call through.
const read = (mode, result, timeoutMs) => {
  if (result.spawnError) return { failure: `${TAG} the rule's process did not start: ${result.spawnError}` };
  if (result.timedOut) return { failure: `${TAG} the rule's process ran past its ${timeoutMs} ms timeout` };
  const stderr = result.stderr.trim();
  if (mode === "bridge") {
    if (result.code === 0) return {};
    if (result.code === 2) return { deny: stderr || `${TAG} exit 2 with no reason` };
    return { failure: `${TAG} the rule's process exited ${result.code}, which is not a decision: ${stderr}` };
  }
  const text = result.stdout.trim();
  if (!text) return { failure: `${TAG} the rule's process exited ${result.code} without a decision: ${stderr}` };
  let answer;
  try {
    answer = JSON.parse(text);
  } catch {
    return { failure: `${TAG} the rule's process gave invalid output: ${text.slice(0, 200)}` };
  }
  if (answer?.decision === "deny") return { deny: String(answer.reason ?? `${TAG} deny with no reason`) };
  if (answer?.decision === "allow") return {};
  return { failure: `${TAG} the rule's process gave invalid output: ${text.slice(0, 200)}` };
};

const payload = (mode, event, directory) => {
  if (mode === "frame") return JSON.stringify({ event, directory });
  return JSON.stringify({
    hook_event_name: "PreToolUse",
    tool_name: "Bash",
    tool_input: { command: event?.input?.command ?? "" },
    cwd: directory,
    session_id: event?.sessionID,
    harness: "opencode",
  });
};

export default {
  id: "toolframe-opencode-failure-probe",
  async setup(ctx) {
    const directory = ctx.location?.directory ?? null;
    await ctx.tool.hook("execute.before", async (event) => {
      if (!SHELL_TOOLS.has(event?.tool)) return;
      const probe = config();
      const result = await run(probe.argv, payload(probe.mode, event, directory), probe.timeout_ms);
      const answer = read(probe.mode, result, probe.timeout_ms);
      if (probe.trace) {
        try {
          const line = { command: event?.input?.command, code: result.code ?? null, ms: result.ms,
            spawn_error: result.spawnError ?? null, timed_out: Boolean(result.timedOut),
            deny: answer.deny ?? null, failure: answer.failure ?? null, thrown: Boolean(answer.deny || (answer.failure && probe.throw_on_failure)) };
          appendFileSync(probe.trace, JSON.stringify(line) + "\n");
        } catch {
          // The trace is evidence beside the stub log; its loss changes no decision.
        }
      }
      if (answer.deny) throw new Error(answer.deny);
      if (answer.failure && probe.throw_on_failure) throw new Error(answer.failure);
    });
  },
};
