"""The box keeps what runs inside it away from the host.

These tests start real containers. They are skipped, and say so, if Docker
is not running or the image is not on this machine. Set LISPBOX_IMAGE to
test with another image.
"""
import os
import shutil
import subprocess
import tempfile
import time
import unittest

from lispbox import Sandbox
from lispbox.box import BoxError, DockerBox, prepare_dest, safe_parts

IMAGE = os.environ.get("LISPBOX_IMAGE", "debian:trixie")


def unavailable():
    try:
        if subprocess.run(["docker", "info"], capture_output=True, timeout=30).returncode != 0:
            return "Docker is not running"
        if subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, timeout=30).returncode != 0:
            return "the image %s is not on this machine" % IMAGE
    except (OSError, subprocess.TimeoutExpired):
        return "Docker is not installed"
    return None


def containers():
    done = subprocess.run(["docker", "ps", "-a", "--filter", "name=lispbox-", "--format", "{{.Names}}"],
                          capture_output=True, text=True)
    return set(done.stdout.split())


SKIP = unavailable()


@unittest.skipIf(SKIP, SKIP)
class Box(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.before = containers()
        cls.shared = tempfile.mkdtemp(prefix="lispbox-test-")
        with open(os.path.join(cls.shared, "given.txt"), "w") as handle:
            handle.write("from the host\n")
        cls.box = DockerBox(IMAGE, mounts={cls.shared: "/in"}, timeout=5).start()

    @classmethod
    def tearDownClass(cls):
        cls.box.close()
        os.remove(os.path.join(cls.shared, "given.txt"))
        os.rmdir(cls.shared)
        assert containers() <= cls.before, "a box was left running"

    def sh(self, command, **kw):
        return self.box.run(["sh", "-c", command], **kw)

    # ---- who it is and what it can see --------------------------------

    def test_it_is_not_root_and_cannot_become_root(self):
        self.assertEqual(self.sh("id -u; id -g").out.split(), ["65534", "65534"])
        caps = self.sh("grep -E '^Cap(Prm|Eff|Bnd|Inh|Amb)' /proc/self/status").out
        self.assertEqual(len(caps.splitlines()), 5)
        for line in caps.splitlines():
            self.assertEqual(int(line.split()[1], 16), 0, line)
        self.assertIn("NoNewPrivs:\t1", self.sh("grep NoNewPrivs /proc/self/status").out)
        self.assertNotEqual(self.sh("su -c id 2>&1").exit_code, 0)

    def test_the_host_is_not_visible(self):
        self.assertNotEqual(self.sh("ls /Users /home/* /Volumes /host 2>/dev/null | grep .").exit_code, 0)
        self.assertNotEqual(self.sh("ls /var/run/docker.sock /run/docker.sock").exit_code, 0)
        self.assertEqual(self.sh("hostname").out.strip(), "box")
        marker = "LISPBOX_HOST_SECRET"
        os.environ[marker] = "do-not-leak"
        try:
            with DockerBox(IMAGE) as fresh:
                self.assertNotIn("do-not-leak", fresh.run(["env"]).out)
        finally:
            del os.environ[marker]

    def test_the_root_filesystem_cannot_be_written(self):
        for target in ["/etc/passwd", "/usr/bin/evil", "/evil", "/home/evil", "/var/tmp/evil"]:
            done = self.sh("echo x >> %s" % target)
            self.assertNotEqual(done.exit_code, 0, target)
        self.assertEqual(self.sh("echo ok > /work/a && cat /work/a").out, "ok\n")
        self.assertEqual(self.sh("echo ok > /tmp/a && cat /tmp/a").out, "ok\n")

    def test_tmp_cannot_run_programs(self):
        done = self.sh("cp /bin/true /tmp/t && /tmp/t")
        self.assertNotEqual(done.exit_code, 0)
        self.assertIn("ermission denied", done.err)

    def test_there_is_no_network(self):
        self.assertEqual(self.sh("ls /sys/class/net | grep -c -E '^(eth|en|wl)'").out.strip(), "0")
        done = self.sh("exec 3<>/dev/tcp/1.1.1.1/80", timeout=4) if self.sh("command -v bash").exit_code else \
            self.box.run(["bash", "-c", "exec 3<>/dev/tcp/1.1.1.1/80"], timeout=4)
        self.assertNotEqual(done.exit_code, 0)
        self.assertFalse(done.timed_out, "the connection was attempted instead of refused at once")
        self.assertIn("nreachable", done.err)
        self.assertNotEqual(self.sh("getent hosts example.com").exit_code, 0)

    def test_a_mount_from_the_host_is_read_only(self):
        self.assertEqual(self.sh("cat /in/given.txt").out, "from the host\n")
        self.assertNotEqual(self.sh("echo x >> /in/given.txt").exit_code, 0)
        self.assertNotEqual(self.sh("echo x > /in/new.txt").exit_code, 0)
        self.assertNotEqual(self.sh("rm /in/given.txt").exit_code, 0)
        with open(os.path.join(self.shared, "given.txt")) as handle:
            self.assertEqual(handle.read(), "from the host\n")
        self.assertEqual(os.listdir(self.shared), ["given.txt"])

    def test_mounts_into_work_or_of_files_are_refused(self):
        for mounts in [{self.shared: "/work/in"}, {self.shared: "/work"}, {self.shared: "relative"},
                       {os.path.join(self.shared, "given.txt"): "/in"}, {"/no/such/dir": "/in"}]:
            with self.assertRaises(BoxError):
                DockerBox(IMAGE, mounts=mounts).start()

    # ---- what it can use ----------------------------------------------

    def test_a_command_that_runs_too_long_is_killed(self):
        started = time.monotonic()
        done = self.sh("sleep 60; echo finished", timeout=1)
        self.assertTrue(done.timed_out)
        self.assertNotIn("finished", done.out)
        self.assertLess(time.monotonic() - started, 4)
        self.assertEqual(self.sh("echo still here").out, "still here\n")
        self.assertEqual(self.sh("ls /proc | grep -c -x -E '[0-9]+' ").exit_code, 0)
        self.assertNotIn("sleep", self.sh("cat /proc/[0-9]*/comm").out)

    def test_a_longer_timeout_than_the_box_allows_is_not_honoured(self):
        started = time.monotonic()
        self.assertTrue(self.sh("sleep 60", timeout=3600).timed_out)
        self.assertLess(time.monotonic() - started, 9)

    def test_output_is_cut(self):
        done = self.sh("yes 0123456789 | head -c 5000000", max_output=1000)
        self.assertEqual(len(done.out), 1000)
        self.assertTrue(done.truncated)
        done = self.sh("yes | head -c 5000000 >&2", max_output=1000)
        self.assertEqual(len(done.err), 1000)
        self.assertTrue(done.truncated)

    def test_processes_are_limited(self):
        with DockerBox(IMAGE, pids=32, timeout=8) as box:
            self.assertEqual(box.run(["cat", "/sys/fs/cgroup/pids.max"]).out.strip(), "32")
            done = box.run(["sh", "-c", "for i in $(seq 200); do sleep 2 & done; echo all 200 started"])
            self.assertNotIn("all 200 started", done.out)
            self.assertIn("fork", done.err)
            time.sleep(3)  # until then the box is full, and that is the program's own loss
            done = box.run(["sh", "-c", "echo alive; cat /sys/fs/cgroup/pids.current"])
            self.assertEqual(done.out.split()[0], "alive")
            self.assertLess(int(done.out.split()[1]), 32)

    def test_memory_is_limited(self):
        with DockerBox(IMAGE, memory_mb=64, timeout=8) as box:
            limits = box.run(["cat", "/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory.swap.max"]).out.split()
            self.assertEqual(limits, [str(64 * 1024 * 1024), "0"])
            # tail has to hold a 400 MB line with no end in memory to print it
            done = box.run(["sh", "-c", "head -c 400000000 /dev/zero | tail -n 1 | wc -c"])
            self.assertEqual(done.out.strip(), "0", "400 MB was held in a 64 MB box")
            events = dict(line.split() for line in box.run(["cat", "/sys/fs/cgroup/memory.events"]).out.splitlines())
            self.assertGreaterEqual(int(events["oom_kill"]), 1, "nothing was killed for using too much memory")
            self.assertEqual(box.run(["echo", "alive"]).out, "alive\n")

    def test_the_work_folder_is_limited(self):
        with DockerBox(IMAGE, work_mb=8, timeout=8) as box:
            done = box.run(["sh", "-c", "head -c 50000000 /dev/zero > big; wc -c < big"])
            self.assertIn("No space left", done.err)
            self.assertLess(int(done.out.strip()), 9000000)

    # ---- its life -----------------------------------------------------

    def test_closing_removes_it_and_its_files(self):
        box = DockerBox(IMAGE).start()
        name = box.name
        box.write_file("kept.txt", "x")
        self.assertIn(name, containers())
        box.close()
        self.assertNotIn(name, containers())
        with self.assertRaises(BoxError):
            box.run(["true"])
        with DockerBox(IMAGE) as again:
            self.assertEqual(again.list_dir(), [])

    def test_boxes_do_not_share_files(self):
        with DockerBox(IMAGE) as other:
            self.box.write_file("mine.txt", "x")
            self.assertNotIn("mine.txt", other.list_dir())

    def test_an_image_is_never_downloaded(self):
        with self.assertRaises(BoxError) as caught:
            DockerBox("lispbox-test/no-such-image:0").start()
        self.assertIn("does not download", str(caught.exception))

    # ---- getting files out --------------------------------------------

    def exported(self, box, **kw):
        dest = os.path.join(tempfile.mkdtemp(prefix="lispbox-out-"), "out")
        self.addCleanup(shutil.rmtree, os.path.dirname(dest), True)
        copied, skipped = box.export(dest, **kw)
        on_disk = {}
        for folder, _, files in os.walk(dest):
            for name in files:
                full = os.path.join(folder, name)
                with open(full, "rb") as handle:
                    on_disk[os.path.relpath(full, dest)] = handle.read()
        return dest, dict(copied), dict(skipped), on_disk

    def test_files_come_out_exactly(self):
        with DockerBox(IMAGE) as box:
            box.write_file("report.txt", "totals\n")
            box.write_file("deep/er/notes.md", "héllo wörld\n")
            box.run(["sh", "-c", "printf '\\000\\377\\001binary\\n' > raw.bin; : > empty; "
                                 "printf x > 'name with spaces.txt'; printf y > ./-rf"])
            dest, copied, skipped, on_disk = self.exported(box)
        self.assertEqual(on_disk, {"report.txt": b"totals\n", "deep/er/notes.md": "héllo wörld\n".encode(),
                                   "raw.bin": b"\x00\xff\x01binary\n", "empty": b"",
                                   "name with spaces.txt": b"x", "-rf": b"y"})
        self.assertEqual(copied["raw.bin"], 10)
        self.assertEqual(skipped, {})

    def test_links_and_other_things_are_not_copied(self):
        with DockerBox(IMAGE, mounts={self.shared: "/in"}) as box:
            box.write_file("real.txt", "ok")
            done = box.run(["sh", "-c", "ln -s /etc/passwd passwd; ln -s /in/given.txt given; ln -s /etc etcdir; "
                                        "ln -s /Users/someone/.ssh/id_rsa key; ln -s real.txt alias; "
                                        "mkfifo pipe; mkdir d && ln -s /etc/hostname d/h"])
            self.assertEqual(done.exit_code, 0, done.err)
            dest, copied, skipped, on_disk = self.exported(box)
        self.assertEqual(on_disk, {"real.txt": b"ok"})
        self.assertEqual(sorted(skipped), ["alias", "d/h", "etcdir", "given", "key", "passwd", "pipe"])
        # turned away when the files are listed, before anything tries to read them
        self.assertEqual(set(skipped.values()), {"not an ordinary file"})
        for folder, dirs, files in os.walk(dest):
            for name in dirs + files:
                self.assertFalse(os.path.islink(os.path.join(folder, name)), name)

    def test_a_file_swapped_for_a_link_after_it_was_listed_is_not_followed(self):
        with DockerBox(IMAGE) as box:
            box.write_file("report.txt", "honest")
            box.write_file("other.txt", "untouched")
            plain_run = box.run

            def run(argv, **kw):
                done = plain_run(argv, **kw)
                if list(argv[:1]) == ["find"] and "!" not in argv:  # the list of ordinary files was just taken
                    plain_run(["sh", "-c", "rm report.txt && ln -s /etc/passwd report.txt"])
                return done

            box.run = run
            dest, copied, skipped, on_disk = self.exported(box)
        self.assertEqual(on_disk, {"other.txt": b"untouched"})
        self.assertEqual(skipped, {"report.txt": "could not be read"})

    def test_names_that_are_not_safe_to_write_are_skipped(self):
        with DockerBox(IMAGE) as box:
            done = box.run(["sh", "-c", "printf a > \"$(printf 'new\\nline')\"; printf b > \"$(printf 'bell\\007')\"; "
                                        "printf c > 'back\\slash'; printf d > \"$(printf '\\377bytes')\"; "
                                        "printf e > '$(touch pwned)'; printf f > '`touch pwned2`;x'; printf g > fine"])
            self.assertEqual(done.exit_code, 0, done.err)
            dest, copied, skipped, on_disk = self.exported(box)
            self.assertEqual(box.list_dir().count("pwned"), 0)
        self.assertEqual(on_disk, {"fine": b"g", "$(touch pwned)": b"e", "`touch pwned2`;x": b"f"})
        self.assertEqual(len(skipped), 4)
        for name in skipped:
            self.assertFalse(any(ord(ch) < 32 for ch in name), repr(name))  # safe to print
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(dest), "pwned")))
        self.assertFalse(os.path.exists("pwned"))

    def test_the_size_and_the_number_of_files_are_capped(self):
        with DockerBox(IMAGE) as box:
            box.run(["sh", "-c", "head -c 3000 /dev/zero > a; head -c 3000 /dev/zero > b; head -c 3000 /dev/zero > c"])
            dest, copied, skipped, on_disk = self.exported(box, max_bytes=7000)
            self.assertEqual(sorted(on_disk), ["a", "b"])
            self.assertEqual(skipped, {"c": "over the size limit"})
            self.assertLessEqual(sum(len(v) for v in on_disk.values()), 7000)
            dest, copied, skipped, on_disk = self.exported(box, max_files=1)
            self.assertEqual(sorted(on_disk), ["a"])
            self.assertEqual(sorted(skipped), ["b", "c"])

    def test_copied_files_cannot_be_run_and_nothing_else_comes_along(self):
        with DockerBox(IMAGE, mounts={self.shared: "/in"}) as box:
            box.run(["sh", "-c", "printf '#!/bin/sh\\necho hi\\n' > tool.sh; chmod 4777 tool.sh; echo t > /tmp/elsewhere"])
            dest, copied, skipped, on_disk = self.exported(box)
        self.assertEqual(sorted(on_disk), ["tool.sh"])  # not /in, not /tmp
        mode = os.stat(os.path.join(dest, "tool.sh")).st_mode
        self.assertEqual(mode & 0o7111, 0, oct(mode))

    def test_the_folder_must_be_new_or_empty(self):
        holder = tempfile.mkdtemp(prefix="lispbox-out-")
        self.addCleanup(shutil.rmtree, holder, True)
        with open(os.path.join(holder, "mine.txt"), "w") as handle:
            handle.write("keep me")
        with DockerBox(IMAGE) as box:
            box.write_file("mine.txt", "replaced")
            with self.assertRaises(BoxError):
                box.export(holder)
            with self.assertRaises(BoxError):
                box.export(os.path.join(holder, "mine.txt"))
            with self.assertRaises(BoxError):
                box.export("")
        with open(os.path.join(holder, "mine.txt")) as handle:
            self.assertEqual(handle.read(), "keep me")
        self.assertEqual(os.listdir(holder), ["mine.txt"])

    def test_two_names_that_are_one_name_on_this_disk_do_not_overwrite(self):
        with DockerBox(IMAGE) as box:
            box.run(["sh", "-c", "printf first > Report.txt; printf second > report.txt"])
            dest, copied, skipped, on_disk = self.exported(box)
        self.assertEqual(len(copied) + len(skipped), 2)
        for name, data in on_disk.items():
            self.assertEqual(data, {"Report.txt": b"first", "report.txt": b"second"}[name])
        if len(on_disk) == 1:  # a disk that ignores case: the second is refused, not written over the first
            self.assertIn("could not be written", list(skipped.values())[0])

    def test_copying_from_a_box_that_is_gone_fails_cleanly(self):
        box = DockerBox(IMAGE).start()
        box.close()
        holder = tempfile.mkdtemp(prefix="lispbox-out-")
        self.addCleanup(shutil.rmtree, holder, True)
        with self.assertRaises(BoxError):
            box.export(os.path.join(holder, "out"))

    # ---- through the language -----------------------------------------

    def test_files_through_the_language(self):
        box = Sandbox(self.box.tools())
        result = box.run('(write-file "d/n.txt" "héllo\\nwörld\\n") '
                         '[(read-file "d/n.txt") (ls "d") (contains? (ls) "d/") (get (sh "wc -l < d/n.txt") :out)]')
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.value, ["héllo\nwörld\n", ["n.txt"], True, "2\n"])
        self.assertEqual([c["tool"] for c in result.calls], ["write-file", "read-file", "ls", "ls", "sh"])

    def test_paths_outside_work_are_refused_by_the_file_tools(self):
        box = Sandbox(self.box.tools())
        for path in ["/etc/passwd", "../etc/passwd", "a/../../etc/passwd", "/work/../etc/passwd", "", "a\\0b"]:
            for call in ['(read-file "%s")', '(write-file "%s" "x")', '(ls "%s")']:
                if path == "" and call.startswith("(ls"):
                    continue
                result = box.run(call % path)
                self.assertFalse(result.ok, call % path)
                self.assertEqual(result.error["kind"], "tool")

    def test_failures_come_back_as_errors_the_program_can_catch(self):
        box = Sandbox(self.box.tools())
        self.assertIn("No such file", box.run('(try (read-file "nope") (catch e (get e :message)))').value)
        self.assertEqual(box.run('(get (sh "exit 7") :exit)').value, 7)
        self.assertEqual(box.run('(get (sh "sleep 30" 1) :timed-out)').value, True)
        self.box.write_file("large.bin", "x" * 200000)
        self.assertIn("larger than", box.run('(try (read-file "large.bin") (catch e (get e :message)))').value)

    def test_without_the_shell_tool_there_is_no_shell(self):
        box = Sandbox(self.box.tools(shell=False))
        self.assertEqual(box.run('(sh "id")').error["kind"], "unbound")
        self.assertTrue(box.run('(write-file "a.txt" "$(id) `id` ; id") (read-file "a.txt")').value.startswith("$(id)"))

    def test_shell_words_in_a_path_are_not_run(self):
        box = Sandbox(self.box.tools(shell=False))
        result = box.run('(write-file "$(touch pwned) ;touch pwned2; `touch pwned3`.txt" "x") (ls)')
        self.assertTrue(result.ok, result.error)
        self.assertEqual([n for n in result.value if n.startswith("pwned")], [])

    def test_when_the_box_dies_the_program_gets_an_error_not_a_crash(self):
        box = DockerBox(IMAGE).start()
        sandbox = Sandbox(box.tools())
        subprocess.run(["docker", "rm", "--force", box.name], capture_output=True)
        result = sandbox.run('(try (sh "echo hi") (catch e (get e :kind)))')
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.value, "tool")
        box.close()


