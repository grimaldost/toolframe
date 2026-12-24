// The launch check: whether the launcher started this session. The plugin awaits `checkLaunch(options)` before its
// plan; an answer `{ok: false, reason}`, a throw or a rejected promise fails setup, so every call is refused.
//
// The launcher makes a token for each start, passes it in the environment variable `TOOLFRAME_LAUNCH_TOKEN`, writes
// its SHA-256 to `<data_folder>/launch-token.json` and names the same digest in the option `launch_token`, so the
// rendered configuration never holds the token. The option may also name the token itself, when the token is not
// shaped as a digest. When the option is present, the session is sound only when the environment's token hashes to a
// digest-shaped option, or equals an option that is not digest-shaped, and a data folder that holds
// `launch-token.json` names the same token; opencode started from the rendered home without the launcher has no
// token in its environment and is refused, and so is one given the digest itself as its token. Without the option
// the setup is refused too, unless the entry carries `test_no_launcher: true`: a test session the launcher did not
// start, which the log line of every call and `status` then name. A value other than `true` lifts nothing.
//
// `acceptsLaunchToken(options)` answers true only for a session whose token passes that check; the launcher's shell
// inputs (`config_shell`, `env_shell`) reach the copied shell rule only then. `onShellCreate`, called first in
// `shell.create.before`, sets the call's `shell` to the launcher's fixed program (`env_shell`) in such a session, so
// the program that runs is the one the runner reads, and removes the token from the shell's environment.
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";

const ENV = "TOOLFRAME_LAUNCH_TOKEN";
const FILE = "launch-token.json";
const DIGEST = /^[0-9a-f]{64}$/;

const sha256 = (value) => createHash("sha256").update(value, "utf8").digest("hex");

// The problem with this session's token, or null when it is the launcher's.
const tokenProblem = (options) => {
  const named = options?.launch_token;
  if (typeof named !== "string" || !named) return "the option launch_token is not a launch token";
  const given = process.env[ENV];
  if (typeof given !== "string" || !given) {
    return `the launcher's token is absent from the environment (${ENV}), so the launcher did not start this session`;
  }
  const digest = sha256(given);
  const sound = DIGEST.test(named) ? digest === named : given === named;
  if (!sound) {
    return `the token in the environment (${ENV}) differs from the plugin entry's launch_token`;
  }
  const data = options?.data_folder;
  if (typeof data !== "string" || !data) return null;
  let text;
  try {
    text = readFileSync(join(data, FILE), "utf8");
  } catch (error) {
    if (error?.code === "ENOENT") return null;
    return `the data folder's ${FILE} cannot be read`;
  }
  let held;
  try {
    held = JSON.parse(text)?.sha256;
  } catch {
    return `the data folder's ${FILE} is not a launch-token record`;
  }
  if (typeof held !== "string" || !DIGEST.test(held) || held !== digest) {
    return `the data folder's ${FILE} names another launch token`;
  }
  return null;
};

const NO_TOKEN =
  "the plugin entry carries no launch_token and no test_no_launcher: true, so the launcher did not start this " +
  "session";

// `{ok: true}` when the launch is sound, `{ok: false, reason: <string>}` on a problem.
export const checkLaunch = (options) => {
  if (!options || typeof options !== "object") return { ok: false, reason: NO_TOKEN };
  if (!("launch_token" in options)) {
    return options.test_no_launcher === true ? { ok: true } : { ok: false, reason: NO_TOKEN };
  }
  const problem = tokenProblem(options);
  return problem === null ? { ok: true } : { ok: false, reason: problem };
};

// Whether the session carries the launcher's token, checked as `checkLaunch` checks it.
export const acceptsLaunchToken = (options) => {
  if (!options || typeof options !== "object" || !("launch_token" in options)) return false;
  return tokenProblem(options) === null;
};

// Called first in `shell.create.before`, before any other handler.
export const onShellCreate = async (event, bridge) => {
  const options = bridge?.options;
  if (!event || typeof event !== "object" || !acceptsLaunchToken(options)) return;
  if (typeof options.env_shell === "string" && options.env_shell) event.shell = options.env_shell;
  if (event.env && typeof event.env === "object") delete event.env[ENV];
};
