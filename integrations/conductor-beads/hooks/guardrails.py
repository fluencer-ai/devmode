#!/usr/bin/env python3
"""devmode guardrails: a deterministic PreToolUse hook (gates-as-code).

devmode's skills *persuade* via prompts; this hook *enforces* a small set of
safety rules deterministically, so a few dangerous operations are blocked even
when prompt guidance drifts. Adapted (lean, stdlib-only) from the R-rule engine
in Chachamaru127/claude-code-harness (MIT).

Design (devmode-style): `evaluate()` is a **pure functional core** (tool name +
input → decision), tested directly; `main()` is the **imperative shell** (read
the hook JSON from stdin, print the permission decision). Fail-open: any error
or unparseable input → allow (a buggy guard must never block honest work).

Decisions: "allow" (silent), "ask" (user confirms), "deny" (blocked).
Wire it via Claude Code PreToolUse hooks (see hooks.snippet.json).
"""
from __future__ import annotations

import bisect
import json
import re
import sys
from typing import Tuple

# --- R05/R06 v2: ask only when a command really reads a secret or deletes outside temp.
# v1 asked on any cat/head/tail plus the word "secret" or a dotenv name anywhere (heredocs, greps).
import os as _os
import shlex as _shlex

_HEREDOC_OPEN = re.compile(r"<<-?\s*(['\"]?)(\w+)\1")
_HEREDOC_LINE = re.compile(r"^[ \t]*(\w+)[ \t]*(?=\n|\)|\Z)", re.M)  # a line that can close a heredoc
_INTERPRETER = re.compile(r"(?<![\w.-])(python3?|node|ruby|perl|bash|sh|zsh|osascript)\b")  # not the `sh` of run.sh
_READERS = {"cat", "less", "more", "head", "tail", "bat", "strings", "xxd", "od", "hexdump", "nl", "tac", "grep", "egrep",
            "fgrep", "rg", "ag", "sed", "awk", "jq", "yq", "base64", "diff", "sort", "uniq", "cut", "cp", "scp", "openssl",
            "pbcopy", "tee", "dotenv", "source", "."}
_CODE_PROGRAMS = re.compile(r"(python[\d.]*|node|deno|bun|ruby|perl)")
_CODE_FLAG = re.compile(r"-\w*[ceEp]|--eval|--print")  # the next argument is a program: `python3 -Ic "..."`, `node -e "..."`
_PREFIX = {"env", "command", "builtin", "nohup", "time", "exec", "xargs", "nice", "caffeinate", "sudo", "then", "do",
           "else", "if", "while", "until", "!", "{", "timeout"}
_SEP = set(";|&()\n")
_TEMP = ("/tmp/", "/private/tmp/", "/var/folders/", "/private/var/folders/", "/.trash/")


def secret_path(arg: str) -> bool:
    """A path whose contents are a secret: .env files, private keys, credential stores."""
    a = re.sub(r"[\x00-\x1f\x7f]", "_", arg.strip("'\"").lower())  # `$'\cA.env'` names a `*.env` file too
    base = _os.path.basename(a.rstrip("/"))
    base = re.sub(r"(\.(bak|backup|old|orig|save|swp|tmp)|~)+$", "", base)  # a copy of a secret is a secret
    if re.fullmatch(r"\.env(rc)?([._-][\w.-]+)?", base):
        return not re.search(r"\.(example|sample|template|dist|exemplo|modelo)$", base)
    if base.endswith((".pem", ".key", ".p12", ".pfx", ".keystore", ".jks")) or re.fullmatch(r"[\w.-]+\.env", base):
        return True
    if re.fullmatch(r"id_(rsa|dsa|ecdsa|ed25519)([._-][\w.-]+)?", base) and not base.endswith(".pub"):
        return True  # the key and its copies (id_rsa.backup, id_ed25519-old), never the public half
    if re.fullmatch(r"([a-z0-9]+[_-])*(credentials?|secrets?)([_-][a-z0-9]+)*(\.(prod|production|staging|stage|dev|development|local|test))*"
                    r"(\.(json|ya?ml|toml|env|txt|ini|conf))?", base):
        return True  # secrets-production.yaml, credentials.prod.json; not secrets-policy.md or credentials_form.tsx
    if "/.ssh/" in "/" + a and not base.endswith((".pub", "known_hosts", "config", "authorized_keys")) \
            and base not in ("", ".ssh"):
        return True
    return base in ("auth.json", ".netrc", ".pgpass", ".npmrc", ".pypirc", "token", "tokens.json")


def _read_path(arg: str) -> bool:
    """A path that is a secret to read: secret_path plus files named after a key or a token (chave-*, token-*).
    Writes keep to secret_path, so these names ask on a read and are never refused on a write."""
    base = _os.path.basename(arg.strip("'\"").lower())
    return secret_path(arg) or bool(re.fullmatch(r"(chave|token)s?[-_][\w-]+(\.(txt|key))?", base))


def _heredocs(text: str):
    """(start, end) of each heredoc, left to right: `<<WORD`, its line, at least one body line, then the
    first line that is WORD alone (or WORD before a `)`). An unquoted WORD also closes on a line that is a
    prefix of it. One pass plus an index of the closing lines, so a long
    command full of unclosed `<<` stays linear (S5: the regex this replaces backtracked quadratically)."""
    closers = {}
    for m in _HEREDOC_LINE.finditer(text):
        starts, ends = closers.setdefault(m.group(1), ([], []))
        starts.append(m.start())
        ends.append(m.end())
    lengths = sorted({len(w) for w in closers}, reverse=True)
    pos = 0
    while (m := _HEREDOC_OPEN.search(text, pos)) is not None:
        start, pos = m.start(), m.start() + 1
        nl, word = text.find("\n", m.end()), m.group(2)
        sizes = [len(word)] if m.group(1) else [n for n in lengths if n <= len(word)]
        for n in sizes if nl >= 0 else ():
            starts, ends = closers.get(word[:n], ((), ()))
            i = bisect.bisect_left(starts, nl + 2)  # the closing line starts after one body line at least
            if i < len(starts):
                yield start, ends[i]
                pos = ends[i]
                break


