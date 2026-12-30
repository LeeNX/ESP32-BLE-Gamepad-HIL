#!/usr/bin/env python3
"""One unattended desktop run, for a scheduler to start every so often: on macOS a launchd agent
(`unattended/install-agent.sh`). What differs by OS (idle time, staying awake, Bluetooth, the lock) is hostos's.

Each start decides whether to run, and exits quietly if not:

  - another run holds the lock                                -> skip
  - the last run on this port started under --cooldown ago   -> skip
  - someone used the keyboard/mouse in --idle                 -> skip (hostos.idle_seconds: ioreg HIDIdleTime)
  - the last run on this port started under --cooldown ago   -> a soak session instead, if this port's last one
                                                                ended over --soak-gap ago (else skip)

A run then:
  1. holds the computer awake for this process's life (hostos.keep_awake: `caffeinate -i` on macOS) and turns
     Bluetooth on (hostos.bluetooth_on: blueutil);
  2. checks the board over serial ($HIL_PORT) and its link: not connected -> hostos.connect (`blueutil --connect` by
     name); still not, and the board has no bond -> `pair-assist.py --auto`; it holds a bond but the last run on this
     port also had no link while bonded (a half bond, likely) -> `pair-assist.py --clear-bonds --forget --auto` (on
     macOS both need Accessibility for this Python under launchd);
  3. runs the desktop suite (`pytest --no-flash`, the board's own profile; $HIL_BUNDLE, $HIL_UNITY_PROBE and the
     other conftest variables pass through), with a time limit;
  4. writes results/unattended/<UTC time>/ (pytest.log, junit.xml, observations.json, summary.json), points
     results/unattended/latest at it and appends summary.json's line to results/unattended/runs.jsonl;
  5. ships results, if $HIL_RESULTS_COPY_TO is set (below).

A soak session (the rig's and the Pi's idle soak, host/hil/soakcycle.py, with this Mac as the BLE host;
desktop/soak/test_desktop_soak.py has what a cycle does) needs the board on serial and its link already up: it doesn't
pair or Forget, the suite runs do that. It runs --soak-min minutes, or until someone uses the Mac, in
results/unattended/<host>-<board name>-<UTC time>/ (session.json, soak.csv, summary.md, pytest.log), and ships
like a run. The tester files the sessions it gets into its soak records (`host/hil/soak.py import`), so the soak
report counts this Mac as a host. A session that ran no cycle (no link, a profile hidapi can't open) is removed: it
says nothing about the board. No line in runs.jsonl: that's the suite runs' record, and their --cooldown.

Shipping. Every run directory not yet sent goes to $HIL_RESULTS_COPY_TO/<host id>/, then runs.jsonl: by rsync over
ssh, or where there's no rsync (Windows: hostos.SHIP_METHOD) as a tar stream through ssh to tester/receive-results.py,
which the far end's key for this host runs (it picks the folder there, as rrsync's did). A sent directory gets a
.shipped marker, so one that couldn't go (host down, no network) goes with the next run, or at the next agent check
(runs.jsonl too: .runs.shipped marks the last copy). Best effort: a failed copy never fails the run.

    HIL_RESULTS_COPY_TO   where to: user@host:dir or host:dir (an ssh alias), or a local dir. Unset: keep it here.
                          A remote dir must exist; user@host: (empty dir) suits a key pinned to rrsync there
    HIL_RESULTS_COPY_KEY  ssh key for that copy (default: ssh's own config)
    HIL_RESULTS_HOST_ID   this host's folder there (default: the short host name)
    HIL_RESULTS_SHIP      rsync or tar (default hostos.SHIP_METHOD: rsync on macOS, tar on Windows)
    HIL_RESULTS_SSH_RELAY an ssh master's control socket to send through (install-agent.sh sets it): macOS's Local
                          Network privacy refuses a LaunchAgent's Python, and every process it starts, any LAN
                          connection ("No route to host"); a master that launchd starts on its own makes the
                          connection instead, and rsync's ssh only talks to its socket

    .venv/bin/python unattended.py                 # what the agent runs
    .venv/bin/python unattended.py --force         # now: no idle or cooldown check (the lock still holds)
    touch results/unattended/.force-<port name>    # the next start on that port runs as --force, once
                                                   # (install-agent.sh --kick --now writes it)
    .venv/bin/python unattended.py --dry-run       # say what it would do, run nothing
    .venv/bin/python unattended.py --ship-only     # send what hasn't gone yet, run nothing
    .venv/bin/python unattended.py --soak          # a soak session now: no idle, cooldown or gap check
    .venv/bin/python unattended.py --soak --watch  # the same, with the board visible in a browser meanwhile

Exit 0 for a run whose tests passed and for a skip; 1 for failed tests; 2 for a run that couldn't start (no port,
no board, no BLE link). --ship-only: 0 once nothing is left unsent, 1 when a copy failed (a run's own shipping
never changes its exit). Standard library only, plus what the suite itself needs.
"""

