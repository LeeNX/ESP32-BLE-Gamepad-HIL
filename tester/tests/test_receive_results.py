"""tester/receive-results.py, and desktop/unattended.py's tar shipping into it. No hardware, no ssh: the receiver
reads its request from $SSH_ORIGINAL_COMMAND as it does under a pinned key, and a local destination runs the same
script. CI runs these on Linux and Windows (.github/actions/desktop-collect).

    python -m pytest tester/tests -p no:cacheprovider
"""

import importlib.util
import io
import os
import pathlib
import subprocess
import sys
import tarfile

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = REPO / "tester" / "receive-results.py"
_spec = importlib.util.spec_from_file_location("receive_results", SCRIPT)
rr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rr)


def tar_of(members):
    """A tar stream from (name, data-or-None-for-a-dir, extra TarInfo settings) tuples."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        for name, data, extra in members:
            ti = tarfile.TarInfo(name)
            for k, v in (extra or {}).items():
                setattr(ti, k, v)
            if data is None and ti.type == tarfile.REGTYPE and not extra:
                ti.type = tarfile.DIRTYPE
            if data is not None:
                ti.size = len(data)
            t.addfile(ti, io.BytesIO(data) if data is not None else None)
    buf.seek(0)
    return buf


def run_script(root, request, data=b""):
    env = dict(os.environ, SSH_ORIGINAL_COMMAND=request)
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(root)],
        input=data,
        capture_output=True,
        env=env,
        timeout=60,
    )


@pytest.mark.parametrize(
    "cmd",
    [
        None,
        "",
        "rsync --server -logDtpre.iLsfxC . .",
        "hil-receive 2 pc",
        "hil-receive 1 ../etc",
        "hil-receive 1 .",
        "hil-receive 1 a/b",
        "hil-receive 1 pc extra",
        "hil-receive 1 pc probe more",
    ],
)
def test_refuses_other_requests(cmd):
    with pytest.raises(rr.Refused):
        rr.parse_request(cmd)


def test_parses_its_requests():
    assert rr.parse_request("hil-receive 1 binky-windows") == ("binky-windows", False)
    assert rr.parse_request("hil-receive 1 binky-windows probe") == ("binky-windows", True)


def test_receives_a_run_directory_and_keeps_times(tmp_path):
    stream = tar_of(
        [
            ("20261227T125547Z", None, None),
            ("20261227T125547Z/summary.json", b'{"pytest_rc": 0}\n', {"mtime": 1_798_360_000}),
            ("20261227T125547Z/sub/pytest.log", b"41 passed\n", {"mtime": 1_798_360_100}),
        ]
    )
    files, total = rr.receive(tmp_path, "pc", stream)
    assert (files, total) == (2, 27)
    got = tmp_path / "pc" / "20261227T125547Z"
    assert (got / "summary.json").read_text() == '{"pytest_rc": 0}\n'
    assert int((got / "sub" / "pytest.log").stat().st_mtime) == 1_798_360_100
    assert not list(got.rglob("*.partial"))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_files_get_the_umask_mode_not_mkstemps(tmp_path):
    rr.receive(tmp_path, "pc", tar_of([("runs.jsonl", b"x\n", {"mode": 0o600})]))
    assert (tmp_path / "pc" / "runs.jsonl").stat().st_mode & 0o777 == rr.FILE_MODE


def test_a_file_sent_again_replaces_the_old_one(tmp_path):
    rr.receive(tmp_path, "pc", tar_of([("runs.jsonl", b"one\n", None)]))
    rr.receive(tmp_path, "pc", tar_of([("runs.jsonl", b"one\ntwo\n", None)]))
    assert (tmp_path / "pc" / "runs.jsonl").read_text() == "one\ntwo\n"


@pytest.mark.parametrize(
    "name",
    [
        "/etc/passwd",
        "../outside",
        "a/../../outside",
        "C:/x",
        "a\\b",
        "x/.f.partial",
        "/".join("d" * 9),
    ],
)
def test_refuses_paths_outside_or_odd(tmp_path, name):
    with pytest.raises(rr.Refused):
        rr.receive(tmp_path, "pc", tar_of([(name, b"x", None)]))
    assert not (tmp_path.parent / "outside").exists()


@pytest.mark.parametrize(
    "extra",
    [
        {"type": tarfile.SYMTYPE, "linkname": "/etc/passwd"},
        {"type": tarfile.LNKTYPE, "linkname": "other"},
        {"type": tarfile.CHRTYPE},
        {"type": tarfile.FIFOTYPE},
    ],
)
def test_refuses_anything_but_files_and_directories(tmp_path, extra):
    with pytest.raises(rr.Refused):
        rr.receive(tmp_path, "pc", tar_of([("run/link", None, extra)]))
    assert not (tmp_path / "pc" / "run" / "link").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need a privilege on Windows")
def test_never_writes_through_a_symlink_on_disk(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "root"
    (root / "pc").mkdir(parents=True)
    (root / "pc" / "run").symlink_to(outside)
    (root / "pc" / "runs.jsonl").symlink_to(outside / "f")
    with pytest.raises(rr.Refused):
        rr.receive(root, "pc", tar_of([("run/x", b"x", None)]))
    with pytest.raises(rr.Refused):
        rr.receive(root, "pc", tar_of([("runs.jsonl", b"x", None)]))
    assert list(outside.iterdir()) == []


def test_refuses_a_stream_over_the_size_bound(tmp_path, monkeypatch):
    monkeypatch.setattr(rr, "MAX_BYTES", 10)
    with pytest.raises(rr.Refused):
        rr.receive(tmp_path, "pc", tar_of([("a", b"123456", None), ("b", b"123456", None)]))


def test_script_receives_probes_and_refuses(tmp_path):
    data = tar_of([("runs.jsonl", b"{}\n", None)]).getvalue()
    r = run_script(tmp_path, "hil-receive 1 pc", data)
    assert r.returncode == 0, r.stderr
    assert r.stdout.decode().strip() == "ok 1 files 3 bytes"
    assert run_script(tmp_path, "hil-receive 1 pc probe").returncode == 0
    r = run_script(tmp_path, "cat /etc/passwd")
    assert r.returncode == 2 and b"not a hil-receive request" in r.stderr
    r = run_script(tmp_path / "missing", "hil-receive 1 pc probe")
    assert r.returncode == 2


def test_unattended_ships_by_tar_into_a_local_folder(tmp_path, monkeypatch):
    """The sending side end to end: ship() with HIL_RESULTS_SHIP=tar and a local destination runs this script."""
    sys.path.insert(0, str(REPO / "desktop"))
    unattended = pytest.importorskip("unattended", exc_type=ImportError)
    results = tmp_path / "results"
    run = results / "20261227T125547Z"
    run.mkdir(parents=True)
    (run / "summary.json").write_text('{"pytest_rc": 0}\n')
    (results / "runs.jsonl").write_text('{"dir": "20261227T125547Z"}\n')
    dest = tmp_path / "srv"
    monkeypatch.setattr(unattended, "RESULTS", results)
    monkeypatch.setenv("HIL_RESULTS_COPY_TO", str(dest))
    monkeypatch.setenv("HIL_RESULTS_HOST_ID", "pc")
    monkeypatch.setenv("HIL_RESULTS_SHIP", "tar")
    sent, err = unattended.ship()
    assert (sent, err) == (1, None)
    assert (dest / "pc" / "20261227T125547Z" / "summary.json").read_text() == '{"pytest_rc": 0}\n'
    assert (dest / "pc" / "runs.jsonl").exists()
    assert not (dest / "pc" / "20261227T125547Z" / ".shipped").exists()
    assert (run / ".shipped").exists()
    assert unattended.ship() == (0, None)  # nothing left to send
