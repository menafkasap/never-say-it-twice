"""Entry point: `main.py hook <Event>`, `main.py mcp`, or `main.py cli <command>`.

scripts/run starts it with `python3 -I` (isolated: no user site-packages, no PYTHON*
variables), so the plugin's own folder is put on sys.path here.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

USAGE = "usage: main.py hook <Event> | mcp | cli <command>"


def main(argv):
    if sys.version_info < (3, 7):
        return 0 if argv[:1] in (["hook"], ["mcp"]) else 1
    command, rest = (argv[0], argv[1:]) if argv else ("", [])
    if command == "hook":
        from nsit import hook
        return hook.main(rest)
    if command == "mcp":
        from nsit import mcp_server
        return mcp_server.main()
    if command == "cli":
        from nsit import cli
        return cli.main(rest)
    sys.stderr.write(USAGE + "\n")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