def _drop_heredocs(text: str, repl: str) -> str:
    out, last = [], 0
    for start, end in _heredocs(text):
        out += [text[last:start], repl]
        last = end
    return "".join(out) + text[last:]


def _words(cmd: str, fundo: int = 0):
    """Tokens of the command. Heredoc bodies (text, not commands) are dropped; quoted remote commands
    (`ssh host '...'`, `bash -c "..."`) are opened so their inner commands are checked too."""
    text = _drop_heredocs(cmd, "<<TEXT ")
    try:
        lx = _shlex.shlex(text, posix=True, punctuation_chars="();<>|&\n")
        lx.whitespace, lx.whitespace_split = " \t\r", True
        toks = list(lx)
    except ValueError:
        return [t for t in re.split(r"[\s;|&()]+", text) if t]
    out, head, prev, shell = [], None, None, False
    for t in toks:
        if t and set(t) <= _SEP:
            head, shell = None, False
        elif head is None and not (re.match(r"^\w+=", t) or t in _PREFIX):
            head = _os.path.basename(t)
        shell = shell or _os.path.basename(t) in _SHELLS  # `docker exec c sh -c "..."` runs it too
        if fundo < 4 and t != cmd and _runs_as_command(head, prev, t, shell):
            out += [";"] + _words(t, fundo + 1) + [";"]
        else:
            out.append(t)  # a quoted path or message stays ONE argument of its program
        prev = t
    return out


_SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish", "su"}
_REMOTE = {"ssh", "watch", "eval"}


def _runs_as_command(head, prev, tok, shell) -> bool:
    """A quoted string is opened as a command only where something executes it:
    `bash -c "..."`, `su -c "..."`, `eval "..."`, `ssh host "..."`, `watch "..."`."""
    if not (" " in tok or "\n" in tok or ";" in tok or "|" in tok) or head is None:
        return False
    if shell and prev is not None and re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", prev):
        return True
    return head in _REMOTE and prev is not None or head == "eval"


def simple_commands(cmd: str):
    cur, res = [], []
    for t in _words(cmd) + [";"]:
        if t and set(t) <= _SEP:
            w = cur
            while w and (re.match(r"^\w+=", w[0]) or w[0] in _PREFIX):
                w = w[1:]
            if w:
                res.append(w)
            cur = []
        else:
            cur.append(t)
    return res


def reads_secret(cmd: str, depth: int = 0) -> bool:
    """True when some simple command prints, copies or loads a secret file into a program."""
    for w in simple_commands(cmd):
        exe, args = _os.path.basename(w[0]), w[1:]
        if _CODE_PROGRAMS.fullmatch(exe):  # `python3 -c "<code>"` runs the code; any other argument is a file it gets
            code = {i + 1 for i, a in enumerate(args) if _CODE_FLAG.fullmatch(a)}
            if any(_program_reads_secret(exe, a) if i in code else secret_path(a) for i, a in enumerate(args)):
                return True
            continue
        if exe not in _READERS:
            continue
        if exe == "cut" and all(re.fullmatch(r"-f1|1", x) for x in (args[args.index("-f") + 1:args.index("-f") + 2] if "-f" in args else [a for a in args if a.startswith("-f")])):
            continue  # cut -d= -f1 .env lists variable names only (the house rule allows it)
        if exe in ("grep", "egrep", "fgrep", "rg", "ag"):
            if any(re.fullmatch(r"-\w*[qclL]\w*|--(quiet|count|files-with(out)?-matches)", x) for x in args):
                continue  # only says whether/where it matches, never prints a value
            files, skip, have_pat = [], False, any(x in ("-e", "-f", "--regexp") for x in args)
            for x in args:
                if skip:
                    skip = False
                    continue
                if x in ("-e", "-f", "--regexp", "-A", "-B", "-C", "-m", "--include", "--exclude", "-g"):
                    skip = True
                    continue
                if x.startswith("-"):
                    continue
                if not have_pat:
                    have_pat = True
                    continue
                files.append(x)
            if any(_read_path(f) for f in files):
                return True
            continue
        if exe in ("scp", "rsync", "ssh", "sftp"):  # -i key / -F config only authenticate; they never print the file
            args = [a for i, a in enumerate(args) if not (a in ("-i", "-F", "-o", "-e") or (i and args[i - 1] in ("-i", "-F", "-o", "-e")))]
        if any(secret_path(a) or _read_path(a) and not _is_output(exe, args, i)
               for i, a in enumerate(args) if not a.startswith("-") or exe == "openssl"):
            return True
    # `[^\s<]*` stops at the next `<`, so a long run of `<` stays linear; a match that crossed a `<` also
    # matches from the last `<` it crossed.
    if re.search(r"<\s*[^\s<]*\.env\b(?!\.(example|sample|template))", _drop_heredocs(cmd, "")):
        return True  # `while read l; do ...; done < .env`
    last = 0
    for start, end in _heredocs(cmd):  # `python3 - <<EOF ... open('.env') ... EOF`: the body runs
        # Its interpreter sits before the `<<` on the same line, with no `<` between. Without one the body is data
        # (`cat > run.sh <<EOF`), whatever heredocs that text holds.
        name = _INTERPRETER.search(cmd, max(last, cmd.rfind("\n", last, start) + 1, cmd.rfind("<", last, start) + 1), start)
        last = end
        if name and _program_reads_secret(name.group(1), cmd[cmd.index("\n", start) + 1:end], depth):
            return True
    return False


