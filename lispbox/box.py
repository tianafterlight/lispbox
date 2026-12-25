"""The box: where anything that touches files, the network or processes runs.

A box is one container, started with everything turned off that can be:

    no network                     --network none
    root filesystem read-only      --read-only
    no Linux capabilities          --cap-drop ALL
    no gaining privileges          --security-opt no-new-privileges
    not root                       --user 65534:65534
    bounded processes, memory, CPU --pids-limit, --memory, --cpus
    its only writable places are /work and /tmp, both in memory and bounded

Nothing from the host is visible inside unless the host mounts it, and
mounts are read-only. The box is thrown away when it is closed.

The box is the boundary. Commands inside it run as ordinary programs and
may do anything the container allows, so nothing here tries to filter
what a command says.

Docker is driven through its command line; this module needs no packages.
An image is never downloaded: if it is not already on the machine,
starting the box fails and says so.
"""
from __future__ import annotations

import atexit
import os
import posixpath
import subprocess
import threading
import time
import uuid

from .errors import ToolError
from .sandbox import Param, Tool

WORK = "/work"
NOBODY = "65534:65534"


class BoxError(Exception):
    """The box itself could not be started or has stopped working."""


class Completed(object):
    def __init__(self, exit_code, out, err, truncated, timed_out, seconds):
        self.exit_code = exit_code
        self.out = out
        self.err = err
        self.truncated = truncated
        self.timed_out = timed_out
        self.seconds = seconds


class _Capped(threading.Thread):
    """Reads a pipe to its end, keeps the first `limit` bytes, drops the rest."""

    def __init__(self, pipe, limit):
        threading.Thread.__init__(self)
        self.daemon = True
        self.pipe = pipe
        self.limit = limit
        self.kept = []
        self.size = 0
        self.truncated = False
        self.start()

    def run(self):
        try:
            while True:
                chunk = self.pipe.read(65536)
                if not chunk:
                    break
                room = self.limit - self.size
                if room > 0:
                    self.kept.append(chunk[:room])
                    self.size += min(len(chunk), room)
                if len(chunk) > room:
                    self.truncated = True
        except (OSError, ValueError):
            pass

    def text(self):
        return b"".join(self.kept).decode("utf-8", "replace")


