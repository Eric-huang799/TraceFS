"""JSON worker entry point; the C# front end owns dialogs and registration."""
import sys


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--worker" not in argv:
        return 2
    args = [arg for arg in argv if arg != "--worker"]
    if not args:
        return 2
    from tracefs.snapshot_worker import run
    return run(args[0])


if __name__ == "__main__":
    sys.exit(main())
