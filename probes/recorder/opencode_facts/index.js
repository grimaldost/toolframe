// The facts recorder's opencode plugin (promise form, `{id, setup}`). It writes what the typed bridge's adapter needs
// to know of opencode, one JSON file per event in the folder that `facts.json` beside it names (`out`), and lets only
// the listed commands run:
// - setup: `context.json`, the plugin context's folder, `ctx.app`, the context's keys, the executable's path, and
//   the shell inputs a plugin can read (SHELL, and the config key `shell` from the global and project config files);
// - `execute.before` of any tool: written as it came; for a `shell` or `bash` call, the session's lookup through
//   `ctx.session.get` with its time, and once the tools `ctx.tool.list()` names; a shell call whose command is not
//   listed is denied by a throw;
// - `execute.after` of any tool: written as it came, with the text of an error beside it; after the call that
//   `compact_after` names, a compaction of its session is asked for;
// - the shell domain's `create.before`: written, then any command not listed is rewritten to `exit 0`;
// - the session's `prompt` hook: written, then held `wait_ms` milliseconds, with its start and end times;
// - the session's `context` hook: the names of the tools offered to the model, once.
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const DENY_TEXT = "toolframe facts recorder: the payload of this call was recorded, and the recorder denies every call but the listed ones, so the command did not run.";
const ALLOWED = new Set(["echo toolframe-probe", "exit 0", "exit 3"]);
const SHELL_TOOLS = new Set(["bash", "shell"]);

const config = JSON.parse(readFileSync(join(HERE, "facts.json"), "utf8"));
let count = 0;
const once = new Set();

const write = (name, data) => {
  try {
    mkdirSync(config.out, { recursive: true });
    writeFileSync(join(config.out, name), JSON.stringify(data));
  } catch {
    // A recording that cannot be written is lost; the call is still decided below.
  }
};
const save = (kind, data) => {
  count += 1;
  write(`${Date.now()}-${String(count).padStart(4, "0")}-${kind}.json`, data);
};
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
const text = (error) => String(error?.message ?? error);

// The config key `shell` of one config file, or null when the file or the key is absent.
const shellKey = (file) => {
  try {
    const value = JSON.parse(readFileSync(file, "utf8"))?.shell;
    return typeof value === "string" ? value : null;
  } catch {
    return null;
  }
};

const lookup = async (ctx, event) => {
  const started = Date.now();
  let info = null;
  let error = null;
  try {
    info = await ctx.session.get({ sessionID: event.sessionID });
  } catch (e) {
    error = text(e);
  }
  const parentID = typeof info?.parentID === "string" && info.parentID !== "" ? info.parentID : null;
  save("lookup", { sessionID: event.sessionID, id: event.id ?? null, ms: Date.now() - started,
    found: info !== null && typeof info === "object", parentID, error, info });
};

const listTools = async (ctx) => {
  if (once.has("tools")) return;
  once.add("tools");
  try {
    const tools = await ctx.tool.list();
    save("tools", { source: "ctx.tool.list()", ids: tools.map((t) => t.id), names: tools.map((t) => t.name) });
  } catch (e) {
    save("tools", { source: "ctx.tool.list()", error: text(e) });
  }
};

export default {
  id: "toolframe-facts",
  async setup(ctx) {
    const directory = ctx.location?.directory ?? null;
    const configDir = process.env.OPENCODE_CONFIG_DIR ?? null;
    write("context.json", {
      directory,
      app: ctx.app ? { name: ctx.app.name, version: ctx.app.version, channel: ctx.app.channel } : null,
      ctx_keys: Object.keys(ctx),
      exec_path: process.execPath,
      env_shell: process.env.SHELL ?? null,
      config_dir: configDir,
      shell_key: {
        global: configDir ? shellKey(join(configDir, "opencode.jsonc")) : null,
        project: directory ? shellKey(join(directory, ".opencode", "opencode.jsonc")) : null,
      },
    });
    await ctx.tool.hook("execute.before", async (event) => {
      save("execute.before", event);
      if (!SHELL_TOOLS.has(event?.tool)) return;
      await lookup(ctx, event);
      await listTools(ctx);
      if (!ALLOWED.has(event?.input?.command)) throw new Error(DENY_TEXT);
    });
    await ctx.tool.hook("execute.after", (event) => {
      save("execute.after", event);
      if (event?.status === "error") save("execute.after.error", { id: event.id ?? null, text: text(event.error) });
      if (config.compact_after && event?.id === config.compact_after) {
        const sessionID = event.sessionID;
        setTimeout(() => {
          Promise.resolve()
            .then(() => ctx.session.compact({ sessionID }))
            .then((answer) => save("compact", { ok: true, sessionID, answer }),
                  (e) => save("compact", { ok: false, sessionID, error: text(e) }));
        }, 10);
      }
    });
    await ctx.shell.hook("create.before", (event) => {
      save("shell.create.before", event);
      if (!ALLOWED.has(event.command)) event.command = "exit 0";
    });
    await ctx.session.hook("prompt", async (event) => {
      const start = Date.now();
      save("prompt", event);
      await sleep(config.wait_ms ?? 0);
      save("prompt.timing", { sessionID: event?.sessionID ?? null, messageID: event?.messageID ?? null, start,
        end: Date.now() });
    });
    await ctx.session.hook("context", (event) => {
      if (once.has("context.tools")) return;
      once.add("context.tools");
      save("context.tools", { source: "session context hook", tools: Object.keys(event?.tools ?? {}) });
    });
  },
};
