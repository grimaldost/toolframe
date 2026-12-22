// The session's `prompt` hook: a root session's prompt starts the runner's `prompt` and waits for it; when the answer
// does not report a clean run (`clean` exactly true), whatever the cause, a file changed after setup included, the
// plugin writes the session's prompt mark and returns. The hook throws only when it cannot write that mark: opencode
// 2.2.5 answers a prompt hook that throws with an HTTP 500 before any model request, so the turn makes no tool call
// and the refusal's reason reaches no one. A child session's prompt is not sent; nor is a prompt whose root lookup
// failed, which marks its session. The plugin writes marks but never clears one: only the runner's clean `prompt`
// run does. The prompts of one session are judged one after another, in the order opencode delivered them.
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { TAG, isObject, text } from "../lib/runner_call.js";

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
  let cause = null;
  try {
    const answer = await bridge.runRunner("prompt", bridge.envelope(event, root), bridge.budgetMs("UserPromptSubmit", null));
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
