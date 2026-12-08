"""Check Linux keeper PID ownership without signalling processes or reading their environment."""
import argparse
import os
from pathlib import Path


def _read_at(directory, name):
    with os.fdopen(os.open(name, os.O_RDONLY, dir_fd=directory), "rb") as stream:
        return stream.read()


def _credentials(directory):
    rows = [line.split()[1:] for line in _read_at(directory, "status").splitlines()
            if line.startswith(b"Uid:")]
    if len(rows) != 1 or len(rows[0]) != 4 or not all(v.isdigit() for v in rows[0]):
        return None
    return tuple(int(v) for v in rows[0][:2])


def _inspect(directory, root, mode):
    credentials = _credentials(directory)
    if credentials is None:
        return None
    real_match = credentials[0] == os.getuid()
    effective_match = credentials[1] == os.geteuid()
    if not real_match and not effective_match:
        return False
    if not real_match or not effective_match:
        return None

    raw = _read_at(directory, "cmdline")
    if not raw:  # exited/zombie process
        return False
    argv = raw.split(b"\0")
    if argv[-1]:
        return None  # incomplete or altered procfs argument data
    # haw has an /usr/bin/env bash shebang; the intermediate exec can
    # briefly contain one extra argv element before bash starts.
    if len(argv) == 5 and os.path.basename(argv[0]) == b"env" and os.path.basename(argv[1]) == b"bash":
        argv = argv[1:]
    if len(argv) < 4 or argv[2] != os.fsencode(mode):
        return False

    root = root.resolve()
    script = Path(os.fsdecode(argv[1]))
    cwd = None
    if not script.is_absolute():
        cwd = os.readlink("cwd", dir_fd=directory)
        if not Path(cwd).is_absolute() or cwd.endswith(" (deleted)"):
            return None
        script = Path(cwd) / script
    script = script.resolve()
    if script == (root / "haw").resolve():
        return None  # possible launcher still transitioning to exec
    if script != (root / "cli.py").resolve():
        return False
    if len(argv) != 4:
        return None  # possible manually launched service with additional options

    # A matching script/mode with an unverifiable or replaced interpreter may
    # still be ours. Do not start a duplicate in that case.
    expected = (root / ".venv/bin/python").stat()
    actual = os.stat("exe", dir_fd=directory)
    if not os.path.samestat(actual, expected):
        return None
    # A process can exec or change its credentials/cwd without changing PID.
    if _credentials(directory) != credentials or _read_at(directory, "cmdline") != raw:
        return None
    if cwd is not None and os.readlink("cwd", dir_fd=directory) != cwd:
        return None
    if not os.path.samestat(actual, os.stat("exe", dir_fd=directory)):
        return None
    return True


def _confirm_absent(pid):
    # hidepid can make an existing process look absent in procfs. A pidfd
    # checks existence without sending a signal. Only ESRCH confirms absence.
    opener = getattr(os, "pidfd_open", None)
    if opener is None:
        return None
    try:
        fd = opener(pid, 0)
    except ProcessLookupError:
        return False
    except (OSError, ValueError, OverflowError):
        return None
    os.close(fd)
    return None


def owns_process(root, pid_text, mode, *, proc_root=Path("/proc")):
    """True for our exact service, False for a stale/foreign PID, None if uncertain.

    Use the real/effective UIDs from status, not procfs directory ownership.
    Pin the process directory for all metadata reads, and confirm the PID still
    identifies that directory. This is a snapshot, not a listener health check.
    """
    if mode not in ("serve", "web"):
        return None
    if not pid_text.isascii() or not pid_text.isdecimal():
        return False
    try:
        pid = int(pid_text)
    except ValueError:
        return False
    if pid < 1:
        return False
    if not proc_root.is_dir():
        return None
    entry = proc_root / str(pid)
    try:
        directory = os.open(entry, os.O_RDONLY | os.O_DIRECTORY)
    except FileNotFoundError:
        return _confirm_absent(pid)
    except OSError:
        return None
    try:
        result = _inspect(directory, root, mode)
        # Recheck negative classifications too: an exec can change the
        # identity of the same process while the directory remains pinned.
        if result is False and _inspect(directory, root, mode) is not False:
            return None
        if not os.path.samestat(os.fstat(directory), entry.stat()):
            return None
        return result
    except (OSError, ValueError, RuntimeError):
        return None
    finally:
        os.close(directory)


def main():
    # A PID file containing --help must never produce the healthy exit code 0.
    parser = argparse.ArgumentParser(description=__doc__, add_help=False)
    parser.add_argument("mode", choices=("serve", "web"))
    parser.add_argument("pid")
    args = parser.parse_args()
    result = owns_process(Path(__file__).resolve().parent, args.pid, args.mode)
    # Reserve 3 for a confirmed stale PID; Python failures normally exit 1.
    return 0 if result is True else 3 if result is False else 2


if __name__ == "__main__":
    raise SystemExit(main())
