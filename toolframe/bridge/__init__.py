"""The typed bridge's opencode adapter: a runner that runs listed Claude Code hook entries as published.

`runner.py` is run as `python -I runner.py <plan|pre|post|prompt|status> --options <file>` from this folder, on the
standard library only, and imports its siblings by putting this folder on `sys.path`; `allowed.py` holds the list's
check (`python -m toolframe.bridge.allowed --check`). Nothing here is imported by the rest of toolframe.
"""
