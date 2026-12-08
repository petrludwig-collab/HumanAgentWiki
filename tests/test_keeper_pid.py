"""Linux keeper PID reuse regression; no real wiki or service is started."""
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from test_install import section, shell


def generated_keeper(tmp_path, decision, *, boot=False):
    """Execute the actual generated shell, with fake launch and ownership tools."""
    work = tmp_path / "wiki"
    (work / "state").mkdir(parents=True)
    (work / ".venv/bin").mkdir(parents=True)
    (work / ".venv/bin/python").symlink_to(sys.executable)
    # Use the live pytest PID as a foreign PID, never signal it.
    for mode in ("serve", "web"):
        (work / "state" / (mode + ".pid")).write_text(str(os.getpid()))
    decisions = dict(serve=decision, web=decision) if isinstance(decision, int) else decision
    (work / "keeper_pid.py").write_text(
        "import sys\n"
        "assert sys.argv[1] in ('serve','web')\n"
        f"assert sys.argv[2] == {str(os.getpid())!r}\n"
        f"sys.exit({decisions!r}[sys.argv[1]])\n"
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    nohup = bindir / "nohup"
    nohup.write_text('#!/bin/bash\nprintf "%s\\n" "$2" >> "$HAW_TEST_STARTS"\n')
    nohup.chmod(0o755)
    start_log = tmp_path / "starts"
    calls = tmp_path / "agent-calls"
    for name, body in (("agentsmon", 'printf "%s\\n" "$*" >> "$HAW_TEST_AGENT_CALLS"'),
                       ("curl", "printf 200")):
        tool = bindir / name
        tool.write_text("#!/bin/bash\n" + body + "\n")
        tool.chmod(0o755)
    block = "cat >state/keep.sh <<KEEP" + section("cat >state/keep.sh <<KEEP", "\nKEEP\n") + "\nKEEP\n"
    result = shell(f'DIR="{work}"\nMCP_URL=http://127.0.0.1:8802/mcp\ncd "$DIR"\n' + block, tmp_path)
    assert result.returncode == 0, result.stderr
    env = {**os.environ, "PATH": str(bindir) + os.pathsep + os.environ["PATH"],
           "HAW_TEST_STARTS": str(start_log), "HAW_TEST_AGENT_CALLS": str(calls),
           "HAW_UPTIME": "60" if boot else "99999"}
    result = subprocess.run(["/bin/bash", str(work / "state/keep.sh")],
                            env=env, capture_output=True, text=True, timeout=10)
    # PID writes are synchronous, so a wrongly launched background process
    # cannot evade the negative assertion by delaying its log write.
    for mode, value in decisions.items():
        if value != 3:
            assert (work / "state" / (mode + ".pid")).read_text() == str(os.getpid())
    deadline = time.monotonic() + 2
    expected_starts = sum(value == 3 for value in decisions.values())
    while time.monotonic() < deadline:
        starts = start_log.read_text().splitlines() if start_log.exists() else []
        agent_calls = calls.read_text().splitlines() if calls.exists() else []
        if len(starts) >= expected_starts and (not boot or "restart --all" in agent_calls):
            break
        time.sleep(0.02)
    return result, starts, agent_calls


def test_keeper_replaces_foreign_live_pid(tmp_path):
    result, starts, _ = generated_keeper(tmp_path, 3)
    assert result.returncode == 0, result.stderr
    assert sorted(starts) == ["serve", "web"]


@pytest.mark.parametrize("decision", [1, 2, 127])
def test_keeper_does_not_start_on_unknown_ownership(tmp_path, decision):
    result, starts, _ = generated_keeper(tmp_path, decision)
    assert result.returncode != 0
    assert not starts


def test_keeper_boot_reload_when_web_ownership_unknown(tmp_path):
    result, starts, calls = generated_keeper(tmp_path, {"serve": 3, "web": 2}, boot=True)
    assert result.returncode == 1
    assert starts == ["serve"]
    assert calls == ["restart --help", "restart --all"]


def uid_status(real=None, effective=None):
    real = os.getuid() if real is None else real
    effective = os.geteuid() if effective is None else effective
    return f"Name:\tpython\nUid:\t{real}\t{effective}\t{effective}\t{effective}\n"


@pytest.fixture
def fake_proc(tmp_path):
    root = tmp_path / "wiki with spaces"
    (root / ".venv/bin").mkdir(parents=True)
    (root / ".venv/bin/python").symlink_to(sys.executable)
    (root / "cli.py").touch()
    proc = tmp_path / "proc"
    entry = proc / "123"
    entry.mkdir(parents=True)
    (entry / "cwd").symlink_to(root, target_is_directory=True)
    (entry / "exe").symlink_to(Path(sys.executable).resolve())
    (entry / "status").write_text(uid_status())
    return root, proc, entry


@pytest.mark.parametrize("argv,mode,expected", [
    ([".venv/bin/python", "cli.py", "serve"], "serve", True),
    (["python", "{root}/cli.py", "web"], "web", True),
    (["/usr/lib/systemd/systemd", "--user"], "web", False),
    (["python", "/elsewhere/cli.py", "serve"], "serve", False),
    (["python", "cli.py", "web"], "serve", False),
    (["python", "cli.py", "serve", ""], "serve", None),
    (["python", "cli.py", "web", "--port", "8808"], "web", None),
    (["bash", "haw", "serve"], "serve", None),
    (["nohup", "./haw", "web"], "web", None),
    (["/usr/bin/env", "bash", "./haw", "serve"], "serve", None),
    ([], "serve", False),
])
def test_exact_linux_process_identity(fake_proc, argv, mode, expected):
    from keeper_pid import owns_process
    root, proc, entry = fake_proc
    raw = b"\0".join(os.fsencode(x.format(root=root)) for x in argv) + b"\0" if argv else b""
    (entry / "cmdline").write_bytes(raw)
    assert owns_process(root, "123", mode, proc_root=proc) is expected


def test_unknown_and_missing_pid_metadata(fake_proc, monkeypatch):
    from keeper_pid import owns_process

    def missing(pid, flags):
        assert pid == 999 and flags == 0
        raise ProcessLookupError

    monkeypatch.setattr(os, "pidfd_open", missing, raising=False)
    root, proc, entry = fake_proc
    assert owns_process(root, "-123", "serve", proc_root=proc) is False
    assert owns_process(root, "0", "serve", proc_root=proc) is False
    assert owns_process(root, "999", "serve", proc_root=proc) is False
    assert owns_process(root, "123", "serve", proc_root=proc) is None
    assert owns_process(root, "123", "serve", proc_root=proc / "absent") is None


@pytest.mark.parametrize("visibility,expected", [("hidden", None), ("denied", None),
                                                   ("unsupported", None), ("gone", False)])
def test_missing_procfs_entry_requires_independent_absence(fake_proc, monkeypatch, visibility, expected):
    from keeper_pid import owns_process
    root, proc, _ = fake_proc
    opened = []

    def pidfd_open(pid, flags):
        assert pid == 999 and flags == 0
        if visibility == "gone":
            raise ProcessLookupError
        if visibility == "denied":
            raise PermissionError
        fd = os.open(os.devnull, os.O_RDONLY)
        opened.append(fd)
        return fd

    if visibility == "unsupported":
        monkeypatch.delattr(os, "pidfd_open", raising=False)
    else:
        monkeypatch.setattr(os, "pidfd_open", pidfd_open, raising=False)
    assert owns_process(root, "999", "serve", proc_root=proc) is expected
    for fd in opened:
        with pytest.raises(OSError):
            os.fstat(fd)


def test_helper_option_like_pid_is_not_healthy():
    script = Path(__file__).resolve().parents[1] / "keeper_pid.py"
    result = subprocess.run([sys.executable, str(script), "serve", "--help"],
                            capture_output=True, timeout=5)
    assert result.returncode == 2


def test_unverifiable_interpreter_or_truncated_cmdline(fake_proc):
    from keeper_pid import owns_process
    root, proc, entry = fake_proc
    (entry / "cmdline").write_bytes(b"python\0cli.py\0serve")
    assert owns_process(root, "123", "serve", proc_root=proc) is None
    (entry / "cmdline").write_bytes(b"python\0cli.py\0serve\0")
    (entry / "exe").unlink()
    (entry / "exe").symlink_to(root / "cli.py")
    assert owns_process(root, "123", "serve", proc_root=proc) is None


@pytest.mark.parametrize("kind,expected", [("own", True), ("foreign", False),
                                              ("mixed", None), ("missing", None),
                                              ("malformed", None)])
def test_process_credentials(fake_proc, kind, expected):
    from keeper_pid import owns_process
    root, proc, entry = fake_proc
    (entry / "cmdline").write_bytes(b"python\0cli.py\0serve\0")
    status = entry / "status"
    if kind == "foreign":
        status.write_text(uid_status(os.getuid()+1, os.geteuid()+1))
    elif kind == "mixed":
        status.write_text(uid_status(os.getuid(), os.geteuid()+1))
    elif kind == "missing":
        status.unlink()
    elif kind == "malformed":
        status.write_text("Uid:\tinvalid\n")
    assert owns_process(root, "123", "serve", proc_root=proc) is expected


def test_directory_owner_is_not_process_credentials(fake_proc, monkeypatch):
    from keeper_pid import owns_process
    root, proc, entry = fake_proc
    (entry / "cmdline").write_bytes(b"python\0cli.py\0serve\0")
    original_stat = os.stat

    def fake_stat(path, *args, **kwargs):
        result = original_stat(path, *args, **kwargs)
        if not isinstance(path, int) and os.fspath(path) == str(entry):
            fields = list(result)
            fields[4] = os.getuid()+1
            return os.stat_result(fields)
        return result

    monkeypatch.setattr(os, "stat", fake_stat)
    assert owns_process(root, "123", "serve", proc_root=proc) is True


def test_pid_replaced_between_cmdline_and_exe_checks(fake_proc, monkeypatch):
    from keeper_pid import owns_process
    root, proc, entry = fake_proc
    (entry / "cmdline").write_bytes(b"python\0cli.py\0serve\0")
    replacement = proc / "replacement"
    replacement.mkdir()
    (replacement / "cmdline").write_bytes(b"python\0-c\0foreign\0")
    (replacement / "cwd").symlink_to(root, target_is_directory=True)
    (replacement / "exe").symlink_to(Path(sys.executable).resolve())
    (replacement / "status").write_text(uid_status())
    original_stat = os.stat
    swapped = False

    def replace_before_exe(path, *args, **kwargs):
        nonlocal swapped
        if not swapped and not isinstance(path, int) and os.fspath(path) in ("exe", str(entry / "exe")):
            swapped = True
            entry.rename(proc / "old")
            replacement.rename(entry)
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", replace_before_exe)
    assert owns_process(root, "123", "serve", proc_root=proc) is None
    assert swapped


def test_same_cli_other_checkout_relative_path(fake_proc):
    from keeper_pid import owns_process
    root, proc, entry = fake_proc
    (entry / "cmdline").write_bytes(b"python\0cli.py\0serve\0")
    (entry / "cwd").unlink()
    (entry / "cwd").symlink_to(root.parent, target_is_directory=True)
    assert owns_process(root, "123", "serve", proc_root=proc) is False


@pytest.mark.skipif(sys.platform != "linux", reason="requires actual Linux procfs")
def test_real_linux_procfs(tmp_path):
    from keeper_pid import owns_process
    root = tmp_path / "wiki with spaces"
    (root / ".venv/bin").mkdir(parents=True)
    python = root / ".venv/bin/python"
    python.symlink_to(sys.executable)
    (root / "cli.py").write_text("import time; time.sleep(20)\n")
    process = subprocess.Popen([str(python), "cli.py", "serve"], cwd=root)
    try:
        assert owns_process(root, str(process.pid), "serve") is True
        assert owns_process(root, str(process.pid), "web") is False
        assert owns_process(root, str(os.getpid()), "serve") is False
    finally:
        process.terminate()
        process.wait(timeout=5)