def _is_output(exe: str, args, i: int) -> bool:
    """Whether args[i] is where this command writes: after `>` or sort's `-o`, a file of tee, the target of a copy."""
    before = args[i - 1] if i else ""
    if exe in ("cp", "scp"):
        return i > 0 and i == len(args) - 1 and not any(re.match(r"-[A-Za-z]*t|--target-directory", a) for a in args)
    return before.startswith(">") or exe == "tee" and before != "<" or exe == "sort" and before in ("-o", "--output")


def _program_reads_secret(name: str, code: str, depth: int = 0) -> bool:
    """Whether program text, from a heredoc or a `-c`/`-e` argument, reads a secret file."""
    if name in _SHELLS and depth < 4:  # its lines are commands; `bash -c 'python3 -' <<EOF` feeds code instead
        return reads_secret(code, depth + 1) or code_reads_secret(code)
    if name.startswith("python") or name in ("node", "deno", "bun"):
        return code_reads_secret(code)
    return any(secret_path(s) for s in _QUOTED.findall(code))  # ruby, perl, osascript: any secret path asks


# Any quoted literal that looks like a path (has a dot or a slash, or names a key); secret_path decides.
_QUOTED = re.compile(r"['\"`]([^'\"`\s]*(?:[./][^'\"`\s]*|id_[^'\"`\s]*))['\"`]")


# Python and JavaScript, read as tokens: an escape, a word, a one-line string (in triple quotes or not), a triple quote
# that opens or closes a longer one, or one character.
_CODE_TOKEN = re.compile(r"\\.|[\w.$]+|(\"{3}|'{3})((?:(?!\1)[^\\\n]|\\.)*)\1|\"{3}|'{3}"
                         r"|(['\"`])((?:(?!\3)[^\\\n]|\\.)*)\3|\n|\S")
_KEYWORDS = {"in", "not", "and", "or", "if", "elif", "while", "for", "return", "assert", "await", "typeof"}
_PATH_CALLS = {"expanduser", "expandvars", "join", "abspath", "realpath", "normpath", "resolve", "Path", "PurePath", "str",
               "fspath", "String"}  # they only build a path; the call around them, or what follows, says what it is for
_MENTION_CALLS = {"print", "log", "info", "warn", "error", "write", "writelines", "write_text", "replace", "replaceAll",
                  "includes", "indexOf", "count", "index", "find",
                  "split", "sub", "search", "match", "exists", "isfile", "existsSync", "basename", "dirname"}
_WRITE_DATA_CALLS = {"writeFile", "writeFileSync", "appendFile", "appendFileSync"}  # data comes after the path
_COLLECT_CALLS = {"append", "add", "extend", "push", "insert", "set", "list", "tuple", "Set",
                  "startswith", "endswith", "startsWith", "endsWith"}  # these pick a file that `open(f)` may read next
_PATH_READS = {"read_text", "read_bytes", "open"}
_PATH_CHECKS = {"exists", "is_file", "is_dir", "name", "stem", "suffix", "parent"}
_AFTER_PATH = re.compile(r"[\s)]{0,8}\.(\w+)")
# A read whose file is a variable or an expression: with one of these, a secret path stored anywhere may be what is read.
_INDIRECT_READ = re.compile(
    r"\b(open|fopen|readFile|readFileSync|createReadStream|load_dotenv|dotenv_values|copy|copy2|copyfile|copyFileSync|run|Popen|"
    r"system|check_output|check_call|call|exec|execSync|execFileSync|spawn|spawnSync|load|loads|safe_load)\s*\(\s*(?!['\"`\s)])"
    r"|[\w\])]\.read_(text|bytes)\(|[\w\])]\.open\(\s*(\)|['\"][rwabt+]{1,3}['\"])")  # p.read_text(), p.open(), p.open('r')
_LITERAL = re.compile(r"(?<=['\"`])[^'\"`\s]+(?=['\"`])")


def _names_secret(literal: str) -> bool:
    return bool(re.search(r"[./]|^id_", literal)) and not re.search(r"\s|^\w[\w-]*=", literal) and _read_path(literal)


def code_reads_secret(code: str) -> bool:
    """Whether Python or JavaScript text reads a secret file, judged by what is done with each secret path in it.
    Printed, written as data, compared or checked for existence: a mention. Passed to any other call: a read.
    Only stored (a variable, a list): a read when the code also opens something it names indirectly.
    One pass over the tokens, so it is linear."""
    use = _secret_use(code)
    return use == "read" or use == "stored" and _INDIRECT_READ.search(code) is not None


def _secret_use(code: str, depth: int = 0) -> str:
    """The strongest use of a secret path in `code`: 'read', 'stored', or '' when it is at most mentioned."""
    calls = []  # the open calls, each [name, line, past its first argument, mentions a secret path in this argument]
    line, word, word_end, stored, in_text = 0, "", -1, False, False  # in_text: inside a triple quote of many lines
    archives = re.search(r"zipfile|tarfile", code, re.I) is not None
    for m in _CODE_TOKEN.finditer(code):
        tok, body = m.group(0), m.group(2) if m.group(1) else m.group(4)
        if tok == "\n":
            line += 1
        elif tok in ('"""', "'''"):
            in_text = not in_text
        elif tok == "(":
            called = word if code[word_end:m.start()].strip() == "" and word_end >= 0 else ""
            if called[:1] == "." and called[1:] in _PATH_READS and any(c[3] for c in calls[-8:]):
                return "read"  # print((HOME / '.env').read_text()): the mention was the start of a read
            calls.append(["" if called in _KEYWORDS else called, line, False, False])
        elif tok == ")":
            if calls:
                calls.pop()
        elif tok == ",":
            if calls:
                calls[-1][2:] = True, False
        elif body is None:
            word, word_end = tok, m.end()
            continue
        elif _names_secret(body):
            use = _path_use(calls, line, code, m.end(), archives)
            if use == "read":
                return "read"
            stored = stored or use == "stored"
        elif depth < 3 and (m.group(1) and in_text or tok[0] == "`" and "${" in body or
                            word_end == m.start() and re.fullmatch(r"[rR]?[fF][rR]?", word) and "{" in body):
            inner = body.replace("{{", "").replace("}}", "")  # f"{open('.env').read()}": the braces hold code
            if inner.count("{") > inner.count("}"):  # f'{open('.env')}' (Python 3.12): this token ends too early
                if any(map(_names_secret, _LITERAL.findall(code))):
                    return "read"
                depth = 3
            use = _secret_use(body, depth + 1)
            if use == "read":
                return "read"
            stored = stored or use == "stored"
        word_end = -1
    return "stored" if stored else ""