import argparse
import datetime
import json
import math
import os
import pathlib
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "host"))
import hostos  # noqa: E402 -- desktop/, beside this script

from hil import soaklevels  # noqa: E402
from hil.serialdev import SerialDev, SerialError  # noqa: E402

RESULTS = HERE / "results" / "unattended"


def log(msg):
    print(f"{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')} unattended: {msg}", flush=True)


SHIP_MAX = (
    50  # run directories per attempt: a long backlog drains over a few runs, not in one long copy
)


def ship():
    """Send unsent run directories and runs.jsonl to $HIL_RESULTS_COPY_TO/<host id>/. Returns (sent, error)."""
    dest = os.environ.get("HIL_RESULTS_COPY_TO", "").strip()
    if not dest:
        return 0, None
    host_id = (
        os.environ.get("HIL_RESULTS_HOST_ID", "").strip() or socket.gethostname().split(".")[0]
    )
    key = os.environ.get("HIL_RESULTS_COPY_KEY", "").strip()
    ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"] + (["-i", key] if key else [])
    relay = os.environ.get("HIL_RESULTS_SSH_RELAY", "").strip()
    if relay:  # no socket (relay down): ssh connects by itself, which works from a shell but not from the agent
        ssh += ["-o", f"ControlPath={relay}", "-o", "ControlMaster=no"]
    # As rsync reads it: remote only when the first colon comes before any "/" (host:dir, user@host:dir), so a local
    # path with a colon in it (/Volumes/HIL:results) stays local. launchd doesn't expand ~ in a plist's
    # EnvironmentVariables: a local destination needs it done here.
    # A one-letter "host" is a Windows drive (C:\results, C:/results): local.
    host, colon, rest = dest.partition(":")
    if colon and host and "/" not in host and not (len(host) == 1 and host.isalpha()):
        remote, path = host, rest
    else:
        remote, path = "", os.path.expanduser(dest)
    path = path.rstrip("/") or (
        "/" if path.startswith("/") else ""
    )  # a trailing / goes, a root / stays
    if remote and path in ("", "~"):
        path = "."  # host:, host:~ and host:~/ all mean the remote home (ssh starts there)
    elif remote and path.startswith("~/"):
        path = path[2:]  # ssh starts in the home dir; a quoted ~ wouldn't expand there
    target = f"{path.rstrip('/')}/{host_id}"
    # The remote shell re-splits ssh's arguments and rsync's remote path (protocol 29, no --protect-args): quote them.
    remote_target = shlex.quote(target)

    def run(cmd, timeout):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            return str(e)
        return None if r.returncode == 0 else (r.stderr.strip() or f"exit {r.returncode}")[-300:]

    method = os.environ.get("HIL_RESULTS_SHIP", "").strip() or hostos.SHIP_METHOD
    if method == "tar":
        send, reachable = _tar_transport(remote, target, host_id, ssh)
    elif method == "rsync":
        send, reachable = _rsync_transport(remote, target, remote_target, ssh, run)
    else:
        return 0, f"HIL_RESULTS_SHIP={method!r}: rsync or tar"
    if not remote:
        try:
            os.makedirs(target, exist_ok=True)
        except OSError as e:
            return 0, f"mkdir {target}: {e}"

    pending = pending_dirs()
    sent, errors = 0, []
    for d in pending[:SHIP_MAX]:
        err = send(d, 120)
        if err:
            errors.append(f"{d.name}: {err}")
            # The destination itself, or just this directory? Ask the destination again: if it's gone (down,
            # unreachable), stop and try next time; if it answers, skip this directory so it can't hold back the rest.
            gone = reachable()
            if gone:
                return sent, "; ".join(errors + [f"destination: {gone}"])
            continue
        (d / ".shipped").touch()
        sent += 1
    if runs_pending():
        err = send(RESULTS / "runs.jsonl", 60)
        if err:
            errors.append(f"runs.jsonl: {err}")
        else:
            (RESULTS / ".runs.shipped").touch()
    return sent, "; ".join(errors) or None


def _rsync_transport(remote, target, remote_target, ssh, run):
    """(send(path, timeout), reachable()) by rsync: over ssh to `remote`, or to a local `target`."""
    # -rlt, not -a: the receiving end's own ownership and modes (a setgid directory's group, its umask), not this
    # Mac's. -a's -g asks for the Mac's group (staff), which the receiving account isn't in, so it falls back to its
    # own group; -p copies the Mac's modes and drops a setgid bit. Times stay: they're how a re-send skips files.
    rsync = ["rsync", "-rlt", "--exclude=.shipped"]
    if remote:
        rsync += ["-e", shlex.join(ssh)]
    to = f"{remote}:{remote_target}/" if remote else f"{target}/"

    # Remote: no ssh command of our own, only rsync, so a key the far end pins to rsync (rrsync -wo, write-only into
    # one directory) works too. rsync makes the <host id> folder itself; the folder above it must exist.
    def send(path, timeout):
        return run(rsync + [str(path), to], timeout)

    def reachable():
        """None if the destination takes a write, else why not. A dry run of results/ with every entry excluded:
        nothing is sent, and no particular file has to exist for it."""
        return run(rsync + ["--dry-run", "--exclude=*", f"{RESULTS}/", to], 30)

    return send, reachable