class DockerBox(object):
    def __init__(self, image="debian:trixie", network=False, memory_mb=256, cpus=1.0,
                 pids=64, work_mb=64, timeout=10.0, max_output=64000,
                 mounts=None, runtime=None, docker="docker"):
        self.image = image
        self.network = network        # False: no network at all. True: Docker's default network, unfiltered.
        self.memory_mb = memory_mb
        self.cpus = cpus
        self.pids = pids
        self.work_mb = work_mb        # size of /work, which lives in memory
        self.timeout = timeout        # default and maximum seconds for one command
        self.max_output = max_output  # bytes kept from each of stdout and stderr
        self.mounts = dict(mounts or {})  # host directory -> path inside, always read-only
        self.runtime = runtime        # e.g. "runsc" or "kata" on a Linux host that has one installed
        self.docker = docker
        self.name = None

    # ---- life cycle ----------------------------------------------------

    def start(self):
        if self.name is not None:
            return self
        if self._docker(["image", "inspect", self.image], check=False).returncode != 0:
            raise BoxError(
                "the image %s is not on this machine, and lispbox does not download images. "
                "If you want it, run: docker pull %s" % (self.image, self.image))
        name = "lispbox-" + uuid.uuid4().hex[:12]
        command = [
            "run", "--detach", "--rm", "--pull", "never", "--init",
            "--name", name, "--hostname", "box",
            "--network", "bridge" if self.network else "none",
            "--read-only",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--user", NOBODY,
            "--pids-limit", str(int(self.pids)),
            "--memory", "%dm" % self.memory_mb,
            "--memory-swap", "%dm" % self.memory_mb,
            "--cpus", str(self.cpus),
            "--ulimit", "nofile=256:256",
            "--tmpfs", "%s:rw,nosuid,nodev,size=%dm,uid=65534,gid=65534,mode=0700" % (WORK, self.work_mb),
            "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=16m,mode=1777",
            "--workdir", WORK,
            "--env", "HOME=" + WORK,
        ]
        if self.runtime:
            command += ["--runtime", self.runtime]
        for host_dir, inside in self.mounts.items():
            host_dir = os.path.abspath(host_dir)
            if not os.path.isdir(host_dir) or "," in host_dir or "," in inside:
                raise BoxError("cannot mount %s: it must be a directory, with no comma in either path" % host_dir)
            if not inside.startswith("/") or inside == WORK or inside.startswith(WORK + "/"):
                raise BoxError("a mount must go to an absolute path outside %s" % WORK)
            command += ["--mount", "type=bind,source=%s,target=%s,readonly" % (host_dir, inside)]
        command += [self.image, "tail", "-f", "/dev/null"]
        done = self._docker(command, check=False)
        if done.returncode != 0:
            raise BoxError("the box did not start: " + done.stderr.decode("utf-8", "replace").strip()[:500])
        self.name = name
        atexit.register(self.close)
        return self

    def close(self):
        name, self.name = self.name, None
        if name is not None:
            self._docker(["rm", "--force", name], check=False)

    def alive(self):
        """Whether the container still exists and is running."""
        if self.name is None:
            return False
        done = self._docker(["container", "inspect", "--format", "{{.State.Running}}", self.name], check=False)
        return done.returncode == 0 and done.stdout.strip() == b"true"

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.close()

    def _docker(self, args, check=True):
        try:
            done = subprocess.run([self.docker] + args, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as err:
            raise BoxError("docker could not be run: %s" % err)
        if check and done.returncode != 0:
            raise BoxError(done.stderr.decode("utf-8", "replace").strip()[:500])
        return done

    # ---- running things inside ----------------------------------------

    def run(self, argv, stdin=None, timeout=None, max_output=None, raw=False):
        """Run a program inside the box. argv is a list; no shell is involved
        unless argv names one. With raw, out and err are bytes, not text."""
        if self.name is None:
            raise BoxError("the box is not started")
        seconds = self.timeout if timeout is None else max(0.1, min(float(timeout), self.timeout))
        limit = self.max_output if max_output is None else max_output
        # `timeout` inside the box kills the command there. The wait below is
        # the fallback, and what it does is throw the whole box away.
        command = [self.docker, "exec", "--interactive", self.name,
                   "timeout", "-s", "KILL", "%g" % seconds] + list(argv)
        started = time.monotonic()
        try:
            proc = subprocess.Popen(command, stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except OSError as err:
            raise BoxError("docker could not be run: %s" % err)
        out, err = _Capped(proc.stdout, limit), _Capped(proc.stderr, limit)
        data = stdin.encode("utf-8") if isinstance(stdin, str) else (stdin or b"")

        def feed():
            try:
                if data:
                    proc.stdin.write(data)
                proc.stdin.close()
            except (OSError, ValueError):
                pass

        feeder = threading.Thread(target=feed)
        feeder.daemon = True
        feeder.start()

        timed_out = False
        try:
            proc.wait(timeout=seconds + 5)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            proc.wait()
            self.close()  # the command may still be running in there
        out.join(5)
        err.join(5)
        feeder.join(5)
        for pipe in (proc.stdout, proc.stderr, proc.stdin):
            try:
                pipe.close()
            except (OSError, ValueError):
                pass
        elapsed = time.monotonic() - started
        code = proc.returncode
        if code == 137 and elapsed >= seconds - 0.05:
            timed_out = True
        if code != 0 and not timed_out and self.name is not None and not self.alive():
            self.name = None
            raise BoxError("the box is gone")
        if raw:
            return Completed(code, b"".join(out.kept), b"".join(err.kept),
                             out.truncated or err.truncated, timed_out, elapsed)
        return Completed(code, out.text(), err.text(), out.truncated or err.truncated, timed_out, elapsed)

    @staticmethod
    def resolve(path):
        """A path inside /work. This keeps paths tidy; it is the container,
        not this check, that keeps a program away from the host."""
        if type(path) is not str or not path or "\0" in path:
            raise ToolError("not a usable path")
        full = posixpath.normpath(posixpath.join(WORK, path))
        if full != WORK and not full.startswith(WORK + "/"):
            raise ToolError("the path is outside %s" % WORK)
        return full

    def write_file(self, path, text):
        full = self.resolve(path)
        done = self.run(["sh", "-c", 'mkdir -p -- "$(dirname -- "$1")" && cat > "$1"', "sh", full], stdin=text)
        if done.exit_code != 0:
            raise ToolError(_first_line(done.err) or "could not write the file")
        return len(text.encode("utf-8"))

    def read_file(self, path, max_bytes=None):
        full = self.resolve(path)
        limit = self.max_output if max_bytes is None else max_bytes
        done = self.run(["head", "-c", str(limit + 1), "--", full], max_output=limit + 1)
        if done.exit_code != 0:
            raise ToolError(_first_line(done.err) or "could not read the file")
        if len(done.out.encode("utf-8")) > limit:
            raise ToolError("the file is larger than %d bytes" % limit)
        return done.out

    def list_dir(self, path="."):
        full = self.resolve(path)
        done = self.run(["ls", "-1Ap", "--", full])
        if done.exit_code != 0:
            raise ToolError(_first_line(done.err) or "could not list the directory")
        return [line for line in done.out.splitlines() if line]

    # ---- getting files out --------------------------------------------

    def export(self, dest, max_files=200, max_bytes=None):
        """Copy the files under /work to the folder `dest` on the host.

        Returns (copied, skipped): copied is a list of (path under dest,
        size in bytes), skipped is a list of (name, reason).

        What is in /work was put there by the program in the box, so none
        of it is trusted. Only ordinary files are copied: links, pipes and
        devices are skipped, so nothing copied can point somewhere else on
        the host. Names are checked before they are used. Files are created
        new, never over something that exists, and never as programs that
        can be run. Nothing in the box is asked to pack the files, so there
        is no archive to unpack. The number of files and the total size are
        capped. The contents are still whatever the program wrote: treat
        them as you would a download.
        """
        root = prepare_dest(dest)
        budget = self.work_mb * 1024 * 1024 if max_bytes is None else int(max_bytes)
        copied, skipped = [], []

        listed = self.run(["find", WORK, "-xdev", "-mindepth", "1", "!", "-type", "d", "!", "-type", "f", "-print0"],
                          raw=True, max_output=200000)
        for name in listed.out.split(b"\0")[:50]:
            if name:
                skipped.append((_show(name), "not an ordinary file"))

        listed = self.run(["find", WORK, "-xdev", "-type", "f", "-print0"], raw=True, max_output=1000000)
        if listed.exit_code != 0 and not listed.out:
            raise BoxError("could not list the files in the box: %s" % _first_line(listed.err.decode("utf-8", "replace")))
        names = sorted(name for name in listed.out.split(b"\0") if name)
        if listed.truncated:
            names = names[:-1]  # the last one may be cut short
            skipped.append(("...", "there were more files than could be listed"))

        for raw_name in names:
            parts = safe_parts(raw_name)
            if parts is None:
                skipped.append((_show(raw_name), "the name is not one this will write"))
                continue
            shown = "/".join(parts)
            if len(copied) >= max_files:
                skipped.append((shown, "more than %d files" % max_files))
                continue
            inside = WORK + "/" + shown
            # Not a link at the moment it is read, as well as when it was listed.
            got = self.run(["sh", "-c", '[ -f "$1" ] && [ ! -L "$1" ] && exec head -c "$2" -- "$1"',
                            "sh", inside, str(budget + 1)], raw=True, max_output=budget + 1)
            if got.exit_code != 0:
                skipped.append((shown, "could not be read"))
                continue
            if len(got.out) > budget:
                skipped.append((shown, "over the size limit"))
                continue
            try:
                _write_new(root, parts, got.out)
            except OSError as err:
                skipped.append((shown, "could not be written: %s" % (err.strerror or err)))
                continue
            budget -= len(got.out)
            copied.append((shown, len(got.out)))
        return copied, skipped

    # ---- as tools for the language ------------------------------------

    def tools(self, shell=True, max_shell_calls=20):
        """The box as tools to hand to a Sandbox."""

        def sh(command, seconds=None):
            done = self.run(["sh", "-c", command], timeout=seconds)
            return {"exit": done.exit_code, "out": done.out, "err": done.err,
                    "truncated": done.truncated, "timed-out": done.timed_out}

        def guarded(fn):
            def call(*args):
                try:
                    return fn(*args)
                except BoxError as err:
                    raise ToolError(str(err))
            return call

        tools = [
            Tool("read-file", guarded(self.read_file), "The text of a file under /work.",
                 [Param("path", "str")]),
            Tool("write-file", guarded(self.write_file),
                 "Write text to a file under /work, replacing it. Returns the number of bytes.",
                 [Param("path", "str"), Param("text", "str")]),
            Tool("ls", guarded(self.list_dir), "Names in a directory under /work; directories end in /.",
                 [Param("path", "str", optional=True)]),
        ]
        if shell:
            tools.append(Tool(
                "sh", guarded(sh),
                "Run a shell command inside the box, in /work. Returns "
                "{:exit n :out \"...\" :err \"...\" :truncated bool :timed-out bool}. "
                + ("The network is reachable." if self.network else "There is no network."),
                [Param("command", "str"), Param("seconds", "num", optional=True)],
                max_calls=max_shell_calls, fuel=500))
        return tools


def prepare_dest(dest):
    """Make the folder files will be copied into, and return its real
    path. It must be new or empty, so nothing of the host's is ever
    replaced or mixed in with what came out of a box."""
    if not isinstance(dest, str) or not dest:
        raise BoxError("the folder to copy files into needs a name")
    if os.path.lexists(dest):
        if not os.path.isdir(dest):
            raise BoxError("%s exists and is not a folder" % dest)
        if os.listdir(dest):
            raise BoxError("%s is not empty; choose a new or empty folder" % dest)
    else:
        try:
            os.makedirs(dest)
        except OSError as err:
            raise BoxError("could not make %s: %s" % (dest, err.strerror or err))
    return os.path.realpath(dest)


def safe_parts(raw_name):
    """The parts of a path under /work, or None if this will not write it.
    raw_name is bytes as the box reported them."""
    try:
        name = raw_name.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if not name.startswith(WORK + "/") or len(name) > 1024:
        return None
    parts = name[len(WORK) + 1:].split("/")
    if len(parts) > 16:
        return None
    for part in parts:
        if part in ("", ".", "..") or len(part.encode("utf-8")) > 200:
            return None
        if any(ord(ch) < 32 or ord(ch) == 127 or ch == "\\" for ch in part):
            return None  # nothing that could be mistaken for a separator or change a terminal
    return parts


def _write_new(root, parts, data):
    """Create root/parts... holding data. Refuses to go through a link or
    to replace anything."""
    folder = root
    for part in parts[:-1]:
        folder = os.path.join(folder, part)
        if os.path.islink(folder):
            raise OSError(0, "a link is in the way")
        if not os.path.isdir(folder):
            os.mkdir(folder, 0o755)
    if os.path.realpath(folder) != folder:
        raise OSError(0, "a link is in the way")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    handle = os.open(os.path.join(folder, parts[-1]), flags, 0o644)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(handle, view):]
    finally:
        os.close(handle)


def _show(raw_name):
    """A name from the box, made safe to print."""
    text = raw_name.decode("utf-8", "replace")
    text = "".join(ch if 32 <= ord(ch) != 127 else "?" for ch in text)
    return text[len(WORK) + 1:] if text.startswith(WORK + "/") else text


def _first_line(text):
    for line in text.splitlines():
        line = line.strip()
        if line:
            return line[:300]
    return ""
