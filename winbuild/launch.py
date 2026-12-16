"""Windowed executable entry point. No dependency on a system Python."""
import sys

from tracefs import desktop


if __name__ == "__main__":
    if sys.argv[1:2] == ["--self-test"]:
        from winbuild.diagnostics import run
        raise SystemExit(run(sys.argv[2:]))
    desktop.main()