RECEIVE_PROTOCOL = "1"  # tester/receive-results.py's


def _tar(path):
    """`path` (a run directory, or runs.jsonl) as a gzip tar in memory, named as it is here: plain files and
    directories only, no .shipped marker, no owners. A run directory is a few MB at most."""
    import io
    import tarfile

    def keep(ti):
        if pathlib.PurePosixPath(ti.name).name == ".shipped" or not (ti.isreg() or ti.isdir()):
            return None
        ti.uid = ti.gid = 0
        ti.uname = ti.gname = ""
        return ti

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        t.add(path, arcname=path.name, filter=keep)
    return buf.getvalue()


def _tar_transport(remote, target, host_id, ssh):
    """(send(path, timeout), reachable()) by a tar stream: through ssh to `remote`, whose key for this host runs
    tester/receive-results.py (the key line picks the folder; dest's path part is not used), or unpacked into a local
    `target` by the same script."""
    receiver = HERE.parent / "tester" / "receive-results.py"

    def call(extra, data, timeout):
        request = f"hil-receive {RECEIVE_PROTOCOL} {host_id}{extra}"
        if remote:
            cmd, env = ssh + [remote, request], None
        else:  # the same script, so a local copy is checked the same way
            cmd = [sys.executable, str(receiver), str(pathlib.Path(target).parent)]
            env = dict(os.environ, SSH_ORIGINAL_COMMAND=request)
        try:
            r = subprocess.run(cmd, input=data, capture_output=True, timeout=timeout, env=env)
        except (OSError, subprocess.TimeoutExpired) as e:
            return str(e)
        if r.returncode == 0:
            return None
        return (r.stderr.decode(errors="replace").strip() or f"exit {r.returncode}")[-300:]

    def send(path, timeout):
        try:
            data = _tar(path)
        except OSError as e:
            return f"tar {path.name}: {e}"
        return call("", data, timeout)

    def reachable():
        return call(" probe", b"", 30)

    return send, reachable


def pending_dirs():
    """Run and soak session directories not sent yet, oldest first. A session still running isn't one."""
    return sorted(
        d
        for d in RESULTS.iterdir()
        if d.is_dir()
        and not d.is_symlink()
        and not (d / ".shipped").exists()
        and session_ended(d) is not False
    )


