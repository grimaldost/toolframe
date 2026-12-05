// The opencode probe plugin of the resident form (promise form, `{id, setup}`). At the first `bash` or `shell` call it
// starts the resident as its stdio child, as `probe.json` beside it says (`argv`), waits for the resident's ready
// line, and keeps it for the plugin's activation; the cleanup that `setup` returns ends it by closing its stdin, and
// the resident also exits when its stdin ends. Each call is one JSON line to the resident, `{"id", "payload"}`, and
// one JSON line back, matched by the id (the call's `event.id`, the tool call id):
// - `frame`: the payload is `{"event": <the execute.before event>, "directory": <the plugin context's directory>}`;
// - `bridge`: the payload is the Claude Code-shaped payload the bridge builds.
// A deny is thrown with its reason. A dead, absent or slow resident, or an answer without a decision (an error, a
// line that is not JSON), is a failure: with `throw_on_failure` it is thrown, with a text that begins
// `[toolframe resident]`, so the call is rejected; without it (the paired control) the call goes through. No resident
// is started again after it ended. Each call appends one line to `trace`, when named.
import { spawn } from "node:child_process";
import { appendFileSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const SHELL_TOOLS = new Set(["bash", "shell"]);
const TAG = "[toolframe resident]";

const config = () => JSON.parse(readFileSync(join(HERE, "probe.json"), "utf8"));

const payload = (mode, event, directory) => {
  if (mode === "frame") return { event, directory };
  return {
    hook_event_name: "PreToolUse",
    tool_name: "Bash",
    tool_input: { command: event?.input?.command ?? "" },
    cwd: directory,
    session_id: event?.sessionID,
    tool_use_id: event?.id,
    harness: "opencode",
  };
};

// `promise`'s value, or `late` (an answer object) when `promise` takes longer than `ms`.
const withTimeout = (promise, ms, late) =>
  new Promise((resolve) => {
    const timer = setTimeout(() => resolve(late), ms);
    promise.then((value) => {
      clearTimeout(timer);
      resolve(value);
    });
  });

class Resident {
  constructor(probe) {
    this.probe = probe;
    this.child = null;
    this.ended = null;
    this.pending = new Map();
    this.buffer = "";
    this.ready = null;
  }

  start() {
    if (this.ready) return this.ready;
    this.ready = new Promise((resolve) => {
      let child;
      try {
        child = spawn(this.probe.argv[0], this.probe.argv.slice(1), { stdio: ["pipe", "pipe", "pipe"], windowsHide: true });
      } catch (error) {
        this.ended = `the resident did not start: ${String(error?.message ?? error)}`;
        resolve({ failure: `${TAG} ${this.ended}` });
        return;
      }
      this.child = child;
      let started = false;
      child.on("error", (error) => {
        this.ended = `the resident did not start: ${String(error?.message ?? error)}`;
        if (!started) resolve({ failure: `${TAG} ${this.ended}` });
        this.failAll();
      });
      child.on("close", (code) => {
        this.ended = this.ended ?? `the resident ended (exit ${code})`;
        if (!started) resolve({ failure: `${TAG} ${this.ended}` });
        this.failAll();
      });
      child.stderr.on("data", () => {});
      child.stdin.on("error", () => {});
      child.stdout.on("data", (chunk) => {
        this.buffer += chunk;
        let index;
        while ((index = this.buffer.indexOf("\n")) >= 0) {
          const line = this.buffer.slice(0, index).trim();
          this.buffer = this.buffer.slice(index + 1);
          if (!line) continue;
          let answer;
          try {
            answer = JSON.parse(line);
          } catch {
            answer = { notJson: line };
          }
          if (!started) {
            started = true;
            if (answer?.ready === true) resolve({ pid: answer.pid });
            else resolve({ failure: `${TAG} the resident did not report ready: ${answer?.error ?? line.slice(0, 200)}` });
            continue;
          }
          const id = answer?.notJson === undefined ? answer?.id : [...this.pending.keys()][0];
          const waiter = this.pending.get(id);
          if (waiter) {
            this.pending.delete(id);
            waiter(answer);
          }
        }
      });
    });
    return this.ready;
  }

  failAll() {
    for (const [id, waiter] of this.pending) {
      this.pending.delete(id);
      waiter({ gone: this.ended });
    }
  }

  ask(id, body) {
    if (this.ended || !this.child) return Promise.resolve({ gone: this.ended ?? "the resident is absent" });
    return new Promise((resolve) => {
      this.pending.set(id, resolve);
      try {
        this.child.stdin.write(JSON.stringify({ id, payload: body }) + "\n");
      } catch (error) {
        this.pending.delete(id);
        resolve({ gone: `the resident could not be written to: ${String(error?.message ?? error)}` });
      }
    });
  }

  stop() {
    try {
      this.child?.stdin.end();
    } catch {
      // The resident is gone already.
    }
  }
}

// The answer of the resident: {deny: reason}, {failure: reason} or {} to let the call through.
const read = (answer, timeoutMs) => {
  if (answer.failure) return { failure: answer.failure };
  if (answer.gone) return { failure: `${TAG} ${answer.gone}` };
  if (answer.notJson !== undefined) return { failure: `${TAG} the resident's answer is not JSON: ${answer.notJson.slice(0, 200)}` };
  if (answer.error) return { failure: `${TAG} the resident answered an error: ${String(answer.error).slice(0, 500)}` };
  if (answer.decision === "deny") return { deny: String(answer.reason ?? `${TAG} deny with no reason`) };
  if (answer.decision === "allow") return {};
  return { failure: `${TAG} the resident's answer holds no decision: ${JSON.stringify(answer).slice(0, 200)}` };
};

export default {
  id: "toolframe-resident-probe",
  async setup(ctx) {
    const directory = ctx.location?.directory ?? null;
    const probe = config();
    const resident = new Resident(probe);
    await ctx.tool.hook("execute.before", async (event) => {
      if (!SHELL_TOOLS.has(event?.tool)) return;
      const started = Date.now();
      const id = String(event?.id ?? `call-${started}`);
      const up = await withTimeout(resident.start(), probe.start_timeout_ms, { failure: `${TAG} the resident did not report ready within ${probe.start_timeout_ms} ms` });
      let answer = up;
      if (!up.failure) {
        answer = await withTimeout(resident.ask(id, payload(probe.mode, event, directory)), probe.timeout_ms, {
          failure: `${TAG} the resident ran past its ${probe.timeout_ms} ms timeout`,
        });
      }
      const result = read(answer, probe.timeout_ms);
      if (probe.trace) {
        try {
          const line = { id, command: event?.input?.command, ms: Date.now() - started, pid: up.pid ?? null,
            deny: result.deny ?? null, failure: result.failure ?? null,
            thrown: Boolean(result.deny || (result.failure && probe.throw_on_failure)) };
          appendFileSync(probe.trace, JSON.stringify(line) + "\n");
        } catch {
          // The trace is evidence beside the stub log; its loss changes no decision.
        }
      }
      if (result.deny) throw new Error(result.deny);
      if (result.failure && probe.throw_on_failure) throw new Error(result.failure);
    });
    return () => resident.stop();
  },
};