def _path_use(calls, line: int, code: str, end: int, archives: bool) -> str:
    """'read', 'mention' or 'stored', for a path literal that ends at `end` inside these open calls."""
    for call in reversed(calls[-8:]):
        name, opened, later_argument, _ = call
        last = name.rsplit(".", 1)[-1]
        if last in ("Path", "PurePath") and (after := _AFTER_PATH.match(code, end)):
            return "mention" if after.group(1) in _PATH_CHECKS else "read"
        if not last or last in _PATH_CALLS:
            continue
        if last in _COLLECT_CALLS:
            return "read" if last == "add" and archives else "stored"
        if opened == line and (last in _MENTION_CALLS or last in _WRITE_DATA_CALLS and later_argument):
            if name in ("os.replace", "shutil.replace") or last == "write" and archives:
                return "read"  # it moves the file, or packs it
            call[3] = True
            return "mention"
        return "read"
    return "stored"


_ANSI_C = re.compile(r"\$'((?:[^'\\]|\\.)*)'", re.S)
_ANSI_C_ESC = re.compile(r"\\(x[0-9a-fA-F]{1,2}|u[0-9a-fA-F]{1,4}|U[0-9a-fA-F]{1,8}|[0-7]{1,3}|c\\\\|c.|.)", re.S)
_ANSI_C_ESC_ZSH = re.compile(r"\\(x[0-9a-fA-F]{1,2}|u[0-9a-fA-F]{1,4}|U[0-9a-fA-F]{1,8}|[0-7]{1,3}|.)", re.S)  # `\c` is `c`
_ANSI_C_CHAR = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "f": "\f", "v": "\v", "e": "\x1b", "E": "\x1b"}


def _ansi_c(cmd: str, zsh: bool = False) -> str:
    """`cmd` with each `$'...'` (ANSI-C quoting) written as the plain quoted word it spells: `$'\\x72m'` is
    `rm`. Callers judge this reading IN ADDITION to the original, so a misread quote can only add a finding.
    As in bash, `\\cX` is control-X (`\\c?` is DEL, `\\c\\\\` takes both backslashes, a final `\\c` stays as
    written); zsh reads `\\cX` as `cX` (with zsh=True). A NUL ends the word: `$'.env\\c@'` names `.env`."""
    def char(m):
        e = m.group(1)
        if e[0] in "xuU":  # with no hex digit bash keeps `\x` as written
            return chr(min(int(e[1:], 16), 0x10FFFF)) if len(e) > 1 else "\\" + e
        if e[0] == "c" and not zsh:
            if len(e) == 1:
                return "\\c"
            return "\x7f" if e[1] == "?" else chr(ord(e[1].upper()[:1] or e[1]) & 31)
        return chr(int(e, 8)) if e[0] in "01234567" else _ANSI_C_CHAR.get(e, e)
    esc = _ANSI_C_ESC_ZSH if zsh else _ANSI_C_ESC
    return _ANSI_C.sub(lambda m: _shlex.quote(esc.sub(char, m.group(1)).split("\0", 1)[0]), cmd)


def _readings(cmd: str):
    """The command as written, then as bash and as zsh spell its `$'...'` words (each distinct one once)."""
    out = [cmd]
    for zsh in (False, True):
        alt = _ansi_c(cmd, zsh)
        if alt not in out:
            out.append(alt)
    return out


_VAR = re.compile(r"\$\{?(\w+)\}?")
_PATH_MAX = 4096


def _expand(text: str, env: dict, fallback=None) -> str:
    """`text` with each `$VAR`/`${VAR}` found in `env` (then in `fallback`) replaced. When the result would be
    longer than any real path (PATH_MAX) `text` stays as written: `a=$a$a` repeated doubles the value, and
    the guard must answer before the hook times out (a crash or MemoryError would fail open)."""
    found = [(m, env.get(m.group(1), fallback.get(m.group(1)) if fallback is not None else None))
             for m in _VAR.finditer(text)]
    if sum(len(v) - len(m.group(0)) for m, v in found if v is not None) + len(text) > _PATH_MAX:
        return text
    return _VAR.sub(lambda m: env.get(m.group(1), fallback.get(m.group(1), m.group(0)) if fallback is not None
                                      else m.group(0)), text)


def _assignments(cmd: str) -> dict:
    env = {}
    for m in re.finditer(r"(?:^|[\s;&|(])([A-Za-z_]\w*)=(\"[^\"]*\"|'[^']*'|[^\s;&|)]+)", cmd):
        env[m.group(1)] = _expand(m.group(2).strip("'\""), env)
    return env


# R05 scans the RAW text, on purpose: a delete wrapped in a heredoc fed to a shell, `xargs -0`, `timeout 5`,
# `bash -c "..."`, or a word with `#` inside must still be seen. Erring toward a false positive (an `echo`
# that mentions rm -rf) is the safe side for a delete guard.
_RM_SEGMENT = re.compile(r"[;|&()\n`]+")


