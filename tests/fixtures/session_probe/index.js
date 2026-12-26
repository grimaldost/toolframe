// A measuring plugin for opencode 2.2.5 test homes (promise form, `{id, setup}`). It logs the hook points and bus
// events the adapter's session events rest on to `<out>/events.jsonl`, one line per observation with a sequence
// number and a time, and, by its options, adds a marker text through one route, so the stub's recorded requests show
// where that route lands. It runs no hook entry.
//
// options: `out` (the log folder); `post_route`: "instruction" or "synthetic", put or admitted in the first
// `execute.after` of the session; `prompt_entries`: a list of values, the n-th prompt of the process putting the n-th
// value under the key `probe.entry` (an empty string included); `compact_after_calls`: compact the session after that
// many `execute.after` events; `compact_at_idle`: compact the session at its first idle in the process, as a manual
// compaction at the end of a run.
import { appendFileSync, mkdirSync } from "node:fs";
import { join } from "node:path";

let seq = 0;
let compactedAtIdle = false;
let out = null;

const compact = (value, depth = 0) => {
  if (value === null || value === undefined) return null;
  if (typeof value === "string") return value.length > 4000 ? `${value.slice(0, 4000)}...[${value.length}]` : value;
  if (typeof value !== "object") return typeof value === "function" ? "[function]" : value;
  if (depth > 6) return "[depth]";
  if (Array.isArray(value)) return value.slice(0, 100).map((item) => compact(item, depth + 1));
  const found = {};
  for (const key of Object.keys(value)) {
    try {
      found[key] = compact(value[key], depth + 1);
    } catch (error) {
      found[key] = `[unreadable ${error?.message ?? error}]`;
    }
  }
  return found;
};

const log = (kind, data) => {
  seq += 1;
  if (!out) return;
  try {
    appendFileSync(join(out, "events.jsonl"), JSON.stringify({ seq, t: Date.now(), kind, data: compact(data) }) + "\n");
  } catch {
    // A lost line changes no measurement but its own.
  }
};

const settle = async (label, fn, ms = 15000) => {
  let timer;
  const late = new Promise((done) => {
    timer = setTimeout(() => done({ ok: false, error: `no answer within ${ms} ms` }), ms);
  });
  const answer = (async () => {
    try {
      return { ok: true, answer: await fn() };
    } catch (error) {
      return { ok: false, error: String(error?.message ?? error) };
    }
  })();
  const result = await Promise.race([answer, late]);
  clearTimeout(timer);
  log(`call.${label}`, result);
  return result;
};

export default {
  id: "toolframe-session-measure",
  async setup(ctx) {
    const options = ctx.options ?? {};
    out = options.out ?? null;
    if (out) mkdirSync(out, { recursive: true });
    let afters = 0;
    let prompts = 0;
    let posted = false;
    log("setup", { location: ctx.location ?? null, options });

    (async () => {
      try {
        for await (const event of ctx.event.subscribe({ signal: new AbortController().signal })) {
          const type = String(event?.type ?? "");
          if (/compaction|step|execution|tool\.|inbox|instructions/.test(type)) log("event", event);
        }
      } catch (error) {
        log("event.error", { error: String(error?.message ?? error) });
      }
    })();

    await ctx.session.hook("prompt", async (event) => {
      prompts += 1;
      log("hook.prompt", event);
      const values = Array.isArray(options.prompt_entries) ? options.prompt_entries : [];
      if (prompts <= values.length) {
        await settle("instructions.put.prompt", () => ctx.session.instructions.entry.put({
          sessionID: event.sessionID, key: "probe.entry", value: values[prompts - 1],
        }));
      }
    });
    await ctx.session.hook("context", (event) => {
      log("hook.context", { sessionID: event.sessionID, agent: event.agent, message_count: (event.messages ?? []).length });
    });
    await ctx.session.hook("compaction", (event) => {
      log("hook.compaction", { sessionID: event.sessionID, message_count: (event.messages ?? []).length });
    });
    await ctx.session.hook("experimental.idle", async (event) => {
      log("hook.idle", event);
      if (options.compact_at_idle && !compactedAtIdle) {
        compactedAtIdle = true;
        await settle("compact.idle", () => ctx.session.compact({ sessionID: event.sessionID }));
      }
    });
    await ctx.tool.hook("execute.before", (event) => {
      log("hook.execute.before", { tool: event.tool, id: event.id, messageID: event.messageID, sessionID: event.sessionID,
        input: event.input });
    });
    await ctx.tool.hook("execute.after", async (event) => {
      afters += 1;
      log("hook.execute.after", { tool: event.tool, id: event.id, messageID: event.messageID, sessionID: event.sessionID,
        status: event.status });
      if (options.post_route && !posted) {
        posted = true;
        const marker = `PROBE-POST-${options.post_route.toUpperCase()}-MARKER`;
        if (options.post_route === "instruction") {
          await settle("instructions.put.post", () => ctx.session.instructions.entry.put({
            sessionID: event.sessionID, key: "probe.post", value: marker,
          }));
        } else {
          await settle("synthetic.post", () => ctx.session.synthetic({ sessionID: event.sessionID, text: marker }));
        }
      }
      if (options.compact_after_calls && afters === options.compact_after_calls) {
        const sessionID = event.sessionID;
        setTimeout(() => settle("compact", () => ctx.session.compact({ sessionID })), 10);
      }
    });
  },
};
