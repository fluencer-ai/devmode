"""Tests for the guardrails functional core: pure values, no mocks.

Run:  python3 -m unittest test_guardrails   (from this directory)
"""
import contextlib
import os
import signal
import time
import unittest

from guardrails import evaluate


_CWD = os.getcwd()


def setUpModule():
    """A relative rm operand is judged against the working directory, and one inside temp is a temp delete
    (allowed). Judge from the filesystem root, so the results do not depend on where the repo lives
    (a checkout under /private/tmp would turn every relative `rm -rf build/` into an allow)."""
    os.chdir(os.path.abspath(os.sep))


def tearDownModule():
    os.chdir(_CWD)


def bash(cmd):
    return evaluate("Bash", {"command": cmd})


def write(path):
    return evaluate("Write", {"file_path": path})


@contextlib.contextmanager
def deadline(seconds):
    """Cut a runaway call short (SIGALRM, where the OS has it) so a slow scan fails the test fast."""
    if not hasattr(signal, "setitimer"):
        yield
        return

    def stop(*_):
        raise AssertionError(f"still running after {seconds:.1f}s")
    old = signal.signal(signal.SIGALRM, stop)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


class GuardrailTest(unittest.TestCase):
    # deny rules
    def test_sudo_denied(self):
        self.assertEqual(bash("sudo rm x")[0], "deny")

    def test_force_push_denied(self):
        self.assertEqual(bash("git push --force origin main")[0], "deny")
        self.assertEqual(bash("git push -f")[0], "deny")

    def test_no_verify_denied(self):
        self.assertEqual(bash("git commit --no-verify -m x")[0], "deny")

    def test_rm_rf_root_denied(self):
        self.assertEqual(bash("rm -rf /")[0], "deny")

    def test_write_to_env_denied(self):
        self.assertEqual(write("config/.env")[0], "deny")

    def test_write_to_git_denied(self):
        self.assertEqual(write(".git/config")[0], "deny")

    # ask (warn) rules
    def test_reset_hard_asks(self):
        self.assertEqual(bash("git reset --hard HEAD~1")[0], "ask")

    def test_rm_rf_scoped_asks(self):
        self.assertEqual(bash("rm -rf build/")[0], "ask")

    def test_secret_read_asks(self):
        self.assertEqual(bash("cat .env")[0], "ask")

    # R05 reads the rm flags, not one spelling of them
    def test_rm_recursive_force_is_checked_in_any_flag_spelling(self):
        for cmd in ("rm -r -f build/", "rm -R -f build/", "rm -f -r build/", "rm --recursive --force build/"):
            self.assertEqual(bash(cmd)[0], "ask", cmd)
        for cmd in ("rm -r -f /", "rm --recursive --force ~", "rm -R -f *"):
            self.assertEqual(bash(cmd)[0], "deny", cmd)

    def test_rm_rf_denies_only_root_targets_and_asks_inside_home(self):
        for cmd in ("rm -rf ~", "rm -rf ~/", "rm -rf $HOME", "rm -rf /*", "rm -rf *", "rm -rf build/ ~"):
            self.assertEqual(bash(cmd)[0], "deny", cmd)
        for cmd in ("rm -rf ~/Projects/old-build", "rm -rf $HOME/old-build"):
            self.assertEqual(bash(cmd)[0], "ask", cmd)

    def test_rm_rf_root_is_denied_however_the_call_is_wrapped(self):
        for cmd in ("bash <<EOF\nrm -rf /\nEOF", "find . | xargs -0 rm -rf /", "find . | xargs -n 1 rm -rf /",
                    "timeout 5 rm -rf /", "nice -n 10 rm -rf ~", "rm -rf /tmp/a#b /", "rm -rf ///",
                    "rm -rf /.", "rm -rf $HOME/*", "rm -rf ${HOME}/", "rm -rf ~/*", 'bash -c "rm -rf /"'):
            self.assertEqual(bash(cmd)[0], "deny", repr(cmd))

    def test_rm_rf_root_spellings_with_dot_components_are_denied(self):
        for cmd in ("rm -rf ~/./*", "rm -rf $HOME/.//", "rm -rf /./"):
            self.assertEqual(bash(cmd)[0], "deny", cmd)
        self.assertEqual(bash("rm -rf .")[0], "ask")  # the current directory is scoped, not root

    def test_rm_rf_quoted_operands_keep_their_scope(self):
        self.assertEqual(bash('rm -rf "/tmp/cache(old)" ./build')[0], "ask")
        for cmd in ('rm -rf "/tmp/cache old"', "rm -rf /tmp/cache # cleanup"):
            self.assertEqual(bash(cmd)[0], "allow", cmd)

    def test_a_quoted_hash_is_not_a_comment(self):
        for cmd in ('rm -rf "#x" /', "rm -rf '#x' /", 'rm -rf "a #x" /', "rm -rf \\#x /"):
            self.assertEqual(bash(cmd)[0], "deny", cmd)
        for cmd in ("ls # rm -rf /", "ls #rm -rf /", "rm -rf /tmp/x # /"):
            self.assertEqual(bash(cmd)[0], "allow", cmd)

    def test_ansi_c_quoting_is_read_as_the_word_it_spells(self):
        for cmd in ("$'rm' -rf /", "$'r'm -rf /", "$'\\x72m' -rf /", "bash -c \"$'rm' -rf /\""):
            self.assertEqual(bash(cmd)[0], "deny", cmd)
        self.assertEqual(bash("cat $'." + "env'")[0], "ask")
        self.assertEqual(bash("echo $'a\\tb'")[0], "allow")

    def test_a_bare_hex_escape_does_not_open_the_guard(self):
        # `$'\x'` with no hex digit is legal bash (it prints `\x`); it must not
        # crash the reader, since the hook fails open on a crash.
        for esc in ("\\x", "\\u", "\\U", "\\xZ"):
            for cmd in (f"echo $'{esc}' ; rm -rf /", f"rm -rf / $'{esc}'"):
                self.assertEqual(bash(cmd)[0], "deny", cmd)
            self.assertEqual(bash(f"rm -rf /etc $'{esc}'")[0], "ask")
        self.assertEqual(bash("echo $'\\U' && cat ." + "env")[0], "ask")

    def test_an_escaped_space_before_a_hash_does_not_start_a_comment(self):
        # In bash `/tmp/a\ #b` is one word, `/tmp/a #b`; the `/` after it is a target.
        self.assertEqual(bash("rm -rf /tmp/a\\ #b /")[0], "deny")
        self.assertEqual(bash("rm -rf /tmp/a\\ #b ~")[0], "deny")
        self.assertEqual(bash("rm -rf /tmp/a\\ #b /etc")[0], "ask")
        self.assertEqual(bash("rm -rf /tmp/a\\\\ #b /")[0], "allow")  # `\\` then a real comment

    def test_code_heredoc_reading_a_secret_file_asks(self):
        for name in ("credentials.prod.json", "id_rsa.backup", "id_rsa"):
            self.assertEqual(bash(f"python3 - <<EOF\nopen('{name}').close()\nEOF")[0], "ask", name)
        self.assertEqual(bash("python3 - <<EOF\nprint(d['token'])\nEOF")[0], "allow")

    def test_rm_rf_with_targets_from_input_or_after_double_dash_asks(self):
        for cmd in ("find . -name build | xargs rm -rf", "rm -rf -- -x", "rm -rf -- -rf build"):
            self.assertEqual(bash(cmd)[0], "ask", cmd)
        self.assertEqual(bash("rm -rf /tmp/scratch-build")[0], "allow")

    # R07 uses the same secret-file rule as R06, plus .git and ~/.ssh
    def test_write_guard_uses_the_secret_file_rule(self):
        env = "." + "env"
        for path in (f"config/{env}", f"{env}.local", "keys/id_rsa", "certs/server.pem",
                     "credentials.json", "/home/me/.ssh/authorized_keys", "/home/me/.ssh/config",
                     f"config/{env}rc.local", f"config/{env}-prod", "keys/id_rsa.backup", "keys/id_ed25519-old",
                     "config/secrets-production.yaml", "config/credentials.prod.json", "secrets_staging.toml",
                     "certs/service.pem.bak", f"config/{env}.local~", "config/credentials.staging.json.bak",
                     "config/client_secret.json"):
            self.assertEqual(write(path)[0], "deny", path)
        for path in (f"{env}.example", "docs/secrets-policy.md", "src/credentials_form.tsx"):
            self.assertEqual(write(path)[0], "allow", path)

    # quoted paths with spaces stay one argument; quoted text runs only where executed
    def test_quoted_paths_with_spaces_keep_their_program(self):
        env = "." + "env"
        self.assertEqual(bash(f'cat "Projetos pessoais/{env}"')[0], "ask")
        self.assertEqual(bash('rm -rf "My Folder/build"')[0], "ask")
        self.assertEqual(bash('cat "Projetos pessoais/nota.txt"')[0], "allow")

    def test_quoted_commands_are_opened_only_where_they_run(self):
        env = "." + "env"
        for cmd in (f'ssh host "cat {env}"', 'bash -c "rm -rf /Users/x/y"', f'sh -lc "cat {env}"',
                    f'docker exec app sh -c "cat {env}"', f'eval "cat {env}"',
                    f'watch "cat {env}"', f'watch -n 2 "cat {env}"', f'bash -ce "cat {env}"',
                    f'bash -ec "cat {env}"'):
            self.assertEqual(bash(cmd)[0], "ask", cmd)
        for cmd in (f'echo "cat {env}"', f'git commit -m "see {env} docs; cat later"'):
            self.assertEqual(bash(cmd)[0], "allow", cmd)

    # S5: a long command full of unclosed heredocs is judged in linear time, not stalled by backtracking.
    # The bound is relative to a plain command of the same length, so a busy machine does not fail it;
    # a load spike gets up to three tries (a quadratic scan takes minutes at this size, so it never passes).
    def test_long_pathological_heredoc_command_is_judged_in_linear_time(self):
        size = 50000
        for unit in ("<<a\n", "cat <<EOF\n", "python3 <<a\n"):
            for _ in range(3):
                start = time.perf_counter()
                bash("echo hello world; " * (size // 18))
                limit = 1.0 + 5 * (time.perf_counter() - start)
                start = time.perf_counter()
                try:
                    with deadline(limit):
                        bash(unit * (size // len(unit)))
                except AssertionError:
                    continue
                if time.perf_counter() - start < limit:
                    break
            else:
                self.fail(f"{unit!r} took over 1 s + 5x a plain command, three times")

    # S3: the same command in another spelling gets the same decision
    def test_sudo_is_refused_by_its_basename(self):
        for cmd in ("/usr/bin/sudo rm x", "/usr/local/bin/sudo -n ls", "\\sudo ls", '"sudo" ls',
                    "env A=1 /usr/bin/sudo ls", "ls && /usr/bin/sudo ls", "(/usr/bin/sudo ls)", "sudo\tls"):
            self.assertEqual(bash(cmd)[0], "deny", repr(cmd))
        self.assertEqual(bash("ls /usr/bin/sudoedit-notes")[0], "allow")

    def test_force_push_is_refused_in_any_flag_spelling(self):
        for cmd in ("git push -uf origin main", "git push -fu origin main", "git push -vf", "git push --force-with-lease",
                    "git push --force-with-lease=main:abc origin main", "git push --force-if-includes origin main",
                    "git  push  -f", "git\tpush\t-f", "git push origin +main", "git -C repo push -f",
                    "/usr/bin/git push -uf origin main", '"git" push -f'):
            self.assertEqual(bash(cmd)[0], "deny", repr(cmd))
        for cmd in ("git push -u origin main", "git push origin main", "git push --follow-tags",
                    "git push origin main && tar -xzf a.tgz", "git pull -f"):
            self.assertEqual(bash(cmd)[0], "allow", repr(cmd))

    # allow (the common case stays frictionless)
    def test_normal_bash_allowed(self):
        self.assertEqual(bash("git status")[0], "allow")
        self.assertEqual(bash("npm test")[0], "allow")

    def test_normal_write_allowed(self):
        self.assertEqual(write("src/auth/core.py")[0], "allow")

    def test_unknown_tool_allowed(self):
        self.assertEqual(evaluate("Read", {"file_path": ".env"})[0], "allow")  # reads aren't blocked here


if __name__ == "__main__":
    unittest.main()