def _rm_operands(toks):
    """Operands of the first recursive+forced `rm` in one token list, or None. Flags count only before `--`.
    Comments are already gone (the tokenizers drop them), so a token like a quoted `"#x"` is an operand."""
    for i, t in enumerate(toks):
        if _os.path.basename(t) != "rm":
            continue
        short, longs, operands, opts = "", set(), [], True
        for x in toks[i + 1:]:
            if opts and x == "--":
                opts = False
            elif opts and x.startswith("--"):
                longs.add(x)
            elif opts and x.startswith("-") and len(x) > 1:
                short += x[1:]
            else:
                operands.append(x)
        if ("r" in short.lower() or "--recursive" in longs) and ("f" in short or "--force" in longs):
            return operands
        return None
    return None


def _uncomment(seg: str) -> str:
    """`seg` without its shell comment: a `#` that starts a word, outside quotes and not escaped.
    A `#` inside a word (`/tmp/a#b`, `/tmp/a\\ #b`) or inside quotes (`"#x"`) is literal."""
    quote, i, word_start = None, 0, True
    while i < len(seg):
        c = seg[i]
        if c == "\\" and quote != "'":
            i += 2  # the next character is literal, even an escaped space
            word_start = False
            continue
        if quote:
            quote = None if c == quote else quote
        elif c in "'\"":
            quote = c
        elif c == "#" and word_start:
            return seg[:i]
        word_start = quote is None and c in " \t\r"
        i += 1
    return seg


def _split_quoted(seg: str):
    seg = _uncomment(seg)
    try:
        return _shlex.split(seg)  # quotes kept as one word; the comment is already cut
    except ValueError:
        return [t.strip("'\"") for t in seg.split()]  # a segment cut inside quotes


def rm_recursive_force_targets(cmd: str):
    """Operand lists of every `rm` that is both recursive and forced, whatever the flag spelling
    (-rf, -fr, -r -f, -R -f, --recursive --force). Two readings, both kept: the raw text split at shell
    operators (sees heredoc bodies, `xargs -0`, `timeout 5`), and the parsed simple commands (keeps a quoted
    operand with `(` or `;` whole). An operand list from either reading is judged."""
    out = []
    for text in _readings(cmd):  # `$'rm' -rf /` is an rm too
        for seg in _RM_SEGMENT.split(text):
            ops = _rm_operands(_split_quoted(seg))
            if ops is not None:
                out.append(ops)
        for w in simple_commands(text):
            ops = _rm_operands(w)
            if ops is not None:
                out.append(ops)
    return out


# Targets that mean "everything": / , ~ , $HOME and wildcards over them. A path INSIDE home is scoped (asks).
_ROOT_TARGETS = {"/", "/*", "~", "~/*", "$home", "$home/*", "${home}", "${home}/*", "*"}


def is_root_target(arg: str) -> bool:
    """`/`, `///`, `/./`, `~/./*`, `$HOME/.//` all name the root they look like; `.` alone is the current dir."""
    s = arg.lower()
    parts = [p for p in s.split("/") if p not in ("", ".")]
    if not parts:
        return s.startswith("/")
    return ("/" if s.startswith("/") else "") + "/".join(parts) in _ROOT_TARGETS


def deletes_outside_temp(cmd: str) -> bool:
    """rm -rf whose targets are not all in temp/scratchpad/Trash (variables set in the same command are resolved).
    A call with no static operand (`xargs rm -rf`) takes its targets from input, so it can't be proven temp."""
    env = _assignments(cmd)
    tmp = _os.environ.get("TMPDIR", "")
    for operands in rm_recursive_force_targets(cmd):
        if not operands:
            return True
        for a in operands:
            p = _expand(a, env, _os.environ)
            p = _os.path.expanduser(p)
            if "$" in p:
                return True  # unknown variable: can't prove it is temp
            p = _os.path.abspath(p).lower() + "/"
            if not (p.startswith(_TEMP) or (tmp and p.startswith(tmp.lower())) or "/.trash/" in p or "/scratchpad/" in p):
                return True
    return False
# --- end R05/R06 v2


# --- S3: judge the command a word names, not one spelling of it (`/usr/bin/sudo`, `"sudo"`, `git  push -uf`).
_GIT_VALUE_OPTS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env"}


def _reading_segments(text: str):
    """Words of each simple command in one reading, as written (prefix words kept)."""
    cur = []
    for t in _words(text) + [";"]:
        if t and set(t) <= _SEP:
            if cur:
                yield cur
            cur = []
        else:
            cur.append(t)


def _segments(cmd: str):
    """Words of each simple command as written (prefix words kept), in the command and in its ANSI-C reading."""
    for text in _readings(cmd):
        yield from _reading_segments(text)


def _name(tok: str) -> str:
    return _os.path.basename(tok.strip("'\""))


# Prefix words that run their arguments as a command; `command -v` and `builtin -v` only look it up.
_WRAPPERS = {"env", "command", "builtin", "nohup", "time", "exec", "xargs", "nice", "caffeinate", "timeout",
             "stdbuf", "setsid", "ionice", "chrt", "flock", "unbuffer", "doas", "pkexec", "taskset", "numactl",
             "chroot", "runuser", "unshare", "nsenter", "firejail", "systemd-run", "strace", "ltrace", "valgrind",
             "torsocks", "proxychains", "proxychains4", "arch", "sandbox-exec", "watch", "parallel"}
# `find` runs the word after these as a command.
_EXEC_FLAGS = {"-exec", "-execdir", "-ok", "-okdir"}