def session_ended(d):
    """None for a suite run's directory; for a soak session's, whether it has ended (session.json "ended")."""
    try:
        meta = json.loads((d / "session.json").read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return False
    return bool(isinstance(meta, dict) and meta.get("ended"))


def tidy_sessions():
    """Soak sessions a killed run left open (called holding the lock, which a session's pytest holds too, so none is
    live): one with cycles is closed as killed, to ship; one without is removed. One that ran and was killed before it was
    counted (soaks_done) is counted here."""
    for d in sorted(RESULTS.glob("*/session.json")):
        d = d.parent
        count_session(d)
        if session_ended(d) is not False:
            continue
        if not soak_cycles(d):
            shutil.rmtree(d, ignore_errors=True)
            continue
        try:
            meta = json.loads((d / "session.json").read_text())
        except (OSError, ValueError):
            meta = {}
        meta["ended"] = "killed: never finished (closed by the next start)"
        (d / "session.json").write_text(json.dumps(meta, indent=2) + "\n")
        log(f"closed {d.name}: killed before it ended")


def soak_cycles(d):
    """Cycle rows in a session's soak.csv (the header doesn't count)."""
    try:
        return max(0, len((d / "soak.csv").read_text().strip().splitlines()) - 1)
    except OSError:
        return 0


def runs_pending():
    """runs.jsonl changed since it was last sent (marker: .runs.shipped), so a failed copy of it is retried too."""
    runs, mark = RESULTS / "runs.jsonl", RESULTS / ".runs.shipped"
    return runs.exists() and (not mark.exists() or runs.stat().st_mtime > mark.stat().st_mtime)


def ship_and_log(only_if_pending=False, drain=False):
    """ship(), logged; never raises. only_if_pending: skip the ssh round trip when nothing is waiting. drain: keep
    going, SHIP_MAX directories at a time, until nothing is left or a copy fails (--ship-only; a run sends one batch
    and leaves the rest to the next). True when nothing is left unsent -- for --ship-only's exit."""
    if not os.environ.get("HIL_RESULTS_COPY_TO", "").strip():
        return True
    # Every scan of results/ is in here too, not just ship(): it runs from a test run's `finally`, and a results
    # directory that can't be listed must not replace the run's own outcome.
    try:
        if only_if_pending and not runs_pending() and not pending_dirs():
            return True
        while True:
            try:
                sent, err = ship()
            except Exception as e:  # noqa: BLE001 -- shipping is best effort
                sent, err = 0, repr(e)
            left = len(pending_dirs())
            log(
                f"shipped {sent} run(s)"
                + (f"; not all: {err}" if err else "")
                + (f"; {left} still to send" if left else "")
            )
            if not (drain and left and sent and not err):  # sent 0: no progress, don't spin
                return not err and not left and not runs_pending()
    except Exception as e:  # noqa: BLE001
        log(f"shipping skipped: couldn't scan {RESULTS} ({e!r})")
        return False


def force_marker(port):
    """results/unattended/.force-<port's file name>: one start on that port runs as --force, then it's removed."""
    return RESULTS / f".force-{pathlib.Path(port or '').name}"


def last_start(port):
    """When the last run on `port` started (runs.jsonl), as a UTC datetime; None if none. Per port: with one agent
    per board, another board's run mustn't hold this one back."""
    f = RESULTS / "runs.jsonl"
    if not f.exists():
        return None
    for ln in reversed(f.read_text().splitlines()):
        try:
            r = json.loads(ln)
            if r.get("port") == port:
                return datetime.datetime.fromisoformat(r["started"])
        except (ValueError, KeyError, AttributeError):
            continue
    return None


# A whole pair-assist: Forget (System Settings), bleak connect, bond wait (90 s), then up to 3 reconnects (~50 s each)
# when macOS made no HID device for the new bond.
PAIR_ASSIST_TIMEOUT_S = 480
# pair-assist exits for a finished pairing that has no HID device: after its reconnects, or with no reconnect possible.
PAIR_ASSIST_NO_HID = 3
PAIR_ASSIST_NO_RECONNECT = 4


def sdl3_opens(path):
    """Each SDL3 probe start of a run (tests/test_sinput.py's sdl3.open.* observations), in a line: whether it
    opened the gamepad, in how long, after how many tries, and why not. {} for a run without the probe."""
    try:
        obs = json.loads(path.read_text()).get("observations", {})
    except (OSError, ValueError, AttributeError):
        return {}
    out = {}
    for k, v in obs.items():
        if not k.startswith("sdl3.open.") or not isinstance(v, dict):
            continue
        last = (v.get("failed") or [{}])[-1]
        out[k.removeprefix("sdl3.open.")] = {
            "ok": v.get("ok"),
            "attempts": v.get("attempts"),
            **({"ready_s": v.get("ready_s")} if v.get("ok") else {}),
            **(
                {
                    "error": last.get("error") or "; ".join(last.get("output", [])[-2:]),
                    "exit": last.get("exit"),
                    "killed": last.get("killed"),
                    "link": last.get("link"),
                    "hid_devices": len((last.get("hid") or {}).get("devices") or []),
                }
                if v.get("failed")
                else {}
            ),
        }
    return out


def soak_marker(port):
    """results/unattended/.soak-<port's file name>: touched when a soak attempt on that port ends (--soak-gap)."""
    return RESULTS / f".soak-{pathlib.Path(port or '').name}"


def soak_due(port, gap_min):
    m = soak_marker(port)
    return not m.exists() or time.time() - m.stat().st_mtime >= gap_min * 60


def soaks_done(port):
    """How many sessions ran on `port`: the marker's content (empty from before the levels: 0)."""
    try:
        return int(soak_marker(port).read_text() or 0)
    except (OSError, ValueError):
        return 0


def count_session(d):
    """Count a session that ran in its port's marker, by its number there ("nth", set at its start): the highest wins, so
    counting one twice changes nothing. The marker keeps its time, which is --soak-gap's."""
    try:
        meta = json.loads((d / "session.json").read_text())
        port, nth = meta["port"], int(meta["nth"])
    except (OSError, ValueError, KeyError, TypeError):
        return  # not a soak of ours, or from before the count
    if nth <= soaks_done(port) or not soak_cycles(d):
        return
    m = soak_marker(port)
    t = m.stat().st_mtime if m.exists() else 0
    m.write_text(str(nth))
    os.utime(m, (t, t))


def soak_env(level, port):
    """(the level's name, its environment) for a session starting now. `level`: --soak-level, else by the hour."""
    own = [v for v in soaklevels.ENV.values() if os.environ.get(v, "").strip()]
    if not level and own:
        return f"own pace ({', '.join(own)})", {}
    if not level:
        level = soaklevels.pick(
            os.environ.get("HIL_SOAK_LEVELS", "").strip() or soaklevels.SCHEDULE,
            time.localtime().tm_hour,
            soaks_done(port),
            int(os.environ.get("HIL_SOAK_LIGHT_EVERY", "").strip() or soaklevels.LIGHT_EVERY),
        )
    return level, soaklevels.env(level)


def soak(a, lock):
    """One soak session on a.port (`lock`: the run lock, held by the pytest child too, as in main()). Returns the exit code: 0 for a session that ran (or had nothing to soak), 1 if it
    failed (the board restarted, an error), 2 if the board didn't answer."""
    try:
        level, pace = soak_env(a.soak_level, a.port)
    except ValueError as e:
        log(f"soak: {e}")
        return 2
    started = datetime.datetime.now(datetime.timezone.utc)
    awake = hostos.keep_awake()
    out, cycles = None, 0
    try:
        try:
            d = SerialDev(a.port)
            d.wait_ready()
            name, cfg = d.device_name(), d.config()
            # Up already, or back within half a minute (a link that just dropped): a soak doesn't mend links.
            up = False
            for _ in range(30):
                if d.connected() and d.bonds():
                    up = True
                    break
                time.sleep(1)
            d.close()
        except (SerialError, OSError) as e:
            log(f"soak: board: {e}")
            return 2
        if not up:
            log(f"soak: no BLE link to {name!r}: no session (the suite runs pair and mend links)")
            return 0
        host = socket.gethostname().split(".")[0]
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "board"
        out = RESULTS / f"{host}-{slug}-{started:%Y%m%dT%H%M%SZ}"
        out.mkdir(parents=True)
        commit = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=HERE, capture_output=True, text=True
        ).stdout.strip()
        meta = {
            "started": started.replace(microsecond=0).isoformat(),
            "commit": commit,
            "board": name,
            "port": a.port,
            "desktop": True,
            "nth": soaks_done(a.port) + 1,  # on this port, if a cycle runs (count_session)
        }
        (out / "session.json").write_text(json.dumps(meta, indent=2) + "\n")
        log(
            f"soak: {name} ({cfg.get('profile')}) on {a.port}, {a.soak_min:g} min, level {level}: {out.name}"
        )
        cmd = [
            sys.executable,
            "-m",
            "pytest",
            "soak/test_desktop_soak.py",
            "--no-flash",
            f"--port={a.port}",
            f"--profile={cfg.get('profile')}",
            "-p",
            "no:cacheprovider",
            "-q",
            "-rs",
            "-s",  # the [soak] lines (the HID device, each cycle, what a drop read instead) go to pytest.log
        ]
        env = dict(
            {**os.environ, **pace},
            HIL_SOAK_DIR=str(out),
            HIL_SOAK_RUNS="1",
            HIL_SOAK_PLAY_S=f"{a.play:g}",
            HIL_SOAK_WATCH="1"
            if a.watch
            else "",  # never from the environment: an agent's soak must give way
            HIL_SOAK_RUN_S=str(round(a.soak_min * 60)),
            PYTHONUNBUFFERED="1",
        )
        with open(out / "pytest.log", "w") as f:
            try:
                rc = subprocess.run(
                    cmd,
                    cwd=HERE,
                    env=env,
                    stdout=f,
                    stderr=subprocess.STDOUT,
                    **hostos.lock_child_kwargs(lock),
                    timeout=a.soak_min * 60 + 900,
                ).returncode
            except subprocess.TimeoutExpired:
                rc = "timeout"
        lines = (out / "pytest.log").read_text().strip().splitlines()
        # Why it didn't soak, if it said: a skip's reason (pytest -rs), else the result line.
        said = [ln for ln in lines if ln.startswith("SKIPPED")][-1:] or lines[-1:]
        cycles = soak_cycles(out)
        if not cycles:
            log(f"soak: no cycle ran (pytest {rc}: {said[0] if said else ''}); session removed")
            shutil.rmtree(out, ignore_errors=True)
            return 0
        try:
            meta = json.loads((out / "session.json").read_text())
        except (OSError, ValueError):
            pass
        if not meta.get("ended"):
            meta["ended"] = f"error: pytest exit {rc} before the session closed"
        meta["pytest_rc"] = rc
        (out / "session.json").write_text(json.dumps(meta, indent=2) + "\n")
        log(f"soak: {cycles} cycle(s), ended {meta['ended']}")
        return 0 if rc == 0 else 1
    finally:
        awake.stop()
        # Its content is the sessions that ran (soaklevels: every N-th is light), its time when this attempt ended
        # (--soak-gap).
        if cycles:
            count_session(out)
        soak_marker(a.port).write_text(str(soaks_done(a.port)))
        if out is not None:
            ship_and_log()


