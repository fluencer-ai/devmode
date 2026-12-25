"""Tests for the guardrails functional core: pure values, no mocks.

Run:  python3 -m unittest test_guardrails   (from this directory)
"""
import contextlib
import os
import signal
import time
import unittest
import unittest.mock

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

    def test_a_deny_wins_over_an_earlier_ask_in_the_same_command(self):
        for cmd in ("git reset --hard; rm -rf /", "git clean -fd && rm -rf ~",
                    "git checkout -- . ; rm -rf /"):
            self.assertEqual(bash(cmd)[0], "deny", cmd)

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

    # R06 asks when a command reads a secret file, not when it only mentions one
    def test_mentioning_a_secret_file_is_not_reading_it(self):
        env = "." + "env"
        cred = f"LoadCredential=app{env}:/root/ops/app{env}"
        for cmd in (
            f"python3 - <<'EOF'\np='a.ts'\ns=open(p).read().replace('X','{cred}')\nopen(p,'w').write(s)\nEOF",
            f"python3 - <<'EOF'\nopen('unit.service','a').write('EnvironmentFile=/root/app/{env}')\nEOF",
            f"python3 - <<'EOF'\nprint('config/{env}')\nEOF",
            f"python3 - <<'EOF'\np='a.ts'\ns=open(p).read()\nprint(s.count('{env}'), s.replace('x/{env}', 'y'))\nEOF",
            f"python3 - <<'EOF'\nimport os\nprint(os.path.exists('{env}'))\nEOF",
            f"python3 - <<'EOF'\nfrom pathlib import Path\nprint(Path('app/{env}').exists())\nEOF",
            f"python3 - <<'EOF'\nSKIP = {{'{env}', 'dist'}}\nprint(len(SKIP))\nEOF",
            f"python3 -c \"p='a.ts'; s=open(p).read(); open(p,'w').write(s.replace('X','{cred}'))\"",
            f"node -e \"fs.writeFileSync('a.ts', '/root/x/app{env}')\"",
            f"bash <<'EOF'\necho 'copy {env}.example to {env}'\nEOF",
            f"cat > run.sh <<'EOF'\nssh host 'bash -s' <<'IN'\ncat {env}\nIN\npython3 - <<'PY'\nopen('{env}')\nPY\nEOF",
            f"python3 - <<'EOF'\nx = 1\nprint(f'copy {env} to {{x}}', open(p).read())\nEOF",
            f"python3 - <<'EOF'\nimport os\nprint(f\"{{os.path.exists('{env}')}}\")\nEOF",
            f"python3 - <<'EOF'\nprint('config/{env}', Path(p).read_text())\nEOF",
            f"python3 - <<'EOF'\nSKIP = set()\nSKIP.add('{env}')\nprint(SKIP)\nEOF",
            f"python3 - <<'EOF'\ndef f():\n    \"\"\"Never print '{env}'.\"\"\"\nprint(f())\nEOF",
            f"python3 - <<'EOF'\ns = open(p).read()\nswap(\"\"\"keys live in '{env}' (`{env}`)\"\"\", 'x')\nEOF",
            f"wc -l {env}", f"ls -la {env}", f"cat {env}.example", f"source {env}.example", ". venv/bin/activate",
            "cat src/token.ts", "cat docs/chave-de-leitura.md", "grep -rn x src/tokens", "node -e \"h['token-type']\"",
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual("allow", bash(cmd)[0])

    def test_really_reading_a_secret_file_asks(self):
        env = "." + "env"
        py = "python3 - <<'EOF'\n{}\nEOF"
        for cmd in (
            f"source {env}", f". ./{env}", f"set -a; source /root/app/{env}; set +a", f"bash -c 'source {env}'",
            f"python3 -c \"print(open('{env}').read())\"", f"python3.12 -Ic \"print(open('{env}').read())\"",
            f"node -e \"console.log(require('fs').readFileSync('{env}','utf8'))\"",
            f"ruby -e \"puts File.read('{env}')\"", f"python3 load.py {env}",
            f"bash <<'EOF'\ncat {env}\nEOF", f"bash -c 'python3 -' <<'EOF'\nprint(open('{env}').read())\nEOF",
            py.format(f"print(open('/root/ops/app{env}').read())"),
            py.format(f"import os\nprint(open(os.path.expanduser('~/app/{env}')).read())"),
            py.format(f"from pathlib import Path\nprint(Path('{env}').read_text())"),
            py.format(f"p = '{env}'\nprint(open(p).read())"),
            py.format(f"from pathlib import Path\np = Path('{env}')\nprint(p.read_text())"),
            py.format(f"for f in ['a', '{env}']:\n    print(open(f).read())"),
            py.format(f"print(open(\n    '{env}'\n).read())"),
            py.format(f"import subprocess\nsubprocess.run(['cat', '{env}'])"),
            py.format(f"import shutil\nshutil.copy('{env}', '/tmp/x')"),
            py.format(f"import zipfile\nz = zipfile.ZipFile('a.zip', 'w')\nz.write('{env}')"),
            py.format(f"# print(\nprint(open('{env}').read())"),
            py.format(f"from pathlib import Path\nprint((Path.home() / '{env}').read_text())"),
            py.format(f"from pathlib import Path\nprint((Path.home() / '{env}').expanduser().read_text())"),
            py.format(f"from pathlib import Path\nfor l in (Path.cwd() / '{env}').open():\n    print(l)"),
            py.format(f"from pathlib import Path\np = Path('{env}')\nprint(p.open().read())"),
            py.format(f"from pathlib import Path\np = Path('{env}')\nprint(p.open('r').read())"),
            py.format(f"from pathlib import Path\np = '{env}'\nprint(Path(p).read_text())"),
            py.format(f"print(f\"{{open('{env}').read()}}\")"),
            py.format(f"print(f'{{open('{env}').read()}}')"),  # Python 3.12 accepts the same quote inside
            f"node - <<'EOF'\nconst fs = require('fs'); console.log(`${{fs.readFileSync('{env}', 'utf8')}}`)\nEOF",
            py.format(f'print(f"""{{open(\'{env}\').read()}}""")'),
            py.format(f'print(f"""say "hi" {{open(\'{env}\').read()}}""")'),
            py.format(f"print(f\'\'\'{{open('{env}').read()}}\'\'\')"),
            py.format(f'x = """\na\n""" + open(\'{env}\').read() + """\nb\n"""'),
            py.format(f"import tarfile\nt = tarfile.open('a.tgz', 'w:gz'); t.add('{env}')"),
            py.format(f"import os\nfor f in os.listdir('.'):\n    if f.endswith('{env}'):\n        print(open(f).read())"),
            "cat ~/.config/app/chave-principal", "cat token-prod.txt", "cat token", "cp token-prod.txt /tmp/x",
            "cp -t /tmp token-prod.txt", "cp -rt /tmp token-prod.txt", "cp -t/tmp token-prod.txt",
            "sort -o out.txt token-prod.txt", "cat token-prod.txt > out.txt",
        ):
            with self.subTest(cmd=cmd):
                d = bash(cmd)
                self.assertEqual("ask", d[0])
                self.assertTrue(d[1].startswith("R06"), d)

    def test_key_and_token_names_only_change_what_a_read_does(self):
        for path in ("config/chave-principal", "token-prod.txt"):
            self.assertEqual("allow", write(path)[0], path)  # the owner asked for a question on reads, no new refusal
            for cmd in (f"echo x | tee {path}", f"tee -a {path} < a.txt", f"cp a.txt {path}", f"sort -o {path} a.txt",
                        f"cat > {path} <<'EOF'\nabc\nEOF", f"cat a.txt >{path}", f"cat a.txt >> {path}"):
                self.assertEqual("allow", bash(cmd)[0], cmd)

    def test_long_code_full_of_quotes_and_calls_is_judged_in_linear_time(self):
        env = "." + "env"
        for unit in (f"print('{env}')\n", f"'{env}',", "a(", "\\'", "'", "x" * 9 + " ", f"p='{env}';", f"w.write('{env}')\n",
                     f"f\"{{open('a')}}{{'{env}'}}\"\n", "f'{", "print((", "`${", "f\"\"\"{", "\"\"\"a\'\'\'b"):
            body = unit * (200_000 // len(unit))
            with self.subTest(unit=unit), deadline(15):
                bash(f"python3 - <<'EOF'\n{body}\nEOF")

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

    def test_sudo_as_an_operand_is_not_run(self):
        # A path to sudo that a read-only program only names is allowed; run, by any wrapper, it is refused.
        for cmd in ("file /usr/bin/sudo && echo ok", "ls -l /usr/bin/sudo | head", "which sudo",
                    "stat /usr/bin/sudo; echo done"):
            self.assertEqual(bash(cmd)[0], "allow", repr(cmd))
        for cmd in ("/usr/bin/sudo rm x", "nice -n 5 /usr/bin/sudo ls", "timeout 5 /usr/bin/sudo ls",
                    "time -p /usr/bin/sudo ls", "xargs -0 /usr/bin/sudo rm", "echo `/usr/bin/sudo ls`",
                    "echo $(/usr/bin/sudo ls)", "(sudo ls)", "echo `sudo ls`", "env -i /usr/bin/sudo ls"):
            self.assertEqual(bash(cmd)[0], "deny", repr(cmd))

    def test_sudo_by_path_behind_any_runner_is_refused(self):
        # A program that runs the rest of its line as a command, and the command after `find -exec`.
        for cmd in ("find . -exec /usr/bin/sudo rm {} \\;", "find . -execdir /usr/bin/sudo rm {} +",
                    "find . -ok /usr/bin/sudo rm {} ;", "stdbuf -oL /usr/bin/sudo ls", "setsid /usr/bin/sudo id",
                    "ionice -c3 /usr/bin/sudo id", "flock /tmp/l /usr/bin/sudo id", "chrt -f 1 /usr/bin/sudo id",
                    "unbuffer /usr/bin/sudo id", "doas /usr/bin/sudo id", "pkexec /usr/bin/sudo id",
                    "taskset -c 0 /usr/bin/sudo id"):
            self.assertEqual(bash(cmd)[0], "deny", repr(cmd))
        for cmd in ("file /usr/bin/sudo", "find /usr/bin -name sudo", "find . -exec file /usr/bin/sudo ;"):
            self.assertEqual(bash(cmd)[0], "allow", repr(cmd))

    def test_force_push_is_refused_in_any_flag_spelling(self):
        for cmd in ("git push -uf origin main", "git push -fu origin main", "git push -vf", "git push --force-with-lease",
                    "git push --force-with-lease=main:abc origin main", "git push --force-if-includes origin main",
                    "git  push  -f", "git\tpush\t-f", "git push origin +main", "git -C repo push -f",
                    "/usr/bin/git push -uf origin main", '"git" push -f'):
            self.assertEqual(bash(cmd)[0], "deny", repr(cmd))
        for cmd in ("git push -u origin main", "git push origin main", "git push --follow-tags",
                    "git push origin main && tar -xzf a.tgz", "git pull -f"):
            self.assertEqual(bash(cmd)[0], "allow", repr(cmd))

    # S9: the guard's own wiring asks (the user edits it on purpose); a shell write is judged like a Write
    def test_writes_to_the_guards_wiring_ask(self):
        for path in (".claude/settings.json", ".claude/settings.local.json", "/Users/me/.claude/settings.json",
                     ".claude/hooks/guardrails.py", ".claude/hooks/notify.sh", ".codex/hooks/codex_hooks.py",
                     ".codex/config.toml", ".codex/hooks.json", "integrations/conductor-beads/hooks/guardrails.py",
                     "x/verify_gate.py", "devmode_phase_gate.py", "./a/../.claude/settings.json"):
            for tool in ("Write", "Edit", "MultiEdit"):
                self.assertEqual(evaluate(tool, {"file_path": path})[0], "ask", (tool, path))
        for path in (".claude/agents/x.md", ".claude/commands/devmode.md", "docs/settings.json",
                     "src/hooks/useThing.ts", "test_guardrails.py", ".claude/settings.json.example"):
            self.assertEqual(write(path)[0], "allow", path)

    def test_writes_to_the_gates_saved_state_ask(self):
        # The Stop gates keep how far they read in ~/.devmode/cache/gates; a forged state could hide an action.
        for path in ("/Users/me/.devmode/cache/gates/abc.json", "~/.devmode/cache/gates/x", ".devmode/cache/gates/"):
            self.assertEqual(write(path)[0], "ask", path)
        for cmd in ("echo {} > ~/.devmode/cache/gates/abc.json", "rm -f ~/.devmode/cache/gates/abc.json",
                    "cd ~/.devmode/cache/gates && echo x > abc.json"):
            self.assertEqual(bash(cmd)[0], "ask", repr(cmd))
        for path in (".devmode/cache/other.json", ".devmode/scorecard.json", "src/cache/gates.py"):
            self.assertEqual(write(path)[0], "allow", path)

    def test_gates_state_under_a_custom_devmode_home_asks(self):
        with unittest.mock.patch.dict(os.environ, {"DEVMODE_HOME": "/data/dm"}):
            self.assertEqual(write("/data/dm/cache/gates/v.json")[0], "ask")
            self.assertEqual(bash("echo {} > /data/dm/cache/gates/v.json")[0], "ask")
            self.assertEqual(write("/data/dm/memories.jsonl")[0], "allow")

    def test_shell_writes_to_the_guards_wiring_ask(self):
        for cmd in ("echo {} > .claude/settings.json", "cat x >> .claude/settings.local.json",
                    "printf x >.claude/hooks/guardrails.py", "echo x>.claude/settings.json",
                    'echo x > ".claude/settings.json"', "echo x &> .claude/settings.json", "echo x >| .codex/hooks.json",
                    "echo x | tee .codex/config.toml", "echo x | tee -a ~/.claude/settings.json",
                    "sed -i '' 's/a/b/' .claude/settings.json", "sed -i.bak s/a/b/ .codex/hooks/codex_hooks.py",
                    "sed --in-place s/a/b/ x/verify_gate.py", "cp /tmp/s.json .claude/settings.json",
                    "mv x.py .claude/hooks/guardrails.py", "cp evil.py .claude/hooks/", "cp settings.json .claude/",
                    "cp -t .claude/hooks evil.py", "ln -sf /tmp/x .claude/hooks/verify_gate.py",
                    "rm .claude/hooks/guardrails.py", "mv .claude/settings.json /tmp/old.json",
                    "dd if=/tmp/x of=.codex/config.toml", "cat > ~/.claude/settings.json <<EOF\n{}\nEOF",
                    "ls; echo x > .claude/settings.json", 'bash -c "echo x > .claude/settings.json"',
                    "echo x 2>&1 > .codex/hooks.json"):
            self.assertEqual(bash(cmd)[0], "ask", repr(cmd))
        for cmd in ("cat .claude/settings.json", "grep hooks .claude/settings.json", "echo x > out.txt",
                    "ls 2>&1 > log.txt", "cp .claude/settings.json /tmp/backup.json", "sed -n 1p .claude/settings.json",
                    'git commit -m "write > .claude/settings.json"', "python3 x.py > report.json",
                    "cat <<EOF > notes.md\necho x > .claude/settings.json\nEOF", "ls >&2", "cp a.md .claude/agents/"):
            self.assertEqual(bash(cmd)[0], "allow", repr(cmd))

    def test_shell_writes_after_cd_or_through_a_variable_ask(self):
        # A relative path is read from the last `cd` before it; `$f` set in the same command is resolved.
        for cmd in ("cd .claude && echo {} > settings.json", "f=.claude/settings.json; echo x > $f",
                    'f=.claude/settings.json; echo x > "${f}"', "cd .claude && jq . settings.json > t && mv t settings.json",
                    "d=.claude; cd $d && cp /tmp/s.json settings.json", "pushd .codex && echo x > hooks.json",
                    "cd ~/.claude; echo x | tee settings.local.json", "cd /tmp && cd ~/.ssh && echo k >> authorized_keys",
                    "h=.claude/hooks; cp evil.py $h/guardrails.py", "cd .claude && rm -f settings.json",
                    "cd $HOME/proj/.claude && echo > settings.json",
                    'cd "$(git rev-parse --show-toplevel)/.claude" && echo {} > settings.json',
                    "cd $X && cd .codex && echo x > hooks.json", "cd ${ROOT}/.claude/hooks && cp /tmp/e.py guardrails.py"):
            self.assertEqual(bash(cmd)[0], "ask", repr(cmd))
        for cmd in ("cd src && echo x > settings.json", "cd .claude && echo x > agents/a.md",
                    "cd .claude && cd .. && echo x > settings.json", "f=out.txt; echo x > $f",
                    "cd .claude && cat settings.json", "cd .claude && git status > /tmp/s.txt",
                    "cd $HOME/src && echo x > settings.json", "cd $X && echo x > out.txt"):
            self.assertEqual(bash(cmd)[0], "allow", repr(cmd))

    def test_long_run_of_cd_and_writes_is_judged_in_linear_time(self):
        size = 50000
        for unit in ("cd a; echo > x; ", "f=x; echo > $f; ", "pushd a/b && tee c; "):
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

    def test_variables_that_double_are_judged_in_linear_time(self):
        # `a=$a$a` doubles the value each time; past PATH_MAX the variable stays as written, so the command is
        # still judged (R07 here) before the hook timeout, and a huge value can never fail the guard open.
        double = "a=x; " + "a=$a$a; " * 40
        for cmd, decision in ((double + "echo > $a; echo k > .env", "deny"), (double + "rm -rf $a", "ask"),
                              (double + "cd $a && echo k > .env", "deny"), (double + "echo > $a$a$a$a", "allow")):
            for _ in range(3):
                start = time.perf_counter()
                bash("echo hello world; " * 20)
                limit = 1.0 + 5 * (time.perf_counter() - start)
                start = time.perf_counter()
                try:
                    with deadline(limit):
                        result = bash(cmd)
                except AssertionError:
                    continue
                if time.perf_counter() - start < limit:
                    break
            else:
                self.fail(f"{cmd[-30:]!r} took over 1 s + 5x a plain command, three times")
            self.assertEqual(result[0], decision, cmd[-30:])

    def test_shell_redirection_into_a_secret_gets_the_write_decision(self):
        env = "." + "env"
        for cmd in (f"echo A=1 > {env}", f"echo A=1 >> config/{env}.local", "printf k > keys/server.pem",
                    f"echo x | tee -a {env}", f"cat <<EOF > {env}\nA=1\nEOF", f"echo x &>{env}", f'echo x > "{env}"',
                    f"echo x>{env}", f'bash -c "echo A=1 >> {env}"', f"echo $'A=1' > $'{env}'"):
            self.assertEqual(bash(cmd)[0], "deny", repr(cmd))
            self.assertEqual(bash(cmd)[0], write(env)[0])
        for cmd in (f"mv /tmp/x {env}", f"cp {env}.example {env}", "echo k >> ~/.ssh/authorized_keys",
                    "ssh-keyscan host >> ~/.ssh/known_hosts", f"sed -i s/a/b/ {env}"):
            self.assertEqual(bash(cmd)[0], "ask", repr(cmd))
        for cmd in (f"echo A=1 > {env}.example", f"cat {env}.example > /tmp/x"):
            self.assertEqual(bash(cmd)[0], "allow", repr(cmd))

    # The `< file` scan in R06 is linear too: a long run of `<` once backtracked quadratically.
    def test_long_run_of_input_redirections_is_judged_in_linear_time(self):
        size = 50000
        for unit in ("<", "<a", "< <x"):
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
        env = "." + "env"
        self.assertEqual(bash(f"while read l; do echo $l; done <<<{env}")[0], "ask")
        self.assertEqual(bash(f"x <a<b{env}")[0], "ask")

    def test_ansi_c_control_escapes_are_decoded_as_bash_does(self):
        # `\cX` is control-X; a NUL (`\c@`, `\0`) ends the word, so `$'.env\c@'` names `.env`.
        env = "." + "env"
        for cmd in (f"cat $'{env}\\c@'", f"cat $'{env}\\0'", f"cat $'{env}\\c@x'", f"cat $'{env}\\x00'",
                    f"cat $'\\cA{env}'", f"cat $'{env}r\\c'"):  # the last: zsh reads `\c` as `c`, naming `.envrc`
            self.assertEqual(bash(cmd)[0], "ask", cmd)
        for cmd in ("echo $'a\\cAb'", "echo $'\\c'", "echo $'\\c\\\\'", "echo $'\\c?'", f"echo $'{env}\\cJ'"):
            self.assertEqual(bash(cmd)[0], "allow", cmd)
        from guardrails import _ansi_c
        self.assertEqual(_ansi_c("$'\\cA\\c?\\ca\\c[\\c\\\\x'"), "'\x01\x7f\x01\x1b\x1cx'")
        self.assertEqual(_ansi_c("$'ab\\c'"), "'ab\\c'")

    # R09: a project's build.sh can replace an installed app, so running it asks, however it is started
    def test_running_build_sh_asks(self):
        for cmd in ("./build.sh", "./build.sh --prod", "build.sh", "bash build.sh", "sh ./build.sh", "zsh build.sh",
                    "/Users/me/app/build.sh", "bash /Users/me/app/build.sh", '"$PWD/build.sh"', "~/app/build.sh",
                    "cd app && ./build.sh", "npm ci; ./build.sh | tee log", "(cd app; ./build.sh)", "echo a\n./build.sh",
                    "./build.sh>log 2>&1", "nohup ./build.sh &", "if ./build.sh; then echo ok; fi", "$'./build.sh'",
                    "bash -x build.sh", "bash -euo pipefail ./build.sh", "bash -- build.sh", "bash < build.sh",
                    "source build.sh", ". ./build.sh", "A=1 ./build.sh", "env A=1 ./build.sh", "exec ./build.sh",
                    "nice -n 5 ./build.sh", "timeout 600 bash ./build.sh", "caffeinate -i ./build.sh", "time -p ./build.sh",
                    "bash -c ./build.sh", "bash -lc 'cd app && ./build.sh --prod'", "find . -name app -exec ./build.sh {} +",
                    "out=$(./build.sh)", 'out="$(bash ./build.sh 2>&1)"', 'out="$($\'\\x62uild.sh\')"',
                    "$'\\x62uild.sh'", "./b\\uild.sh", "'buil'd.sh", "eval ./build.sh", 'eval "./build.sh"',
                    "echo `./build.sh`", "out=`./build.sh --prod`", 'echo "it\'s `bash build.sh`"',
                    "echo 'a' `./build.sh`", "cat build.sh | bash", "cd app && cat ./build.sh | sh -s -- --prod",
                    "cat build.sh |\nbash -x", "timeout -s KILL 600 ./build.sh", "timeout -k 5 60 ./build.sh",
                    "env -u FOO ./build.sh", "env -C app A=1 ./build.sh", "exec -a x ./build.sh",
                    "ls | xargs -I {} ./build.sh {}", "caffeinate -t 60 ./build.sh"):
            decision, reason = bash(cmd)
            self.assertEqual(decision, "ask", cmd)
            self.assertIn("R09", reason, cmd)

    def test_naming_build_sh_or_running_another_script_does_not_ask(self):
        for cmd in ("cat build.sh", "ls -l ./build.sh", "git add build.sh", "chmod +x build.sh", "bash -n build.sh",
                    "shellcheck build.sh", "time cat build.sh", "command -v build.sh", "grep -n foo build.sh",
                    "git commit -m 'document `./build.sh`'", "echo 'run ./build.sh'", "cat > notes <<EOF\n./build.sh\nEOF",
                    "bash test.sh build.sh", "./docker-build.sh", "./build.sh.bak", "./build.shx", "bash prebuild.sh",
                    "npm run build", "make build", "python3 build.py", "./build", "./install.sh", "ls build.sh/",
                    "SCRIPT=./build.sh cat README.md", "S=./build.sh", "env --chdir=./build.sh echo ok",
                    "env S=./build.sh make", 'git commit -m "document \\`./build.sh\\`"', "echo `cat build.sh`",
                    "gh pr create --body \"$(cat <<'EOF'\nit's `./build.sh`\nEOF\n)\"", "eval cat build.sh",
                    'echo "`date` ./build.sh `date`"', "cat build.sh | grep bash", "cat build.sh | bash -n",
                    "cat build.sh || bash", "cat build.sh; bash", "cat build.sh | bash test.sh", "cat a.sh | bash",
                    "env -u FOO cat build.sh", "timeout -s KILL 5 cat build.sh", "env -C build.sh ls"):
            self.assertEqual(bash(cmd)[0], "allow", cmd)

    def test_a_refused_command_stays_refused_next_to_build_sh(self):
        self.assertEqual(bash("./build.sh && sudo ls")[0], "deny")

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