def _runs_sudo_from(w, start: int) -> bool:
    """True when the command that starts at w[start] runs sudo: as its program, behind a prefix, or anywhere
    after a wrapper. `command -v` and `builtin -v` only look it up."""
    wrapped = False
    for i in range(start, len(w)):
        t = w[i]
        if _name(t) == "sudo":
            return True
        if wrapped:
            continue
        if _name(t) in ("command", "builtin") and w[i + 1:i + 2] in (["-v"], ["-V"]):
            return False
        wrapped = _name(t) in _WRAPPERS
        if not (wrapped or re.match(r"^\w+=", t) or t in _PREFIX):
            return False
    return False


def runs_sudo(cmd: str) -> bool:
    """True when a simple command runs sudo, by any path: as its program, behind a prefix (`env A=1 sudo`),
    anywhere after a wrapper that runs its arguments (`nice -n 5 /usr/bin/sudo`, `flock /tmp/l sudo`), as
    the command after `find -exec`, or after a backtick. Named as an operand (`file /usr/bin/sudo`) it does
    not run."""
    for w in _segments(cmd):
        if any(_name(part) == "sudo" for t in w for part in t.split("`")[1:]):
            return True
        starts = [0] + [i + 1 for i, t in enumerate(w) if t in _EXEC_FLAGS]
        if any(_runs_sudo_from(w, start) for start in starts):
            return True
    return False


def force_pushes(cmd: str) -> bool:
    """True when a `git ... push` carries a force flag in any spelling: `--force*`, a short cluster with `f`
    (`-f`, `-uf`, `-fu`), or a `+refspec`."""
    for text in _readings(cmd):
        for w in simple_commands(text):
            if _name(w[0]) != "git":
                continue
            i = 1
            while i < len(w) and w[i].startswith("-"):
                i += 2 if w[i] in _GIT_VALUE_OPTS else 1
            if i >= len(w) or w[i] != "push":
                continue
            for a in w[i + 1:]:
                if a.startswith("--force") or re.fullmatch(r"-[A-Za-z]*f[A-Za-z]*", a) or (a.startswith("+") and len(a) > 1):
                    return True
    return False


# --- R09: running a project's build.sh, which may replace an installed app.
_BUILD_SCRIPT = "build.sh"
_NOT_A_PROGRAM = re.compile(r"-.*|\w+=.*|\d+(\.\d+)?[smhd]?", re.S)  # after a wrapper: a flag, A=1, the 5 of `nice -n 5`


# Options of those wrappers whose value is the next word (`timeout -s KILL 600 ./build.sh`).
_WRAPPER_VALUE_OPTS = {"timeout": {"-s", "-k", "--signal", "--kill-after"}, "env": {"-u", "-C", "--unset", "--chdir"},
                       "exec": {"-a"}, "nice": {"-n", "--adjustment"}, "caffeinate": {"-t", "-w"},
                       "xargs": {"-I", "-J", "-n", "-L", "-P", "-s", "-E", "-d", "-a", "-R"}}


def _shell_script(args) -> str:
    """The script a shell runs with these arguments (`-x build.sh`, `-o pipefail build.sh`, `-c ./build.sh`,
    `< build.sh`), or "" when `-n` only checks its syntax."""
    skip = False
    for a in args:
        if skip or a in ("--", "<"):
            skip = False
        elif re.fullmatch(r"[-+][A-Za-z]+", a):
            if "n" in a and a[0] == "-":
                return ""
            skip = a[-1] in "oO"  # `-o pipefail`: the next word is its value
        elif not a.startswith("--"):
            return a
    return ""


def _runs_build_from(w, start: int):
    """(runs, last word read) for the command that starts at w[start]: whether it runs build.sh as its
    program, through a shell or `source`, alone or behind a prefix or a wrapper."""
    wrapped = skip = False
    value_opts = ()
    for i in range(start, len(w)):
        t, name = w[i], _name(w[i])
        if skip or t in value_opts:
            skip = not skip  # the option, then its value
            continue
        if re.match(r"^\w+=", t) or wrapped and _NOT_A_PROGRAM.fullmatch(t):
            continue  # `S=./build.sh` and `--chdir=./build.sh` name the file
        if name == _BUILD_SCRIPT and not t.endswith("/"):
            return True, i
        if name in _SHELLS - {"su"}:
            return _name(_shell_script(w[i + 1:])) == _BUILD_SCRIPT, i
        if t in ("source", "."):
            return _name("".join(w[i + 1:i + 2])) == _BUILD_SCRIPT, i
        if name in ("command", "builtin") and w[i + 1:i + 2] in (["-v"], ["-V"]):
            return False, i
        if not (name in _WRAPPERS or name == "eval" or t in _PREFIX):
            return False, i
        wrapped, value_opts = True, _WRAPPER_VALUE_OPTS.get(name, ())
    return False, len(w)


def _pipes_build_script(text: str) -> bool:
    """`cat build.sh | bash`: a shell with no script of its own runs what `cat` prints."""
    before, cur, sep = [], [], ""
    for t in _words(text) + [";"]:
        if not (t and set(t) <= _SEP):
            cur.append(t)
            continue
        if cur and before and sep[0] == "|" and sep[:2] != "||" and _name(cur[0]) in _SHELLS - {"su"} \
                and _name(before[0]) == "cat" and any(_name(a) == _BUILD_SCRIPT for a in before[1:]):
            args = cur[1:]
            if "-s" in args or _shell_script(args + ["stdin"]) == "stdin":  # no script named, and not `-n`
                return True
        before, cur, sep = cur, [], t
    return False


def _backticked(text: str):
    """Each command between backticks that the shell runs: not in single quotes, not escaped."""
    single = double = False
    start = None
    for m in re.finditer(r"""\\.|['"`]""", text, re.S):
        t = m.group(0)
        if single:
            single = not t.endswith("'")  # a backslash is plain text here, so `\'` closes too
        elif t == "'":
            single = not double
        elif t == '"':
            double = not double
        elif t == "`":
            if start is not None:
                yield text[start:m.start()]
            start = m.end() if start is None else None


