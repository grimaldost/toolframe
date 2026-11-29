// The recorder's opencode plugin (promise form, `{id, setup}`). It writes each event of the shell tools as it
// receives it, one JSON file per event in the folder that `recorder.json` beside it names, and runs no recorded
// command:
// - `execute.before` of a `bash` or `shell` call: written, then the call is denied by a throw with DENY_TEXT,
//   except POST_COMMAND, the harmless command whose `execute.after` is recorded;
// - `execute.after` of a `bash` or `shell` call: written, never changed;
// - the shell domain's `create.before`, which the user shell (`!`) also goes through and which has no failure
//   channel: written, then the command is rewritten to `exit 0`, except POST_COMMAND.
// Other tools pass untouched, so a subagent can start. `context.json` holds the session's folder, which the
// events do not carry.
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const DENY_TEXT = "toolframe recorder: the payload of this call was recorded, and the recorder denies every call it records, so the command did not run.";
const POST_COMMAND = "echo toolframe-probe";
const SHELL_TOOLS = new Set(["bash", "shell"]);

let count = 0;
const folder = () => JSON.parse(readFileSync(join(HERE, "recorder.json"), "utf8")).out;

const save = (kind, event) => {
  try {
    const out = folder();
    mkdirSync(out, { recursive: true });
    count += 1;
    writeFileSync(join(out, `${Date.now()}-${String(count).padStart(4, "0")}-${kind}.json`), JSON.stringify(event));
  } catch {
    // A payload that cannot be written is lost; the call is still denied below.
  }
};

const commandOf = (event) => event?.input?.command;

export default {
  id: "toolframe-recorder",
  async setup(ctx) {
    try {
      mkdirSync(folder(), { recursive: true });
      writeFileSync(join(folder(), "context.json"), JSON.stringify({ directory: ctx.location?.directory ?? null }));
    } catch {
      // The context is a note beside the recordings; its loss blocks nothing.
    }
    await ctx.tool.hook("execute.before", (event) => {
      if (!SHELL_TOOLS.has(event?.tool)) return;
      save("execute.before", event);
      if (commandOf(event) !== POST_COMMAND) throw new Error(DENY_TEXT);
    });
    await ctx.tool.hook("execute.after", (event) => {
      if (!SHELL_TOOLS.has(event?.tool)) return;
      save("execute.after", event);
    });
    await ctx.shell.hook("create.before", (event) => {
      save("shell.create.before", event);
      if (event.command !== POST_COMMAND) event.command = "exit 0";
    });
  },
};
