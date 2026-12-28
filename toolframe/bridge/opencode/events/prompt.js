// The session's `prompt` hook: a root session's prompt starts the runner's `prompt` and waits for it; when the answer
// does not report a clean run (`clean` exactly true), whatever the cause, a file changed after setup included, the
// plugin writes the session's prompt mark and returns. The hook throws only when it cannot write that mark: opencode
// 2.2.5 answers a prompt hook that throws with an HTTP 500 before any model request, so the turn makes no tool call
// and the refusal's reason reaches no one. A child session's prompt is not sent; nor is a prompt whose root lookup
// failed, which marks its session. The plugin writes marks but never clears one: only the runner's clean `prompt`
// run does. The prompts of one session are judged one after another, in the order opencode delivered them.
//
// Before a root session's prompt entries run, its SessionStart entries do (`events/session.js`), and the session's
// count of Stop continuations starts again (`events/idle.js`).
//
// The prompt's origin: before each prompt the plugin sends through `ctx.session.prompt` (`sendPrompt` in
// `index.js`), it records the session id, the exact text and the origin (`adapter`, or `plugin` with the command
// line for a command's expansion) in this process's pending list (`recordPending`); an origin asked for that is
// neither is recorded as `plugin`, and none asked for as `adapter`. The prompt hook takes the first entry of its
// session whose text is the event's text and drops that session's entries recorded before it, each logged as a
// `pending-dropped` line; with no such entry, every entry of the session recorded so far is dropped the same way,
// and the prompt's origin is `plugin`. The runner's envelope carries `prompt_origin` and, for a command's
// expansion, `command_line`.
//
// No prompt is `harness` or `command`, the two origins a plugin may count as the owner's words. A command's
// expansion is `plugin` too: opencode runs a command through its server API's command call, so any client of that
// API can run a command this plugin registered, with arguments it chooses, and whether another plugin or the
// model's shell reaches that API is unmeasured.
//
// No prompt is `harness`: that origin would say the person typed the prompt at opencode's input, and opencode
// 2.2.5's prompt event cannot show it. The event holds `sessionID`, `messageID`, `prompt` (`text`, `files`) and
// `delivery` (recorded in `probes/payloads/opencode-2.2.5-facts/prompt-event-typed.json`; a child session's
// prompt, which opencode writes, carries the same `delivery`). Another plugin's `ctx.session.prompt` chooses the
// text, the files and the delivery (`probes/content/package/index.js` passes all three), and the ids name only the
// session and the message, so a prompt typed by the person and one injected by another plugin reach this hook
// alike. Every prompt this plugin did not send is `plugin`, which a plugin that counts `harness` and `command` as
// the owner's words reads as no one's.
//
// The prompt route: each context the runner's answer hands on is appended to the event's prompt text, after the
// runner ran the entries, as `<hook-context entry="<entry id>">` text `</hook-context>`, one block per entry, each
// after a blank line, so it becomes part of that user message; the id's `&`, `<`, `>` and `"` are written as entities.
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { TAG, isObject, text } from "../lib/runner_call.js";
import { resetStops } from "./idle.js";
import { note, runSessionStart } from "./session.js";

const ORIGINS = ["adapter", "plugin"];

// The prompts this process sent and has not seen arrive: {sessionID, text, origin, commandLine}.
const pending = [];

// Record a prompt the plugin is about to send, before it calls `ctx.session.prompt`.
export const recordPending = (sessionID, promptText, extra = {}) => {
  const asked = extra?.origin;
  const origin = asked === undefined ? "adapter" : ORIGINS.includes(asked) ? asked : "plugin";
  const commandLine = origin === "plugin" && typeof extra?.commandLine === "string" ? extra.commandLine : null;
  pending.push({ sessionID, text: promptText, origin, commandLine });
};

// The origin of a prompt the hook delivered, taken from the pending list as the module's head says.
const originOf = (bridge, event) => {
  const sessionID = event.sessionID;
  const promptText = isObject(event.prompt) ? event.prompt.text : event.prompt;
  const mine = pending.filter((entry) => entry.sessionID === sessionID);
  const match = mine.find((entry) => entry.text === promptText);
  const dropped = match ? mine.slice(0, mine.indexOf(match)) : mine;
  for (const entry of [...dropped, ...(match ? [match] : [])]) pending.splice(pending.indexOf(entry), 1);
  for (const entry of dropped) {
    note(bridge, "pending-dropped", event, null, { origin: entry.origin, text_length: String(entry.text).length });
  }
  return match ? { origin: match.origin, commandLine: match.commandLine } : { origin: "plugin", commandLine: null };
};