def runs_build_script(cmd: str, nested: bool = False) -> bool:
    """True when a simple command runs a file named build.sh, by any path. Naming it (`cat build.sh`,
    `git add build.sh`, a commit message) does not run it."""
    if any(_pipes_build_script(text) for text in _readings(cmd)):
        return True
    for w in _segments(cmd):
        read = -1
        for start in [0] + [i + 1 for i, t in enumerate(w) if t in _EXEC_FLAGS]:
            if start > read:  # an earlier start already read past it: keeps a long run of `-exec` linear
                runs, read = _runs_build_from(w, start)
                if runs:
                    return True
        if not nested and any(runs_build_script(part, True) for t in w for part in t.split("$(")[1:]):
            return True  # `out="$(./build.sh)"`
    return not nested and any(runs_build_script(part, True) for text in _readings(cmd)
                              for part in _backticked(_drop_heredocs(text, "<<TEXT ")))


# --- S9: the guard's own wiring, and files a shell command writes.
_WIRING_FILES = {"guardrails.py", "verify_gate.py", "devmode_phase_gate.py", "codex_hooks.py"}
_WIRING_DIRS = ("/.claude/hooks/", "/.codex/hooks/", "/.devmode/cache/gates/")
_WIRING_ENDS = ("/.claude/settings.json", "/.claude/settings.local.json", "/.codex/config.toml", "/.codex/hooks.json")


def _norm(arg: str) -> str:
    """`arg` as an absolute-looking lower-case path: `a/../.claude/x` is `/.claude/x`."""
    return _os.path.normpath("/" + arg.strip("'\"").replace("\\", "/").lower())


def wiring_path(arg: str) -> bool:
    """The guard's own wiring: host settings that list the hooks, the hook folders, the gate scripts, and
    the state the Stop gates saved (how far they read a transcript; a forged one could hide an action).
    Editing them is legitimate, so it asks rather than denies; a silent edit could switch the guard off."""
    if not arg.strip("'\""):
        return False
    p = _norm(arg)
    dirs = _WIRING_DIRS
    if _os.environ.get("DEVMODE_HOME"):  # the gates keep their state under it when it is set
        dirs += (_norm(_os.path.join(_os.environ["DEVMODE_HOME"], "cache", "gates")) + "/",)
    return p.endswith(_WIRING_ENDS) or any(part in p + "/" for part in dirs) \
        or p.rsplit("/", 1)[-1] in _WIRING_FILES


def _drop_heredoc_bodies(text: str) -> str:
    """`text` without heredoc bodies and their `<<WORD`, keeping the rest of each opening line
    (`cat <<EOF > out` still writes `out`)."""
    out, last = [], 0
    for start, end in _heredocs(text):
        nl = text.find("\n", start)
        out += [text[last:start], _HEREDOC_OPEN.sub(" ", text[start:nl + 1], count=1)]
        last = end
    return "".join(out) + text[last:]


def _is_redirect(tok: str) -> bool:
    return bool(tok) and set(tok) <= set(">&|") and ">" in tok  # >, >>, >|, &>, &>>, >&


def _segment_writes(w):
    """(kind, path) for each file one simple command writes, as written."""
    out = []
    for i, t in enumerate(w[:-1]):
        if _is_redirect(t) and not (t.endswith("&") and re.fullmatch(r"\d+|-", w[i + 1])):
            out.append(("redirect", w[i + 1]))
    j = 0
    while j < len(w) and (re.match(r"^\w+=", w[j]) or w[j] in _PREFIX):
        j += 1
    if j >= len(w):
        return out
    exe, args = _name(w[j]), w[j + 1:]
    cut = next((i for i, a in enumerate(args) if a and set(a) <= set("<>&|")), len(args))
    args = args[:cut - 1] if cut < len(args) and cut and args[cut - 1].isdigit() else args[:cut]
    ops = [a for a in args if not a.startswith("-")]
    if exe == "tee":
        out += [("redirect", a) for a in ops]
    elif exe == "sed" and any(a.startswith("--in-place") or re.match(r"-[A-Za-z]*i", a) for a in args):
        out += [("file", a) for a in ops]
    elif exe in ("cp", "mv", "ln", "install", "rsync"):
        tdir = next((a.split("=", 1)[1] for a in args if a.startswith("--target-directory=")), None)
        if "-t" in args and args.index("-t") + 1 < len(args):
            tdir = args[args.index("-t") + 1]
            ops = [a for a in ops if a != tdir]
        dest, srcs = (tdir, ops) if tdir else (ops[-1], ops[:-1]) if len(ops) > 1 else (None, [])
        if dest is None:
            return out
        out.append(("file", dest))
        out += [("file", dest.rstrip("/") + "/" + _os.path.basename(src.rstrip("/"))) for src in srcs]
        if exe == "mv":
            out += [("remove", src) for src in srcs]
    elif exe in ("rm", "unlink", "shred"):
        out += [("remove", a) for a in ops]
    elif exe == "truncate":
        out += [("file", a) for a in ops]
    elif exe == "dd":
        out += [("file", a[3:]) for a in args if a.startswith("of=")]
    return out


def _cd_target(w):
    """Where `cd X` / `pushd X` goes: X, "~" for a bare `cd`, "" for `cd -`; None when `w` is not a cd."""
    j = 0
    while j < len(w) and (re.match(r"^\w+=", w[j]) or w[j] in _PREFIX):
        j += 1
    if j >= len(w) or _name(w[j]) not in ("cd", "pushd"):
        return None
    ops = [a for a in w[j + 1:] if not a.startswith("-") or a == "-"]
    return "~" if not ops else "" if ops[0] == "-" else ops[0]