class Names(unittest.TestCase):
    """The check on names from the box. Needs no container."""

    def test_what_is_accepted(self):
        self.assertEqual(safe_parts(b"/work/a.txt"), ["a.txt"])
        self.assertEqual(safe_parts(b"/work/d/e/f.txt"), ["d", "e", "f.txt"])
        self.assertEqual(safe_parts("/work/h\u00e9 x.txt".encode()), ["h\u00e9 x.txt"])
        self.assertEqual(safe_parts(b"/work/-rf"), ["-rf"])
        self.assertEqual(safe_parts(b"/work/..."), ["..."])

    def test_what_is_refused(self):
        for name in [b"/work", b"/work/", b"/etc/passwd", b"work/a", b"/work/../etc/passwd", b"/work/a/../b",
                     b"/work/./a", b"/work//a", b"/work/a/", b"/work/a\nb", b"/work/a\rb", b"/work/a\x1b[2Jb",
                     b"/work/a\x7fb", b"/work/a\\b", b"/work/\xff", b"/workshop/a", b"/work/" + b"a" * 201,
                     b"/work/" + b"d/" * 16 + b"f", b"/work/" + b"abcdefgh/" * 120 + b"f", b""]:
            self.assertIsNone(safe_parts(name), name)

    def test_the_folder_check(self):
        holder = tempfile.mkdtemp(prefix="lispbox-out-")
        self.addCleanup(shutil.rmtree, holder, True)
        fresh = os.path.join(holder, "a", "b")
        self.assertEqual(prepare_dest(fresh), os.path.realpath(fresh))
        self.assertEqual(prepare_dest(fresh), os.path.realpath(fresh))  # empty is fine
        with open(os.path.join(fresh, "x"), "w"):
            pass
        with self.assertRaises(BoxError):
            prepare_dest(fresh)
        with self.assertRaises(BoxError):
            prepare_dest(os.path.join(fresh, "x"))


if __name__ == "__main__":
    unittest.main()
