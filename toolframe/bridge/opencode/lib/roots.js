// The root session of an event's session: `parentID` is walked through `ctx.session.get` for at most 4 levels within
// 10 s; the answer is kept per session for tool calls, every prompt walks it again, and a failed lookup is logged and
// tried again on the next call.
import { text, isObject } from "./runner_call.js";

const LOOKUP_LEVELS = 4;
const LOOKUP_MS = 10000;

// `bridge` holds `ctx`, `roots` (a Map of session id to the lookup's promise) and `log`.
export const createRoots = (bridge) => {
  const walk = async (sessionID) => {
    // A failed lookup judges the call under the event's own session id, or null when that id is not a string.
    const failed = (why) => ({ id: typeof sessionID === "string" ? sessionID : null, lookup: "failed", why });
    if (typeof sessionID !== "string" || !sessionID) return failed("the event names no session");
    let timer;
    const late = new Promise((done) => {
      timer = setTimeout(() => done(failed(`the lookup took more than ${LOOKUP_MS} ms`)), LOOKUP_MS);
    });
    const climb = (async () => {
      let id = sessionID;
      for (let level = 0; level <= LOOKUP_LEVELS; level += 1) {
        const info = await bridge.ctx.session.get({ sessionID: id });
        if (!isObject(info)) return failed(`ctx.session.get gave no session for ${id}`);
        const parent = info.parentID;
        if (typeof parent !== "string" || parent === "") return { id, lookup: level === 0 ? "not-needed" : "ok" };
        id = parent;
      }
      return failed(`the session has more than ${LOOKUP_LEVELS} levels of parents`);
    })().catch((error) => failed(text(error)));
    try {
      return await Promise.race([climb, late]);
    } finally {
      clearTimeout(timer);
    }
  };

  // The root session of an event's session: kept per session for tool calls; `fresh` walks it again (a prompt
  // does, since a session first seen as a root may later have a parent) and keeps the new answer.
  const rootOf = async (event, callId, tool, fresh = false) => {
    const sessionID = event.sessionID;
    let found = typeof sessionID === "string" && !fresh ? bridge.roots.get(sessionID) : undefined;
    if (!found) {
      found = walk(sessionID);
      if (typeof sessionID === "string") bridge.roots.set(sessionID, found);
    }
    const root = await found;
    if (root.lookup === "failed") {
      if (typeof sessionID === "string" && bridge.roots.get(sessionID) === found) bridge.roots.delete(sessionID);
      bridge.log("lookup-failed", event, root, callId, tool);
    }
    return root;
  };

  return { walk, rootOf };
};
