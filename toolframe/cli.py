"""The `toolframe` console command: `toolframe setup`, `toolframe run`, `toolframe record-policy` and
`toolframe status`, the launcher's commands (`toolframe/launcher/README.md`).

Bytecode writing is turned off first, before the launcher or the bridge is imported.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True


def main(argv: list[str] | None = None) -> int:
    from toolframe.launcher.__main__ import main as launcher_main

    return launcher_main(argv, prog='toolframe')


if __name__ == '__main__':
    raise SystemExit(main())
