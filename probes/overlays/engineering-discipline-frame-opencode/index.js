// The frame path's opencode bridge (promise form, `{id, setup}`), from which the generator writes the plugin of the
// opencode shell root: it writes the SETTINGS line below (the form, the hook timeout, the handlers) and nothing else.
//
// On `execute.before` of a `bash` or `shell` call, the only hook it uses, it runs the shell root's translator copy,
// `toolframe_shell/translate.py` beside this file (found from `import.meta.url`), with the venv's interpreter in the
// venv exec form: `<python> -I <translator copy> --handler <module> ...`. The interpreter is the plugin option
// `python`, an absolute path the session's opencode config gives (`{"package": <this folder>, "options":
// {"python": ...}}`). On stdin the translator copy gets `{"event": <the execute.before event>, "directory": <the
// plugin context's directory>}`; on stdout it answers one JSON object, `{"decision": "allow"}` or `{"decision":
// "deny", "reason": ...}`.
//
// A deny is thrown with its reason, so the call is rejected; an allow returns, and opencode's permission layer goes
// on as without the plugin. A spawn failure, an exit without a decision, output that is not a decision, and a run past
// the timeout are failures: each becomes a throw whose text begins `[toolframe bridge]`. The plugin option `trace`,
// when given, names a file to which the translator copy (`--trace`) and then the bridge each append one line per
// call.
import { spawn } from "node:child_process";
import { appendFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const SETTINGS = {"form": "venv-exec", "timeout_ms": 4000, "throw_on_failure": true, "handlers": ["examples.uv_rule.handler"]};

const HERE = dirname(fileURLToPath(import.meta.url));
const TRANSLATOR = join(HERE, "toolframe_shell", "translate.py");
const SHELL_TOOLS = new Set(["bash", "shell"]);
const TAG = "[toolframe bridge]";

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

// What one run of the translator copy says: {deny: reason}, {failure: text}, or {} to let the call through.
const read = (result, timeoutMs) => {
  if (result.spawnError) return { failure: `${TAG} the translator copy did not start: ${result.spawnError}` };
  if (result.timedOut) return { failure: `${TAG} the translator copy ran past its ${timeoutMs} ms timeout` };
  const text = result.stdout.trim();
  const stderr = result.stderr.trim().slice(-400);
  if (!text) return { failure: `${TAG} the translator copy exited ${result.code} without a decision: ${stderr}` };
  let answer;
  try {
    answer = JSON.parse(text);
  } catch {
    return { failure: `${TAG} the translator copy gave invalid output: ${text.slice(0, 200)}` };
  }
  if (result.code === 0 && answer?.decision === "allow") return {};
  if (result.code === 0 && answer?.decision === "deny" && typeof answer.reason === "string" && answer.reason) {
    return { deny: answer.reason };
  }
  return { failure: `${TAG} the translator copy gave invalid output: ${text.slice(0, 200)}` };
};

export default {
  id: "toolframe-frame-bridge",
  async setup(ctx) {
    const directory = ctx.location?.directory ?? null;
    const python = ctx.options?.python;
    const trace = ctx.options?.trace;
    await ctx.tool.hook("execute.before", async (event) => {
      if (!SHELL_TOOLS.has(event?.tool)) return;
      const argv = [python, "-I", TRANSLATOR, ...SETTINGS.handlers.flatMap((name) => ["--handler", name]),
        ...(trace ? ["--trace", trace] : [])];
      const result = typeof python === "string" && python
        ? await run(argv, JSON.stringify({ event, directory }), SETTINGS.timeout_ms)
        : { spawnError: "no interpreter: the plugin option python is not set", ms: 0 };
      const answer = read(result, SETTINGS.timeout_ms);
      const thrown = Boolean(answer.deny || (answer.failure && SETTINGS.throw_on_failure));
      if (trace) {
        try {
          appendFileSync(trace, JSON.stringify({
            id: event?.id ?? null, command: event?.input?.command ?? null, code: result.code ?? null, ms: result.ms,
            spawn_error: result.spawnError ?? null, timed_out: Boolean(result.timedOut), deny: answer.deny ?? null,
            failure: answer.failure ?? null, thrown,
          }) + "\n");
        } catch {
          // The trace is evidence beside the session's logs; losing it changes no decision.
        }
      }
      if (answer.deny) throw new Error(answer.deny);
      if (answer.failure && SETTINGS.throw_on_failure) throw new Error(answer.failure);
    });
  },
};