def bash_writes(cmd: str):
    """(kind, path) for each file a shell command writes: "redirect" for `>`, `>>`, `&>` and `tee`; "file" for
    `cp`/`mv`/`ln`/`install`/`rsync` destinations, `sed -i`, `dd of=` and `truncate`; "remove" for `rm`,
    `unlink` and what `mv` takes away. A path that is only read is not listed. Next to each path as written,
    the same path with `$VAR`/`${VAR}` set in this command resolved, and a relative one read from the last
    `cd X` (or `pushd X`) before it, so `cd .claude && echo > settings.json` names `.claude/settings.json`
    (a target with an unknown variable stays as written: `cd "$R/.claude"` names `$R/.claude/settings.json`)."""
    text = _drop_heredoc_bodies(cmd)
    out, seen = [], set()
    env = None

    def add(kind, path, cwd=""):
        nonlocal env
        paths = [path]
        if "$" in path:
            env = _assignments(text) if env is None else env
            paths.append(_expand(path, env))
        if cwd:
            paths += [_os.path.normpath(cwd + "/" + p) for p in paths if not p.startswith(("/", "~", "$"))]
        for p in paths:
            if (kind, p) not in seen:
                seen.add((kind, p))
                out.append((kind, p))

    try:
        lx = _shlex.shlex(text, posix=True, punctuation_chars="();<>|&\n")  # the lexer _words uses
        lx.whitespace, lx.whitespace_split = " \t\r", True
        list(lx)
    except ValueError:  # the word reader falls back to a rough split; read `x>.env` from the raw text too
        for m in re.finditer(r">\|?[ \t]*['\"]?([^\s;&|()<>'\"`]+)", text):
            add("redirect", m.group(1))
    for reading in _readings(text):
        cwd = ""
        for w in _reading_segments(reading):
            for kind, path in _segment_writes(w):
                add(kind, path, cwd)
            target = _cd_target(w)
            if target is not None:
                if "$" in target:
                    env = _assignments(text) if env is None else env
                    target = _expand(target, env)
                if not target:
                    cwd = ""  # `cd -`: the place is unknown
                elif "$" in target or target.startswith(("/", "~")) or not cwd:
                    cwd = target  # an unknown `$X/.claude` keeps its text, so the visible suffix still counts
                    cwd = target
                else:
                    cwd = _os.path.normpath(cwd + "/" + target)
                if len(cwd) > 4096:
                    cwd = ""  # longer than any real path (PATH_MAX); keeps each join cheap
    return out


def _unwires(kind: str, path: str) -> bool:
    return wiring_path(path) or (kind == "remove" and _norm(path).rsplit("/", 1)[-1] in (".claude", ".codex"))


def evaluate(tool_name: str, tool_input: dict) -> Tuple[str, str]:
    """Pure core: return (decision, reason). decision in {allow, ask, deny}. First match wins."""
    if tool_name == "Bash":
        cmd = str(tool_input.get("command") or "")
        low = cmd.lower()
        if re.search(r"(^|[\s;&|(`])sudo\s", cmd) or runs_sudo(cmd):
            return "deny", "R01: refuse sudo / privilege escalation"
        if ("git push" in low and re.search(r"(--force(\b|=)|\s-f\b|\s\+\w)", cmd)) or force_pushes(cmd):
            return "deny", "R02: refuse force-push (rewrites shared history)"
        if "--no-verify" in low or "--no-gpg-sign" in low:
            return "deny", "R03: refuse --no-verify / hook bypass"
        writes = bash_writes(cmd)
        for kind, path in writes:
            if kind == "redirect" and secret_path(path):
                return "deny", f"R07: refuse write to protected/secret path ({path.lower()})"
        targets = rm_recursive_force_targets(cmd)
        if any(is_root_target(t) for ts in targets for t in ts):
            return "deny", "R05: refuse rm -rf on / ~ or wildcard root"
        if re.search(r"git\s+reset\s+--hard", low) or re.search(r"git\s+clean\s+-\w*f", low) \
           or re.search(r"git\s+(checkout|restore)\s+--?\s*\.", low):
            return "ask", "R04: destructive git op; confirm before running"
        if targets and deletes_outside_temp(cmd):
            return "ask", "R05: recursive force delete outside temp; confirm the scope"
        if any(reads_secret(text) for text in _readings(cmd)):
            return "ask", "R06: reading a possible secret file; confirm"
        if any(_unwires(kind, path) for kind, path in writes):
            return "ask", "R08: changes the guard's own wiring (hook settings, gate scripts or gate state); confirm"
        if any(secret_path(path) or "/.ssh/" in _norm(path) for _, path in writes):
            return "ask", "R07: writes a possible secret file from the shell; confirm"
        if runs_build_script(cmd):
            return "ask", "R09: runs the project's build.sh, which may replace an installed app; confirm"
        return "allow", ""
    if tool_name in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        path = str(tool_input.get("file_path") or tool_input.get("path") or "").lower()
        if ".git/" in path or "/.ssh/" in "/" + path or secret_path(path):
            return "deny", f"R07: refuse write to protected/secret path ({path})"
        if wiring_path(path):
            return "ask", "R08: changes the guard's own wiring (hook settings, gate scripts or gate state); confirm"
        return "allow", ""
    return "allow", ""


def main() -> int:
    try:
        data = json.load(sys.stdin)
    except Exception:
        return 0  # fail-open: never block on a parse error
    try:
        decision, reason = evaluate(str(data.get("tool_name") or ""), data.get("tool_input") or {})
    except Exception:
        return 0  # fail-open: never block on a guard bug
    if decision == "allow":
        return 0
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": decision,
        "permissionDecisionReason": f"devmode guardrail: {reason}",
    }}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