def last_run(port):
    """The last run's record on `port` (runs.jsonl), or None."""
    f = RESULTS / "runs.jsonl"
    if not f.exists():
        return None
    for ln in reversed(f.read_text().splitlines()):
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if isinstance(r, dict) and r.get("port") == port:
            return r
    return None


def ensure_link(d, name, summary):
    """Bring the board's link up; record how in summary["link"]. True once the board reports a link and a bond."""

    def up():
        return d.connected() and bool(d.bonds())

    if up():
        summary["link"] = "connected"
        return True
    hostos.bluetooth_on()
    tool = hostos.connect(name)
    summary["connect_how"] = tool
    if tool is not None:
        for _ in range(20):
            if up():
                summary["link"] = f"reconnected ({tool})"
                return True
            time.sleep(1)
    # Still no link. No bond on the board: pair from scratch. The board still holding a bond can be a half bond: the
    # board keeps offering keys the Mac has lost, and no number of blueutil connects mends that (clear the board's bonds,
    # Forget it on the Mac, then re-pair). But blueutil can't tell that from a good pairing that is just
    # slow to come back (--paired kept the lost entry listed; --info says "not paired" for healthy BLE pairings too),
    # and Forget destroys a good one. So Forget only when the last run on this port also ended with no link while
    # bonded: one failed connect is left alone, a half bond costs one run.
    # The previous run counts only for the same board, not just the same port: another board plugged in there
    # mustn't inherit its record.
    if not hostos.CAN_AUTO_PAIR:
        # No pairing from code here: leave the board's bonds alone (clearing them would only lose the pairing a person
        # made) and say what to do. Not "bonded": that would make a later run on a host that can pair Forget it.
        log(
            f"no BLE link to {name!r}, and {hostos.NAME} can't pair from code: pair it in the OS's Bluetooth settings"
        )
        summary["link"] = "down"
        summary["pair_assist_how"] = "pair by hand in the OS's Bluetooth settings"
        return False
    prev = last_run(d.port) or {}
    if prev.get("name") != name:
        prev = {}
    if prev.get("forget_pending"):
        # The last Forget failed after pair-assist had cleared the board's bonds (--clear-bonds goes first): the board
        # may have no bond now, but the Mac still holds its stale pairing, which plain --auto can't mend. Forget again.
        forget = True
    elif not d.bonds():
        forget = False
    elif prev.get("link") == "down" and prev.get("bonded") and hostos.CAN_FORGET:
        forget = True
    else:
        log(
            f"{name!r} is bonded but won't connect; Forget and re-pair if the next run can't connect either"
        )
        summary["bonded"] = True
        summary["link"] = "down"
        return False
    if up():  # it came back meanwhile: keep it, don't start a Forget
        summary["link"] = f"reconnected ({tool or 'by itself'})"
        return True
    how = "pair-assist --clear-bonds --forget --auto" if forget else "pair-assist --auto"
    why = (
        "a Forget is still owed from the last run"
        if prev.get("forget_pending")
        else "holds a bond the Mac has lost (half bond)"
        if forget
        else "has no bond"
    )
    summary["pair_assist_how"] = how
    log(f"{name!r} {why}: {how}")
    d.close()  # pair-assist opens the port itself; one process on it at a time
    # --clear-bonds with --forget: pair-assist's Forget drops the board's side only by banning a connected host, and
    # there is no link here. A desktop board bonds with this Mac alone, so clearing its bonds loses nothing.
    # The timeout bounds the whole child (its --timeout covers only the bond wait, not Forget's System Settings
    # steps): a hung pair-assist would hold the run lock and caffeinate, and every later start would skip.
    try:
        r = subprocess.run(
            [
                sys.executable,
                str(HERE / "pair-assist.py"),
                "--port",
                d.port,
                *(["--clear-bonds", "--forget"] if forget else []),
                "--auto",
                "--timeout",
                "90",
            ],
            capture_output=True,
            text=True,
            timeout=PAIR_ASSIST_TIMEOUT_S,
        )
        rc, out = r.returncode, r.stdout
    except subprocess.TimeoutExpired as e:
        rc = "timeout"
        out = (
            e.stdout.decode(errors="replace") if isinstance(e.stdout, bytes) else e.stdout or ""
        ) + (f"\n(killed after {PAIR_ASSIST_TIMEOUT_S} s)")
        log(f"{how} took over {PAIR_ASSIST_TIMEOUT_S} s: killed")
    summary["pair_assist"] = out[-2000:]
    summary["pair_assist_rc"] = rc
    # A Forget run that failed may have cleared the board's bonds and still left the Mac's: the next run Forgets again.
    # Recorded before the reopen, which can raise SerialError and end this run with no further state written.
    # Exits 3 and 4 are a finished pairing that macOS made no HID device for: Forgetting again wouldn't mend that.
    summary["forget_pending"] = forget and rc not in (
        0,
        PAIR_ASSIST_NO_HID,
        PAIR_ASSIST_NO_RECONNECT,
    )
    d._reopen()  # SerialError if the board went away: the caller's failed start
    # macOS can drop the HID link for a moment just after pairing: give it a few seconds before calling it down.
    for _ in range(10):
        if up():
            # Only pair-assist's own success says it (re-)paired; a link back after a failure is just a link.
            summary["link"] = (
                f"{'re-paired' if forget else 'paired'} ({how})"
                if rc == 0
                else f"connected, no HID device ({how})"
                if rc == PAIR_ASSIST_NO_HID
                else f"connected, no HID device, reconnect couldn't run ({how})"
                if rc == PAIR_ASSIST_NO_RECONNECT
                else f"connected ({how} exit {rc})"
            )
            return True
        time.sleep(1)
    # Bonded and down makes the next run Forget, so only when this pairing failed: one pair-assist just made (exit 0,
    # or 3/4: paired, no HID device) is given another run first. A failed Forget that left the board's bond: retry
    # next run.
    summary["bonded"] = rc not in (0, PAIR_ASSIST_NO_HID, PAIR_ASSIST_NO_RECONNECT) and bool(
        d.bonds()
    )
    summary["link"] = "down"
    return False


