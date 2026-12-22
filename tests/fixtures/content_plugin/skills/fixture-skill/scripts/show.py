"""The fixture skill's script: prints a marker, its own path, its arguments and the two plugin variables."""

import os
import sys

print('FIXTURE-SCRIPT-RAN', os.path.abspath(__file__).replace('\\', '/'), sys.argv[1:],
      'CLAUDE_PLUGIN_ROOT=' + os.environ.get('CLAUDE_PLUGIN_ROOT', '<unset>'),
      'CLAUDE_PLUGIN_DATA=' + os.environ.get('CLAUDE_PLUGIN_DATA', '<unset>'))
