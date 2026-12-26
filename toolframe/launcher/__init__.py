"""The launcher: the only way a session starts with the typed bridge's opencode adapter.

`toolframe run --policy <file> --home <dir> [--] [<opencode arguments>]` (or `python -m toolframe.launcher run ...`)
checks the policy, the working folder, its repositories and the environment, renders an opencode home under `<dir>`,
runs the load canary, starts the relay, and starts opencode with the adapter, watching its configuration every 2 s.
A refused start exits 3 with one stderr line `launcher: refused: <reason>`, before any opencode process exists.
`toolframe record-policy --policy <file>` records the policy's SHA-256 in `<file>.sha256`; a changed policy is shown
and recorded at a start only after a confirmation typed at the terminal. `toolframe setup` does the owner's one-time
work and writes the policy; `toolframe status` shows the adapter's entries, losses and last decisions.

README.md beside this file states the two profiles, the owner's setup and the protections carried.
Nothing in this package imports `toolframe.bridge` before `__main__` has turned bytecode writing off.
"""
