// The launch check: whether the launcher started this session. The plugin awaits `checkLaunch(options)` before its
// plan; an answer `{ok: false, reason}`, a throw or a rejected promise fails setup, so every call is refused. Both
// checks may answer directly or through a promise. Until the launcher fills it, the
// check answers ok, every launch token is accepted, and the shell hook changes nothing.

// `{ok: true}` when the launch is sound, `{ok: false, reason: <string>}` on a problem.
export const checkLaunch = (options) => ({ ok: true });

// Whether the launch token the options name is accepted; the launcher's shell inputs (`config_shell`, `env_shell`)
// reach the copied shell rule only then.
export const acceptsLaunchToken = (options) => true;

// Called first in `shell.create.before`, before any other handler; it changes nothing yet.
export const onShellCreate = async (event, bridge) => {};
