// The plugin's calls to the bridge's runner: starting a process from an argument array, killing its tree past the
// plugin's timeout, reading its one JSON answer, and the guarded files the plan was built from.
//
// - The runner is `<bridge folder>/runner.py`, the bridge folder being the parent of the plugin's folder. It is
//   started as `<python> -I -B runner.py <command> --options <options file>`, never through a shell, with the bridge
//   folder as its working folder, so it writes no bytecode beside the bridge; each call starts its own.
// - A runner that does not start, exits non-zero, answers anything but one JSON object, or runs past the plugin's
//   timeout is a failure with `[toolframe bridge]`; past the timeout its process tree is killed first.
// - The files the plan is built from are kept by their SHA-256 at setup; before each runner call, and again after it
//   answers, they are read again, and a file that changed after setup is a runner failure.
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

export const TAG = "[toolframe bridge]";
export const BRIDGE = dirname(dirname(dirname(fileURLToPath(import.meta.url))));
export const RUNNER = join(BRIDGE, "runner.py");
export const TABLE = join(BRIDGE, "tables", "opencode.toml");
// The plugin's wait beyond an entry's own timeout: the interpreter's start, the plan's building, the guard's git reads,
// the log lock's wait and the ending of a timed-out entry all come out of it.
export const MARGIN_S = 30;
// The interpreter's flags for every process the plugin starts: isolated, and no bytecode written.
export const PYTHON_FLAGS = ["-I", "-B"];
const KILL_WAIT_MS = 5000;
// The type table is TOML; it is read by the same interpreter as the runner, with the standard library's reader.
const TABLE_READER = "import json, sys, tomllib; print(json.dumps(tomllib.load(open(sys.argv[1], 'rb'))))";

export const text = (error) => String(error?.message ?? error);
export const isObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
const tail = (value) => String(value ?? "").trim().slice(-400);

// Kill a started process and everything it started: its process tree on Windows, its process group elsewhere.
export const killTree = (child) => new Promise((done) => {
  const fallback = () => {
    try {
      child.kill("SIGKILL");
    } catch {
      // The process has ended already.
    }
  };
  if (!child.pid) {
    done();
    return;
  }
  if (process.platform !== "win32") {
    try {
      process.kill(-child.pid, "SIGKILL");
    } catch {
      fallback();
    }
    done();
    return;
  }
  const system = process.env.SystemRoot || process.env.windir || "C:\\Windows";
  let killer;
  try {
    killer = spawn(join(system, "System32", "taskkill.exe"), ["/F", "/T", "/PID", String(child.pid)],
      { stdio: "ignore", windowsHide: true, shell: false });
  } catch {
    fallback();
    done();
    return;
  }
  const cap = setTimeout(() => {
    fallback();
    done();
  }, KILL_WAIT_MS);
  killer.on("error", () => {
    clearTimeout(cap);
    fallback();
    done();
  });
  killer.on("close", () => {
    clearTimeout(cap);
    done();
  });
});

// Run the interpreter with `args` from the bridge folder, `input` on stdin; resolves {code, signal, stdout, stderr},
// or rejects with a `[toolframe bridge]` error when it does not start or runs past `timeoutMs`.
export const runProcess = (python, args, input, timeoutMs, label) => new Promise((resolve, reject) => {
  let child;
  try {
    child = spawn(python, args, {
      cwd: BRIDGE, env: process.env, stdio: ["pipe", "pipe", "pipe"], windowsHide: true, shell: false,
      detached: process.platform !== "win32",
    });
  } catch (error) {
    reject(new Error(`${TAG} ${label} did not start: ${text(error)}`));
    return;
  }
  let stdout = "";
  let stderr = "";
  let settled = false;
  let timedOut = false;
  const settle = (fn, value) => {
    if (settled) return;
    settled = true;
    clearTimeout(timer);
    fn(value);
  };
  const timer = setTimeout(() => {
    timedOut = true;
    killTree(child).then(() => {
      for (const stream of [child.stdin, child.stdout, child.stderr]) stream?.destroy();
      settle(reject, new Error(`${TAG} ${label} did not answer within ${timeoutMs} ms (the plugin's timeout), `
        + "so it was stopped and the call is refused"));
    });
  }, timeoutMs);
  child.stdout.setEncoding("utf8");
  child.stderr.setEncoding("utf8");
  child.stdout.on("data", (chunk) => (stdout += chunk));
  child.stderr.on("data", (chunk) => (stderr += chunk));
  child.on("error", (error) => {
    if (!timedOut) settle(reject, new Error(`${TAG} ${label} did not start: ${text(error)}`));
  });
  child.on("close", (code, signal) => {
    if (!timedOut) settle(resolve, { code, signal, stdout, stderr });
  });
  child.stdin.on("error", () => {});
  child.stdin.end(input);
});

// One JSON object from a process that exited 0, or a `[toolframe bridge]` error.
export const readObject = (result, label) => {
  if (result.code !== 0) {
    throw new Error(`${TAG} ${label} exited ${result.code ?? result.signal}, which is a failure: ${tail(result.stderr)}`);
  }
  let answer;
  try {
    answer = JSON.parse(result.stdout);
  } catch {
    throw new Error(`${TAG} ${label} did not answer one JSON object: ${tail(result.stdout) || "(no output)"}`);
  }
  if (!isObject(answer)) throw new Error(`${TAG} ${label} answered JSON that is not an object`);
  return answer;
};

// The margin a plugin instance uses: `MARGIN_S`, or the test option `test_margin_s` when the options give a positive
// number (test homes only, so a test of a deadline need not wait out the real one).
export const marginOf = (options) => {
  const value = isObject(options) ? options.test_margin_s : undefined;
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? value : MARGIN_S;
};

// The type table, read by the interpreter the runner runs under, within `marginS` seconds.
export const readTable = async (python, marginS = MARGIN_S) => {
  const label = "the type table reader";
  return readObject(await runProcess(python, [...PYTHON_FLAGS, "-c", TABLE_READER, TABLE], "", marginS * 1000,
    label), label);
};

// A file's SHA-256, or what kept it from being read: an absent file is kept as absent.
export const fingerprint = (path) => {
  try {
    return createHash("sha256").update(readFileSync(path)).digest("hex");
  } catch (error) {
    return error?.code === "ENOENT" ? "absent" : `unreadable: ${error?.code ?? text(error)}`;
  }
};

// The runner calls of one plugin instance. `bridge` holds `python`, `optionsFile` and `state.guarded`, the
// [path, digest] pairs kept at setup.
export const createRunner = (bridge) => {
  // A file the plan was built from that no longer has its setup SHA-256 is a runner failure: checked before the
  // runner starts and again after it answers, since the runner reads the files while it runs.
  const checkGuarded = (label, consequence) => {
    const changed = bridge.state.guarded.find(([path, digest]) => fingerprint(path) !== digest);
    if (!changed) return;
    throw new Error(`${TAG} ${changed[0]} changed after the plugin set up; the plan the plugin keeps was `
      + `built from it, so ${consequence} and the call is refused until the file is restored`);
  };

  const runRunner = async (command, body, timeoutMs) => {
    const label = `the runner's ${command}`;
    if (command !== "plan") checkGuarded(label, `${label} is not started`);
    const result = await runProcess(bridge.python, [...PYTHON_FLAGS, RUNNER, command, "--options", bridge.optionsFile],
      JSON.stringify(body), timeoutMs, label);
    const answer = readObject(result, label);
    if (command !== "plan") checkGuarded(label, `the answer of ${label} is not accepted`);
    return answer;
  };

  return { checkGuarded, runRunner };
};
