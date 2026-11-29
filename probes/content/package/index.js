// The entry of the test plugin package (promise form, `{id, setup}`). By itself it registers nothing: the content
// folders beside it (skills/, commands/, agents/) are what the probes ask opencode to find. What it does is set by
// environment variables of the probe's own process, so one package serves every condition:
// - TOOLFRAME_PROBE_OUT: a folder; the entry writes what opencode lists (skills, commands, agents, plugins) there,
//   once during setup and once when the first model request is built, and `setup.json` with where it was loaded from.
// - TOOLFRAME_PROBE_REGISTER: a comma list of `skills`, `commands`, `agents`; the entry registers the package's own
//   test skill, command and agent through the plugin API.
// - TOOLFRAME_PROBE_PLUGIN_ROOT: a folder; the entry sets CLAUDE_PLUGIN_ROOT to it in the environment of every shell
//   command, the way Claude Code does for a plugin's hooks.
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const env = process.env;
const OUT = env.TOOLFRAME_PROBE_OUT;
const REGISTER = (env.TOOLFRAME_PROBE_REGISTER || "").split(",").filter(Boolean);
const PLUGIN_ROOT = env.TOOLFRAME_PROBE_PLUGIN_ROOT;

const note = (name, value) => {
  if (!OUT) return;
  mkdirSync(OUT, { recursive: true });
  writeFileSync(join(OUT, `${name}.json`), JSON.stringify(value, null, 2));
};

// A listing keeps what identifies each entry and leaves out the text of skills and command templates.
const slim = (listed) => {
  const data = listed && listed.data !== undefined ? listed.data : listed;
  if (!Array.isArray(data)) return listed;
  return data.map((item) => {
    const kept = {};
    for (const [key, value] of Object.entries(item)) {
      if (key === "content" || key === "template") kept[`${key}_length`] = String(value).length;
      else kept[key] = value;
    }
    return kept;
  });
};

export default {
  id: "toolframe-probe-content",
  async setup(ctx) {
    note("setup", {
      directory: HERE,
      location: ctx.location?.directory ?? null,
      register: REGISTER,
      options: ctx.options ?? null,
    });

    if (REGISTER.includes("skills")) {
      const path = join(HERE, "skills", "probe-skill", "SKILL.md");
      const content = readFileSync(path, "utf8");
      await ctx.skill.transform((editor) => {
        editor.add({
          id: "probe-skill",
          name: "probe-skill",
          description: "Test skill of the toolframe content probes.",
          path,
          content,
        });
      });
    }

    if (REGISTER.includes("commands")) {
      await ctx.command.transform((editor) => {
        editor.add({
          name: "probe-command",
          description: "Test command of the toolframe content probes.",
          execute: async ({ sessionID, prompt, delivery }) => {
            await ctx.session.prompt({ ...prompt, sessionID, text: `probe-command-template ${prompt.text}`, delivery });
          },
        });
      });
    }

    if (REGISTER.includes("agents")) {
      // The agent editor has no `add`; `update` of an id that does not exist is what creates the agent (measured).
      await ctx.agent.transform((editor) => {
        editor.update("probe-agent", (agent) => {
          agent.description = "Test agent of the toolframe content probes.";
          agent.mode = "subagent";
          agent.system = "probe-agent-prompt";
        });
      });
    }

    if (PLUGIN_ROOT) {
      await ctx.shell.hook("create.before", (event) => {
        event.env.CLAUDE_PLUGIN_ROOT = PLUGIN_ROOT;
      });
    }

    const report = async (when) => {
      const listing = { when };
      const reads = {
        skills: () => ctx.skill.list(),
        commands: () => ctx.command.list(),
        agents: () => ctx.agent.list(),
        plugins: () => ctx.plugin.list(),
      };
      for (const [kind, read] of Object.entries(reads)) {
        try {
          listing[kind] = slim(await read());
        } catch (error) {
          listing[kind] = { error: String((error && error.message) || error) };
        }
      }
      note(`listing-${when}`, listing);
    };
    await report("setup");
    // Skills are scanned after setup, so the listing that counts is the one made when a model request is built.
    await ctx.session.hook("context", async () => {
      await report("context");
    });
  },
};
