// `experimental.idle` of a session: the last model step's PostToolBatch entries run first (`events/batch.js`), then,
// for a root session, the Stop entries; a subagent session's idle runs no Stop entry, since no plugin registers
// SubagentStop.
//
// - The Stop payload's `last_assistant_message` is the text parts of the last assistant message that
//   `ctx.session.context` gives at idle, joined in order by line breaks; `background_tasks` is the idle event's
//   `background` list; `stop_hook_active` is true when this idle ends a continuation the plugin started for the same
//   session.
// - A Stop entry that asks to continue (a block with its reason, exit 2 with its stderr) or hands on a context
//   continues the same execution: the plugin admits the texts, joined by blank lines, as one synthetic message
//   (`ctx.session.synthetic`). At most 3 consecutive continuations run per session before a new prompt, blocks and
//   contexts counted together; a further one is logged as `stop-continuation-dropped` and not admitted.
// - Nothing here refuses anything: a failed runner call or a failed read is logged and the turn ends.
import { isObject, text } from "../lib/runner_call.js";
import { runSteps } from "./batch.js";
import { budgetMs, note, planned } from "./session.js";

export const MAX_CONTINUATIONS = 3;

const stops = (bridge) => {
  bridge.stops ??= new Map();
  return bridge.stops;
};

// A new prompt of a root session starts its count of continuations again.
export const resetStops = (bridge, sessionID) => {
  stops(bridge).delete(sessionID);
};

const lastAssistantMessage = async (bridge, sessionID) => {
  const messages = await bridge.ctx.session.context({ sessionID });
  if (!Array.isArray(messages)) return "";
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    const kind = isObject(message) ? message.type ?? message.role : null;
    if (kind !== "assistant") continue;
    const parts = Array.isArray(message.content) ? message.content : [];
    return parts.filter((part) => isObject(part) && part.type === "text" && typeof part.text === "string")
      .map((part) => part.text).join("\n");
  }
  return "";
};

export const onIdle = async (bridge, event) => {
  await bridge.ready;
  if (bridge.state.failure || !isObject(event) || typeof event.sessionID !== "string") return;
  await runSteps(bridge, event.sessionID, "experimental.idle");
  if (!planned(bridge, "Stop")) return;
  const root = await bridge.rootOf(event, null, null, true);
  if (root.lookup !== "not-needed") return;
  const held = stops(bridge).get(root.id) ?? { count: 0, active: false };
  stops(bridge).set(root.id, held);
  const active = held.active;
  held.active = false;
  let last = "";
  try {
    last = await lastAssistantMessage(bridge, event.sessionID);
  } catch (error) {
    note(bridge, "stop-read-failed", event, root, { error: text(error) });
  }
  let answer;
  try {
    answer = await bridge.runRunner("stop", {
      ...bridge.envelope(event, root), stop_hook_active: active, last_assistant_message: last,
      route: "experimental.idle",
    }, budgetMs(bridge, "Stop"));
  } catch (error) {
    note(bridge, "stop-failed", event, root, { error: text(error) });
    return;
  }
  const texts = [];
  for (const ending of Array.isArray(answer.entries) ? answer.entries : []) {
    if (!isObject(ending)) continue;
    for (const value of [ending.continue, ending.context]) {
      if (typeof value === "string" && value) texts.push(value);
    }
  }
  if (!texts.length) return;
  if (held.count >= MAX_CONTINUATIONS) {
    note(bridge, "stop-continuation-dropped", event, root, { continuations: held.count, limit: MAX_CONTINUATIONS });
    return;
  }
  held.count += 1;
  held.active = true;
  try {
    await bridge.ctx.session.synthetic({ sessionID: root.id, text: texts.join("\n\n") });
  } catch (error) {
    held.active = false;
    note(bridge, "stop-continuation-failed", event, root, { error: text(error) });
  }
};