// An entry id as an attribute value: `&`, `<`, `>` and `"` written as entities.
const attribute = (value) => String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;")
  .replaceAll('"', "&quot;");

// The prompt text with one block per context the runner's answer hands on.
const withContexts = (promptText, answer) => {
  const blocks = [];
  for (const ending of Array.isArray(answer?.entries) ? answer.entries : []) {
    if (isObject(ending) && typeof ending.entry === "string" && typeof ending.context === "string" && ending.context) {
      blocks.push(`<hook-context entry="${attribute(ending.entry)}">${ending.context}</hook-context>`);
    }
  }
  return blocks.length ? [promptText, ...blocks].join("\n\n") : promptText;
};

// The prompt mark's file name for a root session id, or null when the id names no mark.
export const markName = (id) => {
  if (typeof id !== "string") return null;
  const name = id.replace(/[^A-Za-z0-9_.-]/gu, "_");
  return /^\.*$/.test(name) ? null : name;
};

const writeMark = (bridge, id, cause) => {
  const name = markName(id);
  if (name === null) {
    throw new Error(`${TAG} the root session id names no prompt mark (it is empty, only dots, or not a string), `
      + "so the session's prompt cannot be recorded and the prompt is refused");
  }
  try {
    mkdirSync(join(bridge.data, "prompt-marks"), { recursive: true });
    writeFileSync(join(bridge.data, "prompt-marks", name), JSON.stringify({ time: new Date().toISOString(), cause }));
  } catch (error) {
    throw new Error(`${TAG} the prompt mark of session ${id} could not be written: ${text(error)}`);
  }
};

// The prompt hook throws only when it cannot write the session's mark (above). After a failed setup it does
// nothing, since every tool call throws then.
const judgePrompt = async (bridge, event) => {
  await bridge.ready;
  if (bridge.state.failure) return;
  const prompt = isObject(event) ? event : {};
  const { origin, commandLine } = originOf(bridge, prompt);
  const root = await bridge.rootOf(prompt, prompt.messageID, null, true);
  if (root.lookup === "ok") {
    // A child session's prompt, which opencode writes: not sent.
    bridge.log("prompt-not-sent", prompt, root, prompt.messageID, null);
    return;
  }
  if (root.lookup === "failed") {
    bridge.log("prompt-not-sent", prompt, root, prompt.messageID, null);
    bridge.unrecorded.add(root.id);
    writeMark(bridge, root.id, `the prompt was not sent, since the root session lookup failed: ${root.why}`);
    return;
  }
  if (root.lookup === "not-needed") {
    // The event's session is a root session: a subagent's prompt starts no session and keeps the root's count.
    resetStops(bridge, root.id);
    await runSessionStart(bridge, prompt, root);
  }
  let cause = null;
  try {
    const answer = await bridge.runRunner("prompt", {
      ...bridge.envelope(event, root), prompt_origin: origin,
      ...(commandLine !== null ? { command_line: commandLine } : {}),
    }, bridge.budgetMs("UserPromptSubmit", null));
    if (isObject(prompt.prompt) && typeof prompt.prompt.text === "string") {
      prompt.prompt.text = withContexts(prompt.prompt.text, answer);
    }
    if (answer.clean !== true) cause = "the runner's prompt answer did not report a clean run";
  } catch (error) {
    // A file changed after setup is one such failure: the mark is written, and the next watched call is refused
    // naming the file.
    cause = text(error);
  }
  if (cause === null) {
    bridge.unrecorded.delete(root.id);
    return;
  }
  bridge.unrecorded.add(root.id);
  writeMark(bridge, root.id, cause);
};

// The prompts of one session run one after another, in the order opencode delivered them, so the last delivered
// prompt's outcome is the last mark written and the last change to the unrecorded set. They are keyed by the
// event's session id, which is the root id of every prompt that is sent or marks its session.
export const onPrompt = (bridge, event) => {
  const key = isObject(event) ? event.sessionID : undefined;
  const run = (bridge.promptRuns.get(key) ?? Promise.resolve()).then(() => judgePrompt(bridge, event));
  const done = run.then(() => {}, () => {});
  bridge.promptRuns.set(key, done);
  done.then(() => {
    if (bridge.promptRuns.get(key) === done) bridge.promptRuns.delete(key);
  });
  return run;
};
