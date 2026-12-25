"""Break the sandbox in one place at a time and check that a test notices.

    python3 tests/mutants.py            every one
    python3 tests/mutants.py --no-box   only those that need no containers

Each change is made in a temporary copy; this folder is not touched. A
change that no test notices is a hole in the tests, and the run fails.
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# what breaks, file, the text to find, what replaces it, the tests that should notice
MUTANTS = [
    ("fuel is never checked", "interp.py", "                    if self.fuel_used > fuel_limit:", "                    if False:", "tests.test_limits.Limited.test_fuel_is_what_was_asked_for"),
    ("depth is never checked", "interp.py", "                        if len(stack) > max_depth:", "                        if len(stack) > 10 ** 9:", "tests.test_limits.Limited.test_a_limit_cannot_be_caught"),
    ("memory is never checked", "interp.py", "        if self.alloc_used > self.limits.alloc:", "        if False:", "tests.test_limits.Limited.test_long_programs_are_refused_before_reading tests.test_limits.Limited.test_a_limit_cannot_be_caught"),
    ("a limit can be caught", "interp.py", "            except LispError as err:\n                # Hand", "            except (LispError, BudgetError) as err:\n                err.as_value = lambda: {}\n                # Hand", "tests.test_limits.Limited.test_a_limit_cannot_be_caught"),
    ("any object may come back from a tool", "builtins.py", '    raise LispError("type", "a value of an unsupported kind came from outside")', "    return obj", "tests.test_tools"),
    ("functions may be passed to tools", "builtins.py", '    raise LispError("type", "a function cannot be passed out of the program")', "    return value", "tests.test_tools"),
    ("confirmation is skipped", "sandbox.py", "                if not allowed:", "                if False:", "tests.test_tools"),
    ("per-tool call limit is skipped", "sandbox.py", "            if tool.max_calls is not None and used >= tool.max_calls:", "            if False:", "tests.test_tools"),
    ("total call limit is skipped", "sandbox.py", "            if len(calls) >= box.limits.tool_calls:", "            if False:", "tests.test_tools"),
    ("argument types are not checked", "sandbox.py", "                if kinds is not None and (type(a) not in kinds):", "                if False:", "tests.test_tools"),
    ("crash details reach the program", "sandbox.py", '"%s failed (%s)" % (tool.name, type(err).__name__)', '"%s failed (%s)" % (tool.name, err)', "tests.test_tools"),
    ("integers are unbounded", "builtins.py", "    if type(r) is int and not INT_MIN <= r <= INT_MAX:", "    if False:", "tests.test_language.Language.test_integers_are_64_bit"),
    ("a refused or cut-off reply's program is run", "claude.py", '        if response.stop_reason != "tool_use":', "        if False:", "tests.test_claude"),
    ("the model's earlier replies are edited", "claude.py", '        messages.append({"role": "assistant", "content": response.content})', '        messages.append({"role": "assistant", "content": [b for b in response.content if b.type != "thinking"]})', "tests.test_claude"),
    ("a call that is not a program is run anyway", "claude.py", '            if block.name != RUN_PROGRAM["name"] or not isinstance(source, str):', "            if not isinstance(source, str):", "tests.test_claude"),
    ('links are copied out as files', 'box.py', '        listed = self.run(["find", WORK, "-xdev", "-type", "f", "-print0"], raw=True, max_output=1000000)', '        listed = self.run(["find", WORK, "-xdev", "!", "-type", "d", "-print0"], raw=True, max_output=1000000)', 'tests.test_box.Box.test_links_and_other_things_are_not_copied tests.test_box.Box.test_a_file_swapped_for_a_link_after_it_was_listed_is_not_followed tests.test_box.Box.test_names_that_are_not_safe_to_write_are_skipped tests.test_box.Box.test_the_size_and_the_number_of_files_are_capped tests.test_box.Box.test_copied_files_cannot_be_run_and_nothing_else_comes_along tests.test_box.Box.test_the_folder_must_be_new_or_empty tests.test_box.Names'),
    ('a link swapped in after listing is followed', 'box.py', '[ -f "$1" ] && [ ! -L "$1" ] && exec head', 'exec head', 'tests.test_box.Box.test_links_and_other_things_are_not_copied tests.test_box.Box.test_a_file_swapped_for_a_link_after_it_was_listed_is_not_followed tests.test_box.Box.test_names_that_are_not_safe_to_write_are_skipped tests.test_box.Box.test_the_size_and_the_number_of_files_are_capped tests.test_box.Box.test_copied_files_cannot_be_run_and_nothing_else_comes_along tests.test_box.Box.test_the_folder_must_be_new_or_empty tests.test_box.Names'),
    ('names from the box are not checked', 'box.py', '        if any(ord(ch) < 32 or ord(ch) == 127 or ch == "\\\\" for ch in part):', '        if False:', 'tests.test_box.Box.test_links_and_other_things_are_not_copied tests.test_box.Box.test_a_file_swapped_for_a_link_after_it_was_listed_is_not_followed tests.test_box.Box.test_names_that_are_not_safe_to_write_are_skipped tests.test_box.Box.test_the_size_and_the_number_of_files_are_capped tests.test_box.Box.test_copied_files_cannot_be_run_and_nothing_else_comes_along tests.test_box.Box.test_the_folder_must_be_new_or_empty tests.test_box.Names'),
    ('the size limit on copying out is ignored', 'box.py', '            if len(got.out) > budget:', '            if False:', 'tests.test_box.Box.test_links_and_other_things_are_not_copied tests.test_box.Box.test_a_file_swapped_for_a_link_after_it_was_listed_is_not_followed tests.test_box.Box.test_names_that_are_not_safe_to_write_are_skipped tests.test_box.Box.test_the_size_and_the_number_of_files_are_capped tests.test_box.Box.test_copied_files_cannot_be_run_and_nothing_else_comes_along tests.test_box.Box.test_the_folder_must_be_new_or_empty tests.test_box.Names'),
    ('copied files can be run', 'box.py', '    handle = os.open(os.path.join(folder, parts[-1]), flags, 0o644)', '    handle = os.open(os.path.join(folder, parts[-1]), flags, 0o755)', 'tests.test_box.Box.test_links_and_other_things_are_not_copied tests.test_box.Box.test_a_file_swapped_for_a_link_after_it_was_listed_is_not_followed tests.test_box.Box.test_names_that_are_not_safe_to_write_are_skipped tests.test_box.Box.test_the_size_and_the_number_of_files_are_capped tests.test_box.Box.test_copied_files_cannot_be_run_and_nothing_else_comes_along tests.test_box.Box.test_the_folder_must_be_new_or_empty tests.test_box.Names'),
    ("copying out may replace the host's files", 'box.py', '        if os.listdir(dest):\n            raise BoxError("%s is not empty; choose a new or empty folder" % dest)', '        if False:\n            pass', 'tests.test_box.Box.test_links_and_other_things_are_not_copied tests.test_box.Box.test_a_file_swapped_for_a_link_after_it_was_listed_is_not_followed tests.test_box.Box.test_names_that_are_not_safe_to_write_are_skipped tests.test_box.Box.test_the_size_and_the_number_of_files_are_capped tests.test_box.Box.test_copied_files_cannot_be_run_and_nothing_else_comes_along tests.test_box.Box.test_the_folder_must_be_new_or_empty tests.test_box.Names'),
    ("the box is root", "box.py", '            "--user", NOBODY,\n', "", "tests.test_box.Box.test_it_is_not_root_and_cannot_become_root"),
    ("the box keeps capabilities", "box.py", '            "--cap-drop", "ALL",\n', "", "tests.test_box.Box.test_it_is_not_root_and_cannot_become_root"),
    ("the box may gain privileges", "box.py", '            "--security-opt", "no-new-privileges",\n', "", "tests.test_box.Box.test_it_is_not_root_and_cannot_become_root"),
    ("the root filesystem is writable", "box.py", '            "--read-only",\n', "", "tests.test_box.Box.test_the_root_filesystem_cannot_be_written"),
    ("mounts are writable", "box.py", "target=%s,readonly", "target=%s", "tests.test_box.Box.test_a_mount_from_the_host_is_read_only"),
    ("no process limit", "box.py", '            "--pids-limit", str(int(self.pids)),\n', "", "tests.test_box.Box.test_processes_are_limited"),
    ("no memory limit", "box.py", '            "--memory", "%dm" % self.memory_mb,\n            "--memory-swap", "%dm" % self.memory_mb,\n', "", "tests.test_box.Box.test_memory_is_limited"),
    ("commands are not timed out inside", "box.py", '"timeout", "-s", "KILL", "%g" % seconds] + list(argv)', '"env"] + list(argv)', "tests.test_box.Box.test_a_command_that_runs_too_long_is_killed"),
    ("paths are not confined", "box.py", "        if full != WORK and not full.startswith(WORK + \"/\"):", "        if False:", "tests.test_box.Box.test_paths_outside_work_are_refused_by_the_file_tools"),
    ("tmp can run programs", "box.py", "/tmp:rw,nosuid,nodev,noexec,size=16m", "/tmp:rw,nosuid,nodev,exec,size=16m", "tests.test_box.Box.test_tmp_cannot_run_programs"),
    ("the host's environment is passed in", "box.py", '            "--env", "HOME=" + WORK,\n', '            "--env", "HOME=" + WORK,\n' + "".join('            "--env", %r,\n' % k for k in ["LISPBOX_HOST_SECRET"]), "tests.test_box.Box.test_the_host_is_not_visible"),
]


def main():
    skip_box = "--no-box" in sys.argv[1:]
    work = os.path.join(tempfile.mkdtemp(prefix="lispbox-mutants-"), "copy")
    chosen = [m for m in MUTANTS if not (skip_box and m[1] == "box.py")]
    missed = []
    try:
        for label, name, old, new, tests in chosen:
            if os.path.exists(work):
                shutil.rmtree(work)
            shutil.copytree(ROOT, work, ignore=shutil.ignore_patterns("__pycache__", ".git"))
            path = os.path.join(work, "lispbox", name)
            with open(path) as handle:
                text = handle.read()
            if text.count(old) != 1:
                print("%-42s cannot be applied: the code it changes has moved" % label)
                missed.append(label)
                continue
            with open(path, "w") as handle:
                handle.write(text.replace(old, new))
            try:
                done = subprocess.run([sys.executable, "-m", "unittest"] + tests.split(), cwd=work,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
                caught = done.returncode != 0
                how = "a test failed" if caught else ""
            except subprocess.TimeoutExpired:
                caught, how = True, "the tests did not finish in two minutes"
            print("%-42s %s" % (label, "noticed: " + how if caught else "NOT NOTICED"))
            if not caught:
                missed.append(label)
    finally:
        shutil.rmtree(os.path.dirname(work), ignore_errors=True)
    print("%d of %d noticed" % (len(chosen) - len(missed), len(chosen)))
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
