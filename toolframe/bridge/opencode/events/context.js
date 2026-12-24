// The `context` hook, awaited before each model request of any session: it first waits for the session's compaction
// run (SessionStart with the source `compact`, started at `session.compaction.ended`, `events/session.js`), bounded
// by the largest SessionStart timeout plus 30 s, adding that run's contexts to this request's system parts (an
// instruction entry put now reaches only the next request), then runs the PostToolBatch entries once for each model
// step of that session that ended since the last request (`events/batch.js`). The output style stays with
// `content.onContext`, which `index.js` calls after this handler.
import { isObject } from "../lib/runner_call.js";
import { runSteps } from "./batch.js";
import { awaitCompaction } from "./session.js";

export const onContext = async (bridge, event) => {
  await bridge.ready;
  if (bridge.state.failure || !isObject(event) || typeof event.sessionID !== "string") return;
  await awaitCompaction(bridge, event);
  await runSteps(bridge, event.sessionID, "context");
};