def main(argv=None):
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--port", default=os.environ.get("HIL_PORT"), help="hil_runner serial port ($HIL_PORT)"
    )
    ap.add_argument(
        "--idle",
        type=float,
        default=float(os.environ.get("HIL_UNATTENDED_IDLE_MIN", 15)),
        help="minutes without keyboard/mouse input before a run (default 15, $HIL_UNATTENDED_IDLE_MIN)",
    )
    ap.add_argument(
        "--cooldown",
        type=float,
        default=float(os.environ.get("HIL_UNATTENDED_COOLDOWN_H", 4)),
        help="hours between run starts (default 4, $HIL_UNATTENDED_COOLDOWN_H)",
    )
    ap.add_argument(
        "--markers",
        default=os.environ.get("HIL_UNATTENDED_MARKERS", ""),
        help="pytest -m expression (default: the suite's own, everything but latency)",
    )
    ap.add_argument(
        "--timeout", type=float, default=1800, help="pytest time limit, seconds (default 1800)"
    )
    ap.add_argument(
        "--soak-min",
        type=float,
        default=float(os.environ.get("HIL_UNATTENDED_SOAK_MIN", 30)),
        help="a soak session's length, minutes, when no suite run is due (default 30, "
        "$HIL_UNATTENDED_SOAK_MIN; 0: no soak sessions)",
    )
    ap.add_argument(
        "--soak-gap",
        type=float,
        default=float(os.environ.get("HIL_UNATTENDED_SOAK_GAP_MIN", 30)),
        help="minutes from the end of this port's last soak to its next, so the other boards' agents get a turn "
        "(default 30, $HIL_UNATTENDED_SOAK_GAP_MIN)",
    )
    ap.add_argument(
        "--soak-level",
        choices=list(soaklevels.LEVELS),
        help="how hard a soak works the board (default: by the hour, $HIL_SOAK_LEVELS; soaklevels.py)",
    )
    ap.add_argument("--force", action="store_true", help="skip the idle and cooldown checks")
    ap.add_argument(
        "--soak", action="store_true", help="a soak session now: no idle, cooldown or gap check"
    )
    ap.add_argument(
        "--watch",
        action="store_true",
        help="with --soak: let a browser or game see the board meanwhile, and don't stop for someone at the computer",
    )
    ap.add_argument(
        "--play",
        type=float,
        metavar="SECONDS",
        help="play like a person this long in every soak cycle, on top of its timed input (soakplay.py; default 8 "
        "with --watch, else $HIL_SOAK_PLAY_S or 0: none)",
    )
    ap.add_argument("--dry-run", action="store_true", help="check whether it would run, then stop")
    ap.add_argument(
        "--ship-only",
        action="store_true",
        help="send unsent results ($HIL_RESULTS_COPY_TO), run nothing",
    )
    a = ap.parse_args(argv)
    if a.watch and not a.soak:
        ap.error("--watch goes with --soak")
    if a.play is None:
        try:
            a.play = float(os.environ.get("HIL_SOAK_PLAY_S", "").strip() or (8 if a.watch else 0))
        except ValueError:
            a.play = math.nan
    if not 0 <= a.play < math.inf:
        ap.error("--play / HIL_SOAK_PLAY_S wants seconds, 0 or more")

    RESULTS.mkdir(parents=True, exist_ok=True)
    lock = open(RESULTS / ".lock", "w")  # noqa: SIM115 -- held for the process's life
    if not hostos.lock(lock):
        log("another run holds the lock: skip")
        return 0
    if a.ship_only:
        if not os.environ.get("HIL_RESULTS_COPY_TO", "").strip():
            log("HIL_RESULTS_COPY_TO is not set: nothing to ship to")
            return 2
        # A run's own shipping stays best effort (one batch); this one sends everything and reports.
        return 0 if ship_and_log(drain=True) else 1
    if not a.dry_run:
        tidy_sessions()
    if a.soak:
        if not a.port:
            log("no port: set HIL_PORT (install-agent.sh --port)")
            return 2
        if a.soak_min <= 0:
            log("--soak-min is 0: soak sessions are off")
            return 2
        if a.dry_run:
            log(f"would soak now on {a.port}")
            return 0
        return soak(a, lock)

    marker = force_marker(a.port)
    if (
        marker.exists() and not a.dry_run
    ):  # taken only with the lock, so a start that skips leaves it for the next
        marker.unlink(missing_ok=True)
        log("forced once (install-agent.sh --kick --now): no idle or cooldown check")
        a.force = True

    def skip(msg):
        log(f"{msg}: skip")
        if not a.dry_run:
            ship_and_log(only_if_pending=True)
        return 0

    soak_now = False
    if not a.force:
        last = last_start(a.port)
        now = datetime.datetime.now(datetime.timezone.utc)
        # No suite run due: a soak session instead, if soak sessions are on and this port has had its gap.
        soak_now = bool(last and now - last < datetime.timedelta(hours=a.cooldown))
        if soak_now:
            why = f"last run started {last:%Y-%m-%d %H:%M}Z, under {a.cooldown:g} h ago"
            if a.soak_min <= 0:
                return skip(why)
            if not soak_due(a.port, a.soak_gap):
                return skip(f"{why}, and this port's last soak ended under {a.soak_gap:g} min ago")
        idle = hostos.idle_seconds()
        if idle is None or idle < a.idle * 60:
            return skip(f"{hostos.MACHINE} in use (idle {idle or 0:.0f} s, need {a.idle:g} min)")
    if not a.port:
        log("no port: set HIL_PORT (install-agent.sh --port)")
        return 2
    if a.dry_run:
        log(f"would {'soak' if soak_now else 'run the suite'} now on {a.port}")
        return 0
    if soak_now:
        return soak(a, lock)

    started = datetime.datetime.now(datetime.timezone.utc)
    out = RESULTS / started.strftime("%Y%m%dT%H%M%SZ")
    out.mkdir(parents=True)
    summary = {
        "started": started.isoformat(),
        "port": a.port,
        "dir": str(out),
        "idle_s": hostos.idle_seconds(),
    }
    awake = hostos.keep_awake()
    rc = 2
    try:
        try:
            d = SerialDev(a.port)
            d.wait_ready()
            name, cfg = d.device_name(), d.config()
            summary.update(board=d.firmware_id(), name=name, profile=cfg.get("profile"))
            log(f"{name} ({cfg.get('profile')}) on {a.port}")
            linked = ensure_link(d, name, summary)
            d.close()  # pytest opens the port itself
        except (SerialError, OSError) as e:
            summary["error"] = f"board: {e}"
            log(summary["error"])
            return 2
        if not linked:  # the link tests would only skip, and a skip-only run would read as a pass
            summary["error"] = (
                f"no BLE link to {name!r} ({summary.get('connect_how') or 'no connect step here'}, then "
                f"{summary.get('pair_assist_how', 'Forget + re-pair next run')})"
            )
            log(summary["error"])
            return 2
        log(f"link: {summary['link']}")

        cmd = [
            sys.executable,
            "-m",
            "pytest",
            "--no-flash",
            f"--port={a.port}",
            f"--profile={summary['profile']}",
            f"--junitxml={out / 'junit.xml'}",
            f"--observations={out / 'observations.json'}",
            "-p",
            "no:cacheprovider",
            "-ra",
        ]
        if a.markers:
            cmd += ["-m", a.markers]
        summary["pytest"] = cmd[1:]
        log("pytest ...")
        with open(out / "pytest.log", "w") as f:
            try:
                rc = subprocess.run(
                    cmd,
                    cwd=HERE,
                    stdout=f,
                    stderr=subprocess.STDOUT,
                    timeout=a.timeout,
                    # The lock goes with pytest: if this process is killed and pytest isn't, the lock stays held
                    # until pytest ends, so no next start takes its results (a soak session) for a killed run's.
                    **hostos.lock_child_kwargs(lock),
                ).returncode
            except subprocess.TimeoutExpired:
                rc, summary["error"] = 2, f"pytest ran past {a.timeout:g} s"
        tail = (out / "pytest.log").read_text().strip().splitlines()[-1:]
        summary["result"] = tail[0] if tail else ""
        summary["pytest_rc"] = rc
        sdl3 = sdl3_opens(out / "observations.json")
        if sdl3:
            summary["sdl3"] = sdl3
        log(f"pytest exit {rc}: {summary['result']}")
        return 0 if rc in (0, 5) else 1  # 5: nothing collected for the markers
    finally:
        awake.stop()
        summary["finished"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        with open(RESULTS / "runs.jsonl", "a") as f:
            f.write(json.dumps(summary) + "\n")
        latest = RESULTS / "latest"
        try:
            if latest.is_symlink() or latest.exists():
                latest.unlink()
            latest.symlink_to(out.name)
        # Windows: a symlink needs Developer Mode or admin rights. The run itself stands.
        except OSError as e:
            log(f"results/unattended/latest not updated: {e}")
        ship_and_log()


if __name__ == "__main__":
    sys.exit(main())
