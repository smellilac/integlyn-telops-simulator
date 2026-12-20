#!/usr/bin/env python3
"""PreToolUse guard for the Integlyn TelOps Simulator.

Used by the Codex PreToolUse adapter.

Decisions:
  deny -> exit 2, reason on stderr (shown to the agent; the call is blocked).
  ask  -> exit 0 with a PreToolUse JSON `permissionDecision: "ask"` so a human
          confirms with the reason in front of them.
  none -> exit 0 (normal permission flow continues).

Bash rules
  deny: git reset --hard; rm -r -f (also via xargs / find -exec); git clean -f;
        discarding all changes (git checkout/restore .); force/mirror/delete
        pushes; pushes or ref updates to main/master; --no-verify or
        core.hooksPath overrides; gh pr merge / gh repo delete; deployment and
        publishing (docker push, dotnet nuget push, kubectl/helm/terraform
        mutations); dotnet ef database drop; dropdb / DROP DATABASE|SCHEMA;
        commands that print secrets (gh auth token, dotnet user-secrets list,
        bare env/printenv, reading .env/key/credential files and directories);
        git commit when the staged change adds a high-confidence secret.
  ask:  dotnet ef database update / migrations remove; DROP TABLE / TRUNCATE /
        DELETE FROM via psql; docker compose down -v; git branch -D; checkout
        -f / switch --discard-changes / stash drop|clear; find -delete;
        git commit when a staged EF Core migration is destructive in Up().

Shell file writes (redirection, tee, sed -i / perl -i, dd of=, cp/mv/install/
ln/rsync/scp destinations, touch/mkdir/rm/rmdir/truncate/unlink), with `cd` /
`pushd` tracked across the command:
  deny: content that looks like a high-confidence secret (heredoc bodies
        included) written into a project file git does not ignore; content
        written into bin/, obj/ or *.g.cs.
  ask:  writes outside the project (temp/scratch dirs and /dev/* excepted); *.verified.* snapshots, .proto
        files and EF Core migration files changed through the shell.
Branch creation in this repository (checkout -b/-B, switch -c/-C, worktree
add [-b/-B], branch [-c/-C], update-ref refs/heads/<new>, fetch into a new
local branch, --orphan; options parsed like git's; in the directory reached by
cd/pushd/-C; SIM-000; any error denies):
  deny: unless sync_main.py --check passes for the canonical checkout in
        .codex/repository.json (on main, clean, main == origin/main == GitHub
        main) and the new branch starts at that commit; checkout/switch to a
        new branch inside the main-only canonical checkout; orphan branches
        and fetches into a new local branch; any of these from another clone
        of this repository or from an unresolvable directory. Repositories
        whose remotes are all other repositories: no effect.
Git writes in another repository (git -C <outside>, cumulative -C, after
`cd`/`pushd` out of the project, --git-dir / --work-tree, GIT_DIR /
GIT_WORK_TREE, `worktree add`/`clone` into an outside path), `git config
--global/--system` and pushes to an explicit URL or path instead of a
configured remote -> ask. Listing forms (branch --show-current, remote -v,
config --get, tag --list, stash list, worktree list) count as reads. Globs
resolve to their literal directory; `find <dir> -exec <writer> {}` is judged
by its start paths. Variable paths (`cd "$X"`) are not resolved. Reading other
repositories (cat, git -C <other> show/log/diff) stays allowed.

All rules also apply inside `bash -c`, `eval`, heredocs fed to a shell,
`find -exec`, `env -S` and behind wrappers with options (sudo -u, doas,
env -i, timeout -s, nice -n, ionice -c, stdbuf -o, xargs -I, command, exec,
nohup, time). Every segment of a compound command is evaluated; a deny always
wins over an ask.

File rules (Edit/Write)
  deny: writes under bin/ or obj/ or to *.g.cs (generated); a literal
        high-confidence secret in a file that git does not ignore.
  ask:  approved snapshots (*.verified.*), .proto contracts (owned by the
        integlyn-telops system repository), edits to existing EF Core migrations
        or model snapshots, destructive operations in a migration's Up();
        writes outside the project (same exceptions as shell writes).

Heuristic, not a sandbox: it catches the ways a well-meaning agent would
plausibly run these commands. It fails open (exit 0) on malformed input so it
never wedges the session; the permission rules in settings.json remain the
first line of defence. TELOPS_GUARD_SCRATCH_DIRS (os.pathsep-separated)
replaces the temp directories allowed outside the project; the hook tests use
it to point at a fixture directory.
"""
import json
import os
import re
import shlex
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from native_tools import executable
import tempfile
import time

PROTECTED_BRANCHES = {"main", "master"}
HOME = os.path.expanduser("~")
ASSIGN_RX = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

# High-confidence secret material. Placeholders such as <secret>, ${VAR},
# changeme or secret references (env:/file:) are deliberately not matched.
SECRET_PATTERNS = [
    (re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----"), "private key"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b|\bgithub_pat_[A-Za-z0-9_]{40,}\b"), "GitHub token"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AWS access key id"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"), "Slack token"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), "JWT / bearer token"),
    # Connection-string style password: the key is immediately followed by the
    # equals sign and preceded by a semicolon, quote or line start. Ordinary C#
    # property assignments (spaces around the operator) therefore do not match.
    (re.compile(r"(?i)(?:^|[;\"'])\s*(?:password|pwd)=(?![;\"'\s]|\$\{|\{|<|\*{3}|changeme|placeholder|your[_-]?)"
                r"[^;\s\"']{4,}"),
     "connection-string password"),
    (re.compile(r"(?i)[\"'](?:client_?secret|api_?key|access_?token|refresh_?token|password|secret)[\"']\s*:\s*"
                r"[\"'](?!\s*[\"']|<|\$\{|\{\{|env:|file:|secretref:|changeme|placeholder)[^\"']{8,}[\"']"),
     "literal secret value in JSON"),
]

# Include new paths so patches cannot create credential files.
SECRET_FILE_RX = re.compile(
    r"(?:^|/)(?:\.env(?:\.(?!example\b|sample\b|template\b)[\w.-]+)?|secrets\.json|[^/]*\.secrets\.json|"
    r"[^/]*\.(?:pfx|p12|pem|key))$"
)
# Credential stores: matched by path alone (file or directory).
CREDENTIAL_PATH_RX = re.compile(
    r"(?:^|/)(?:\.ssh(?:/|$)|\.aws(?:/|$)|\.azure(?:/|$)|\.kube(?:/|$)|\.config/gh(?:/|$)|"
    r"\.docker/config\.json$|\.claude/\.credentials\.json$|\.netrc$|\.pgpass$|\.git-credentials$|"
    r"\.microsoft/usersecrets(?:/|$)|\.nuget/NuGet/NuGet\.Config$|hosts\.yml$|"
    r"id_(?:rsa|dsa|ecdsa|ed25519)(?:_sk)?$)"
)

DESTRUCTIVE_MIGRATION_RX = re.compile(
    r"\.(DropTable|DropColumn|DropSchema|DropIndex|DropForeignKey|DropPrimaryKey|"
    r"RenameTable|RenameColumn|AlterColumn|DeleteData)\s*\(|"
    r"\.Sql\s*\(\s*[@$]*\"+[^\"]*\b(DROP|TRUNCATE|DELETE\s+FROM|ALTER\s+TABLE)\b",
    re.IGNORECASE,
)

READERS = {"cat", "less", "more", "head", "tail", "bat", "type", "nl", "xxd", "od", "strings",
           "base64", "grep", "egrep", "rg", "ag", "awk", "sed", "jq", "yq", "source", ".", "tar",
           "zip", "find", "ls", "tree", "diff", "sort", "uniq", "wc"}
COPIERS = {"cp", "mv", "scp", "rsync", "install"}
SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "pwsh", "powershell"}
SQL_TOOLS = {"psql", "pg_restore"}
SHELL_KEYWORDS = {"then", "do", "else", "elif", "if", "while", "until", "!", "{", "(", "}"}
# Wrapper programs that run their argument as a command, with the options of
# each that take a separate value. Leading options are skipped, so
# `sudo -u x rm -rf y` or `nice -n 5 git push -f` are analysed as the wrapped
# command. (Previously sudo/nice were stripped as bare words, which left
# `-u x rm -rf y` unrecognised.)
WRAPPERS = {
    "sudo": {"-u", "-g", "-C", "-h", "-p", "-r", "-t", "-U", "-D", "--user", "--group"},
    "doas": {"-u", "-C"},
    "env": {"-u", "-C", "-S", "--unset", "--chdir", "--split-string"},
    "command": set(), "builtin": set(), "nohup": set(), "time": set(), "chronic": set(),
    "exec": {"-a"},
    "nice": {"-n", "--adjustment"},
    "ionice": {"-c", "-n", "-p", "--class", "--classdata"},
    "timeout": {"-s", "-k", "--signal", "--kill-after"},
    "stdbuf": {"-i", "-o", "-e", "--input", "--output", "--error"},
    "xargs": {"-a", "-d", "-E", "-I", "-L", "-n", "-P", "-s", "--arg-file", "--delimiter", "--eof",
              "--replace", "--max-lines", "--max-args", "--max-procs", "--max-chars"},
}
DURATION_RX = re.compile(r"^\d+(\.\d+)?[smhd]?$")
EF_VALUE_OPTS = {"-p", "--project", "-s", "--startup-project", "-c", "--context", "--framework",
                 "--configuration", "--runtime", "--msbuildprojectextensionspath", "--connection",
                 "-o", "--output-dir", "--namespace", "--json-file", "--assembly", "--root-namespace",
                 "--language", "--working-dir", "--data-dir", "--project-dir", "--startup-assembly"}
GH_VALUE_OPTS = {"-R", "--repo", "--hostname"}
GIT_VALUE_OPTS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"}

HEREDOC_RX = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n(.*?)\n\s*\2[ \t]*(?=\n|$)", re.S)


# ----------------------------------------------------------------- helpers

def deny(msg):
    print(f"Blocked by .codex/hooks/guard.py: {msg}", file=sys.stderr)
    sys.exit(2)


def ask(msg):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "ask",
        "permissionDecisionReason": f"guard.py: {msg}",
    }}))
    sys.exit(0)


def _git(cwd, *args):
    try:
        r = subprocess.run([executable("git"), "-c", "core.fsmonitor=false", *args], cwd=cwd, capture_output=True, text=True, timeout=20)
        return r.stdout if r.returncode == 0 else ""
    except Exception:
        return ""


def project_root(cwd):
    env_root = os.environ.get("TELOPS_PROJECT_DIR")
    if env_root and os.path.isdir(env_root):
        return os.path.abspath(env_root)
    top = _git(cwd, "rev-parse", "--show-toplevel").strip()
    return top or os.path.abspath(cwd)


def _cmd_name(tok):
    name = os.path.basename(tok)
    if os.name == "nt":
        return re.sub(r"\.(exe|cmd|bat|ps1)$", "", name.lower())
    return name[:-4].lower() if name.lower().endswith(".exe") else name


def _short_flags(args):
    return "".join(a[1:] for a in args if re.match(r"^-[A-Za-z]+$", a))


def _positionals(args, value_opts):
    """Drop options (and the values of options that take one) from an argv tail."""
    out, i = [], 0
    while i < len(args):
        a = args[i]
        if a.startswith("-"):
            i += 2 if (a in value_opts and "=" not in a) else 1
            continue
        out.append(a)
        i += 1
    return out


def find_secret(text):
    for rx, label in SECRET_PATTERNS:
        if rx.search(text or ""):
            return label
    return None


def migration_up_body(text):
    """Return the Up() part of an EF Core migration (Down() routinely drops)."""
    m = re.search(r"\bvoid\s+Up\s*\(", text)
    if not m:
        return text
    rest = text[m.end():]
    d = re.search(r"\bvoid\s+Down\s*\(", rest)
    return rest[:d.start()] if d else rest


def is_migration_path(p):
    return bool(re.search(r"(?:^|/)Migrations/[^/]+\.cs$", p))


# --------------------------------------------------------- command parsing

def expand_heredocs(cmd):
    """Return (command_without_bodies, [sql_body, ...]).

    Bodies fed to a shell are re-inserted as commands; bodies fed to SQL tools
    are returned for SQL checks; all other bodies (commit messages, PR text,
    file contents written with cat) are dropped so prose is not parsed."""
    sql_bodies = []

    def repl(m):
        line_start = cmd.rfind("\n", 0, m.start()) + 1
        prefix = cmd[line_start:m.start()]
        seg = re.split(r"[|&;]+", prefix)[-1]
        toks = _tokens(seg)
        head = toks[0] if toks else ""
        # The body may also reach a shell through a pipe later on the opening
        # line: `cat <<'EOF' | bash`.
        rest_of_line = m.group(0).split("\n", 1)[0]
        piped = [(_tokens(s) or [""])[0] for s in re.split(r"\|", rest_of_line)[1:]]
        if head in SHELLS or any(p in SHELLS for p in piped):
            return " ; " + m.group(3).replace("\n", " ; ") + " ; "
        if head in SQL_TOOLS:
            sql_bodies.append(m.group(3))
        return " "

    return HEREDOC_RX.sub(repl, cmd), sql_bodies


def _segments(cmd):
    cmd = re.sub(r"\\\r?\n", " ", cmd)  # line continuations
    return [s.strip() for s in re.split(r"[|&;\n(){}`]+|\$\(", cmd) if s.strip()]


def _raw_tokens(seg):
    try:
        return shlex.split(seg)
    except ValueError:
        return seg.split()


def _strip_prefix(toks):
    """Drop shell keywords, leading VAR=value assignments and wrapper programs
    with their options; normalise the command name (git.exe -> git)."""
    k = 0
    while k < len(toks):
        t = toks[k]
        if t in SHELL_KEYWORDS or ASSIGN_RX.match(t):
            k += 1
            continue
        name = _cmd_name(t)
        if name not in WRAPPERS:
            break
        j = k + 1
        while j < len(toks) and toks[j].startswith("-") and toks[j] != "-":
            if toks[j] == "--":
                j += 1
                break
            j += 2 if toks[j] in WRAPPERS[name] else 1
        if name == "timeout" and j < len(toks) and DURATION_RX.match(toks[j]):
            j += 1
        if j >= len(toks):
            break  # a bare wrapper (e.g. `env`, `sudo env`) is itself the command
        k = j
    toks = list(toks[k:])
    if toks:
        toks[0] = _cmd_name(toks[0])
    return toks


def _tokens(seg):
    return _strip_prefix(_raw_tokens(seg))


def _env_split_strings(toks):
    """Command lines run by `env -S TEXT` / `env --split-string=TEXT`, which
    wrapper stripping would otherwise discard as an option value."""
    out = []
    # Only an `env` in the leading wrapper chain runs a command (`ls env -S x`
    # or `docker run --env ...` do not).
    chain, k = [], 0
    while k < len(toks):
        t = toks[k]
        if t in SHELL_KEYWORDS or ASSIGN_RX.match(t):
            k += 1
            continue
        name = _cmd_name(t)
        if name not in WRAPPERS:
            break
        chain.append(k)
        k += 1
        while k < len(toks) and toks[k].startswith("-") and toks[k] != "-":
            if name == "env":
                break  # env's own options are parsed below
            k += 2 if toks[k] in WRAPPERS[name] else 1
        if name == "env":
            break
        if name == "timeout" and k < len(toks) and DURATION_RX.match(toks[k]):
            k += 1
    for i, t in enumerate(toks):
        if i not in chain or _cmd_name(t) != "env":
            continue
        j = i + 1
        while j < len(toks):
            u = toks[j]
            if u in ("-S", "--split-string") and j + 1 < len(toks):
                out.append(" ".join(toks[j + 1:]))
                break
            if u.startswith("--split-string="):
                out.append(" ".join([u.split("=", 1)[1]] + toks[j + 1:]))
                break
            if re.match(r"^-S.", u):
                out.append(" ".join([u[2:]] + toks[j + 1:]))
                break
            if u in ("-u", "--unset", "-C", "--chdir"):
                j += 2
                continue
            if not u.startswith("-") and not ASSIGN_RX.match(u):
                break
            j += 1
    return out


def _inside(path, root):
    try:
        real_root = os.path.realpath(root)
        return os.path.normcase(os.path.commonpath([os.path.realpath(path), real_root])) == os.path.normcase(real_root)
    except ValueError:  # different drives
        return False


def _allowed_outside(path):
    """Locations outside the project that tools may write: temp/scratch
    directories."""
    scratch = os.environ.get("TELOPS_GUARD_SCRATCH_DIRS")  # test hook: replaces the temp dirs
    temp = scratch.split(os.pathsep) if scratch is not None else [tempfile.gettempdir(), "/tmp"]
    allowed = [d for d in temp if d]
    return any(_inside(path, a) for a in allowed)


def _git_subcommand(toks):
    """Return (subcommand, rest, global_opts) for a git token list, else None."""
    if not toks or toks[0] != "git":
        return None
    j, glob = 1, []
    while j < len(toks) and toks[j].startswith("-"):
        if toks[j] in GIT_VALUE_OPTS and j + 1 < len(toks):
            glob += toks[j:j + 2]
            j += 2
        else:
            glob.append(toks[j])
            j += 1
    if j < len(toks):
        return toks[j], toks[j + 1:], glob
    return None


def _is_secret_path(tok, cwd):
    t = os.path.expanduser(tok).replace("\\", "/")
    flags = re.IGNORECASE if os.name == "nt" else 0
    if re.search(CREDENTIAL_PATH_RX.pattern, t.rstrip("/"), CREDENTIAL_PATH_RX.flags | flags):
        return True
    return bool(re.search(SECRET_FILE_RX.pattern, t, SECRET_FILE_RX.flags | flags))


# ------------------------------------------------------------- bash rules

def check_push(rest, cwd):
    opts = [a for a in rest if a.startswith("-")]
    pos = _positionals(rest, {"--repo", "--receive-pack", "--exec", "-o", "--push-option"})
    shorts = _short_flags(opts)
    if any(o.startswith("--force") for o in opts) or "f" in shorts:
        return "deny", "force-push rewrites remote history. Never force-push; ask the human."
    if any(o in {"--mirror", "--all", "--delete", "--prune"} for o in opts) or "d" in shorts:
        return "deny", "mirror/all/delete/prune pushes can destroy remote refs. Push one feature branch."
    if "--no-verify" in opts:
        return "deny", "--no-verify bypasses repository hooks."
    refspecs = pos[1:]
    current = _git(cwd, "rev-parse", "--abbrev-ref", "HEAD").strip()
    if not refspecs:
        refspecs = [current or "HEAD"]
    for spec in refspecs:
        if spec.startswith("+"):
            return "deny", f"'{spec}' is a forced refspec. Never force-push."
        src, _, dst = spec.partition(":")
        if ":" in spec and not src:
            return "deny", f"'{spec}' deletes a remote branch."
        target = dst or src
        if target in {"HEAD", "@"}:
            target = current
        target = target.removeprefix("refs/heads/")
        if target in PROTECTED_BRANCHES:
            return "deny", (f"direct push to '{target}'. Changes reach {target} only through a "
                            "reviewed Pull Request from a feature branch.")
    dest = None
    for i, a in enumerate(rest):
        if a.startswith("--repo="):
            dest = a.split("=", 1)[1]
        elif a == "--repo" and i + 1 < len(rest):
            dest = rest[i + 1]
    if dest is None and pos:
        dest = pos[0]
    if dest and _looks_like_repository_location(dest):
        return "ask", (f"git push to an explicit repository location ({dest}) instead of a configured "
                       "remote. Push only this repository's feature branch to its own remote; other "
                       "repositories need coordination.")
    return None


def _looks_like_repository_location(dest):
    """A URL, scp-style address or filesystem path, as opposed to a remote name."""
    return bool(re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", dest) or re.match(r"^[^/\s]+@[^:/\s]+:", dest)
                or os.path.isabs(dest) or re.match(r"^[A-Za-z]:", dest)
                or dest.startswith(("/", "./", "../", "~")) or dest in (".", ".."))


def check_commit(rest, cwd):
    if "--no-verify" in rest or "n" in _short_flags(rest):
        return "deny", "--no-verify bypasses repository hooks and checks."
    if "--amend" in rest:
        upstream = _git(cwd, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}").strip()
        if upstream and not _git(cwd, "log", "--oneline", f"{upstream}..HEAD").strip():
            return "deny", "--amend would rewrite a commit already pushed; create a new commit instead."
    top = _git(cwd, "rev-parse", "--show-toplevel").strip() or cwd
    all_flag = "--all" in rest or "a" in _short_flags(rest)
    base = "HEAD" if all_flag else "--cached"
    diff = _git(top, "diff", base, "--no-color", "--unified=0")
    added = "\n".join(l[1:] for l in diff.splitlines() if l.startswith("+") and not l.startswith("+++"))
    label = find_secret(added)
    if label:
        return "deny", (f"the staged change adds what looks like a {label}. Remove it and use a "
                        "secret reference (protected runtime configuration). If it is a "
                        "false positive, the human can commit manually.")
    for name in _git(top, "diff", base, "--name-only", "--diff-filter=AM").splitlines():
        if is_migration_path(name) and not name.endswith((".Designer.cs", "ModelSnapshot.cs")):
            try:
                with open(os.path.join(top, name), encoding="utf-8", errors="replace") as f:
                    body = migration_up_body(f.read())
            except OSError:
                return "ask", f"could not read staged migration {name} to check it for destructive operations."
            m = DESTRUCTIVE_MIGRATION_RX.search(body)
            if m:
                return "ask", (f"staged migration {name} contains a destructive operation in Up() "
                               f"({m.group(0).strip()}). Preserve existing data; "
                               "confirm the data-preservation plan before committing.")
    return None


def check_git(toks, cwd):
    parsed = _git_subcommand(toks)
    if not parsed:
        return None
    sub, rest, glob = parsed
    if any(re.match(r"(?i)core\.hookspath=", g) for g in glob):
        return "deny", "overriding core.hooksPath bypasses repository hooks."
    if any(re.search(r"credential|token|password", g, re.I) for g in glob):
        return "deny", "passing credentials through git -c is not allowed."
    shorts = _short_flags(rest)
    if sub == "reset" and "--hard" in rest:
        return "deny", "git reset --hard irreversibly destroys uncommitted work. Ask the human."
    if sub == "clean" and ("f" in shorts or "--force" in rest):
        return "deny", "git clean -f permanently deletes untracked files. Ask the human."
    only_index = (sub == "restore" and ("--staged" in rest or "S" in shorts)
                  and "--worktree" not in rest and "W" not in shorts)
    if sub in {"checkout", "restore"} and rest and rest[-1] in {".", ":/", "*"} and not only_index:
        return "deny", f"git {sub} {rest[-1]} discards all local changes. Ask the human."
    if (sub == "checkout" and ("-f" in rest or "--force" in rest)) or \
            (sub == "switch" and ("--discard-changes" in rest or "-f" in rest or "--force" in rest)):
        return "ask", f"git {sub} with force/discard throws away local changes."
    if sub == "stash" and rest[:1] and rest[0] in {"drop", "clear"}:
        return "ask", f"git stash {rest[0]} permanently deletes stashed work."
    if sub == "push":
        return check_push(rest, cwd)
    if sub == "commit":
        return check_commit(rest, cwd)
    if sub == "branch":
        pos = _positionals(rest, set())
        if ("-f" in rest or "--force" in rest or "-M" in rest or "-C" in rest) and \
                any(p.removeprefix("refs/heads/") in PROTECTED_BRANCHES for p in pos):
            return "deny", "force-moving or overwriting a protected branch rewrites its history."
        if "-D" in rest or ("--delete" in rest and "--force" in rest):
            return "ask", "force-deleting a branch can lose unmerged commits."
    if sub == "update-ref" and ("-d" in rest or "--stdin" in rest or
                                any(p.removeprefix("refs/heads/") in PROTECTED_BRANCHES for p in rest)):
        return "deny", "git update-ref can delete or rewrite branches. Ask the human."
    if sub == "credential" or (sub.startswith("credential-")):
        return "deny", "git credential helpers print stored credentials."
    if sub == "config" and any(re.search(r"credential|token|password", a, re.I) for a in rest):
        return "deny", "reading or writing git credential configuration is not allowed."
    return None


# ------------------------------------------------- canonical synchronization gate (SIM-000)

ORPHAN = "<orphan>"
FETCHED = "<fetched>"
# Short options that take a value, per subcommand (git parse-options: `-bNAME`,
# `-b NAME`, and a group such as `-fb NAME` whose last letter takes the value).
_SHORT_VALUE = {"checkout": {"b", "B"}, "switch": {"c", "C"}, "worktree": {"b", "B"}, "branch": set(),
                "update-ref": {"m"}}
_LONG_VALUE = {"checkout": {"--orphan", "--conflict"}, "switch": {"--create", "--force-create", "--orphan",
                                                                  "--conflict"},
               "worktree": {"--orphan", "--reason"}, "branch": {"--set-upstream-to", "--sort", "--format",
                                                                "--contains", "--no-contains", "--merged",
                                                                "--no-merged", "--points-at", "--column"}}
BRANCH_NON_CREATE = {"-d", "-D", "--delete", "-m", "-M", "--move", "-l", "--list", "-a", "--all", "-r",
                     "--remotes", "--show-current", "-v", "-vv", "--verbose", "--contains", "--no-contains",
                     "--merged", "--no-merged", "--points-at", "--set-upstream-to", "-u",
                     "--unset-upstream", "--edit-description", "--sort", "--format", "--column",
                     "--no-column", "-i", "--ignore-case"}


def _gate_effects(prog, toks, git, eff, env, cwd):
    """SIM-000 branch-creation gate for one simple command, judged in
    the directory the command really runs in (after cd/pushd/-C)."""
    if prog in SHELLS or prog == "eval":
        inner = None
        if prog == "eval":
            inner = " ".join(toks[1:])
        else:
            for i, t in enumerate(toks[1:-1], start=1):
                if re.match(r"^-[A-Za-z]*c[A-Za-z]*$", t) or t.lower() == "-command":
                    inner = toks[i + 1]
                    break
        if inner and eff is not None and os.path.abspath(eff) != os.path.abspath(cwd):
            return [bash_decision(inner, eff, 2)]  # segment_decision already used the session cwd
        if inner and eff is None and _MAYBE_CREATE_RX.search(inner):
            return [("deny", "a nested shell creates or switches git branches after an unresolvable "
                             "`cd`; run it from a literal directory.")]
        return []
    if not git:
        return []
    sub, rest, glob = git
    bdir = eff
    for j in range(len(glob) - 1):  # git -C options are cumulative
        if glob[j] == "-C":
            bdir = _resolve(bdir, glob[j + 1])
    if any(re.match(r"(?i)alias\.", g) for g in glob):  # denied in this repository only
        gate = check_branch_creation(sub, ("<alias>", None, "alias"), bdir)
        return [gate] if gate else []
    created = _new_branch(sub, rest)
    if not created and sub not in _GIT_BUILTINS:
        expansion = _git(eff or ".", "config", "--get", f"alias.{sub}").strip() if eff else ""
        if expansion.startswith("!"):
            if _MAYBE_CREATE_RX.search(expansion):
                return [("deny", f"git alias '{sub}' runs a shell command that may create a branch; "
                                 "use the plain git command.")]
        elif expansion:
            words = shlex.split(expansion) + list(rest)
            created = _new_branch(words[0], words[1:]) if words else None
            sub = words[0] if words else sub
    if not created:
        return []
    if ({"--git-dir", "--work-tree"} & {g.split("=", 1)[0] for g in glob}) or \
            ({"GIT_DIR", "GIT_WORK_TREE"} & set(env)):
        return [("deny", f"creating branch '{created[0]}' with GIT_DIR/GIT_WORK_TREE or "
                         "--git-dir/--work-tree bypasses the synchronization gate; run git in the "
                         "worktree directory instead.")]
    gate = check_branch_creation(sub, created, bdir)
    return [gate] if gate else []


_MAYBE_CREATE_RX = re.compile(r"\bgit\b.*\b(checkout|switch|branch|worktree|update-ref|fetch|pull|push)\b")
_GIT_BUILTINS = {"add", "am", "apply", "archive", "bisect", "blame", "branch", "bundle", "cat-file",
                 "checkout", "cherry", "cherry-pick", "clean", "clone", "commit", "config", "describe",
                 "diff", "difftool", "fetch", "format-patch", "fsck", "gc", "grep", "help", "init", "log",
                 "ls-files", "ls-remote", "ls-tree", "merge", "merge-base", "mergetool", "mv", "notes",
                 "prune", "pull", "push", "range-diff", "rebase", "reflog", "remote", "repack", "replace",
                 "reset", "restore", "rev-list", "rev-parse", "revert", "rm", "shortlog", "show",
                 "show-ref", "sparse-checkout", "stash", "status", "submodule", "switch", "symbolic-ref",
                 "tag", "update-index", "update-ref", "version", "whatchanged", "worktree", "credential",
                 "filter-branch", "for-each-ref", "hash-object", "maintenance", "var", "verify-commit"}


def _parse_opts(sub, args):
    """git-style option parsing: ({option: value or True}, positionals)."""
    opts, pos, i = {}, [], 0
    short_v, long_v = _SHORT_VALUE.get(sub, set()), _LONG_VALUE.get(sub, set())
    while i < len(args):
        a = args[i]
        if a == "--":
            if sub not in ("checkout", "switch"):  # after `--` checkout/switch take paths
                pos += args[i + 1:]
            break
        if a.startswith("--"):
            name, eq, val = a.partition("=")
            if eq:
                opts[name] = val
            elif name in long_v:
                opts[name] = args[i + 1] if i + 1 < len(args) else "<unknown>"
                i += 1
            else:
                opts[name] = True
        elif a.startswith("-") and len(a) > 1:
            for k, ch in enumerate(a[1:], start=1):
                if ch in short_v:
                    val = a[k + 1:]
                    if not val and i + 1 < len(args):
                        val = args[i + 1]
                        i += 1
                    opts["-" + ch] = val or "<unknown>"  # e.g. the name comes from xargs/stdin
                    break
                opts["-" + ch] = True
        else:
            pos.append(a)
        i += 1
    return opts, pos


def _new_branch(sub, rest):
    """(new branch name, start point or None, kind) when the git command can
    create a local branch, else None. kind: 'explicit', 'implicit' (worktree
    add <path>, creates basename(path) only if it does not exist), 'copy',
    'ref' (update-ref / fetch into refs/heads, created only if absent)."""
    if sub in ("checkout", "switch"):
        opts, pos = _parse_opts(sub, rest)
        if "--orphan" in opts:
            return str(opts["--orphan"]), ORPHAN, "explicit"
        for flag in (("-b", "-B") if sub == "checkout" else ("-c", "-C", "--create", "--force-create")):
            if isinstance(opts.get(flag), str) and opts[flag]:
                return opts[flag], (pos[0] if pos else None), "explicit"
        return None  # plain checkout/switch, also --track/DWIM of an existing remote branch (resume)
    if sub == "worktree":
        if rest[:1] != ["add"]:
            return None
        opts, pos = _parse_opts(sub, rest[1:])
        if "--orphan" in opts:
            return str(opts["--orphan"]), ORPHAN, "explicit"
        for flag in ("-b", "-B"):
            if isinstance(opts.get(flag), str) and opts[flag]:
                return opts[flag], (pos[1] if len(pos) > 1 else None), "explicit"
        if len(pos) == 1 and not ({"-d", "--detach"} & set(opts)):
            return os.path.basename(pos[0].rstrip("/\\")), None, "implicit"
        return None
    if sub == "branch":
        if {"-c", "-C", "--copy"} & set(rest):
            opts, pos = _parse_opts(sub, [a for a in rest if a not in ("-c", "-C", "--copy")])
            if len(pos) >= 2:
                return pos[1], pos[0], "copy"
            return (pos[0], None, "copy") if pos else None
        if any(a in BRANCH_NON_CREATE or a.split("=", 1)[0] in BRANCH_NON_CREATE for a in rest):
            return None
        opts, pos = _parse_opts(sub, rest)
        if not pos:
            return None
        return pos[0], (pos[1] if len(pos) > 1 else None), "explicit"
    if sub == "update-ref":
        opts, pos = _parse_opts(sub, rest)
        if len(pos) >= 2 and pos[0].startswith("refs/heads/"):
            return pos[0][len("refs/heads/"):], pos[1], "ref"
        return None
    if sub in ("fetch", "pull", "push"):  # a refspec whose destination is a local branch
        pos = [a for a in rest if not a.startswith("-")]
        if sub == "push" and pos[:1] != ["."]:
            return None  # pushes to a remote: the push rules apply
        for spec in pos[1:]:
            dst = spec.lstrip("+").partition(":")[2]
            if dst and not dst.startswith(("refs/remotes/", "refs/tags/")):
                return dst.removeprefix("refs/heads/"), FETCHED, "ref"
        return None
    return None


GATE_BUDGET = 24  # seconds for the whole gate, below the 30 s PreToolUse hook timeout


def _remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0.5:
        raise TimeoutError("the synchronization gate ran out of time")
    return left


def _run_git(cwd, deadline, *args):
    """(returncode, stdout, stderr) within the gate's deadline; raises when it is spent."""
    r = subprocess.run([executable("git"), "-c", "core.fsmonitor=false", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=min(10, _remaining(deadline)))
    return r.returncode, r.stdout.strip(), r.stderr.strip()


def _gate_git(cwd, deadline, *args):
    rc, out, _ = _run_git(cwd, deadline, *args)
    return out if rc == 0 else ""


def _this_repository(sync_main, cfg, cwd, deadline):
    """True if cwd belongs to the canonical repository family or is a clone of
    the configured remote; False for other repositories; raises if unsure."""
    rc, common, _ = _run_git(cwd, deadline, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if rc != 0:
        return False  # not a repository: git itself will refuse the command
    if os.path.isdir(cfg["canonical"]):
        crc, canon, _ = _run_git(cfg["canonical"], deadline, "rev-parse", "--path-format=absolute",
                                 "--git-common-dir")
        if crc == 0 and sync_main.same_path(common, canon):
            return True
    expected = sync_main.remote_identity(cfg["remote_url"])
    rc, urls, err = _run_git(cwd, deadline, "config", "--get-regexp", r"^remote\..*\.url$")
    if rc not in (0, 1):
        raise RuntimeError(f"cannot read the remotes of {cwd}: {err}")
    for line in urls.splitlines():
        key, _, url = line.partition(" ")
        name = key[len("remote."):-len(".url")]
        effective = _gate_git(cwd, deadline, "remote", "get-url", name)
        if expected in (sync_main.remote_identity(url), sync_main.remote_identity(effective)):
            return True
    return False


def check_branch_creation(sub, created, cwd):
    """New branches of this repository start only from the synchronized
    canonical main (sync_main.py), outside the main-only canonical checkout.
    Repositories with another remote are not affected; another clone of this
    repository is refused. Any error denies (fail closed)."""
    name, start, kind = created
    deadline = time.monotonic() + GATE_BUDGET
    if cwd is None:
        return "deny", (f"cannot resolve the directory in which branch '{name}' would be created "
                        "(a `cd` through a variable?). Run the git command from a literal directory.")
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        try:
            import sync_main
        finally:
            sys.path.pop(0)
        cfg = sync_main.load_config()
        if not _this_repository(sync_main, cfg, cwd, deadline):
            return None
        if kind == "alias":
            return "deny", ("git -c alias.* can hide branch creation from the synchronization gate; "
                            "use the plain git command.")
        if kind in ("implicit", "ref") and _gate_git(cwd, deadline, "rev-parse", "-q", "--verify",
                                                      f"refs/heads/{name}"):
            return None  # checks out or moves an existing branch; other rules apply
        if start == ORPHAN:
            return "deny", (f"'{name}' would be an orphan branch with unrelated history. Feature "
                            f"branches start from the synchronized {cfg['base']}; ask the human.")
        if start == FETCHED:
            return "deny", (f"`git {sub}` would create local branch '{name}' outside the synchronization "
                            f"gate. Create branches with git worktree add -b from the synchronized "
                            f"{cfg['base']}.")
        rep = sync_main.run_preflight(cfg, cwd, mode="check", detect_feature=False, network_timeout=8,
                                      budget=_remaining(deadline) - 2)
        if rep["result"] != "PASS":
            return "deny", (f"new branch '{name}' would not start from the synchronized canonical "
                            f"{cfg['base']}: {'; '.join(rep['reasons'])}. Run the $feature synchronization "
                            "preflight (python3 -B .codex/hooks/sync_main.py) and create the branch from "
                            "the SHA it reports.")
        if sub in ("checkout", "switch") and rep["cwd_role"] == "canonical":
            return "deny", (f"the canonical checkout is main-only; do not switch it to '{name}'. Create a "
                            f"worktree instead: git worktree add -b {name} .worktrees/<slug> "
                            f"{rep['github_main']}")
        start_sha = _gate_git(cwd, deadline, "rev-parse", "--verify", "-q", f"{start or 'HEAD'}^{{commit}}")
        if start_sha != rep["github_main"]:
            return "deny", (f"new branch '{name}' would start at {start or 'HEAD'} "
                            f"({start_sha[:12] or 'unresolved'}), not at the synchronized {cfg['base']} "
                            f"{rep['github_main'][:12]}. Feature branches start from synchronized "
                            f"{cfg['base']}; a different base needs the human.")
        return None
    except Exception as e:  # fail closed: the gate could not be evaluated
        return "deny", f"cannot verify the base of new branch '{name}' ({type(e).__name__}: {e})."


def check_rm(toks):
    shorts = _short_flags(toks[1:])
    force = "f" in shorts or "--force" in toks
    recurse = "r" in shorts.lower() or "--recursive" in toks
    if force and recurse:
        return "deny", "rm -rf is recursive forced deletion. Ask the human before deleting."
    return None


def check_sql(text):
    low = text.lower()
    if re.search(r"\bdrop\s+(database|schema)\b", low):
        return "deny", "DROP DATABASE/SCHEMA destroys data. Only a human may run it, against a disposable database."
    if re.search(r"\b(drop\s+table|truncate|delete\s+from)\b", low):
        return "ask", "destructive SQL via psql. Confirm it targets a disposable local/test database."
    return None


def segment_decision(toks, seg, cwd, depth):
    head = toks[0]
    # Check explicit file operands before specialized dispatch, including Git
    # revision:path syntax and --option=path arguments.
    for arg in toks[1:]:
        operand = arg.partition("=")[2] if arg.startswith("-") and "=" in arg else arg
        if _is_secret_path(operand, cwd) or (":" in operand and _is_secret_path(operand.split(":", 1)[1], cwd)):
            return "deny", "Keep credential paths outside shell commands."
    if head in SHELLS and depth < 3:
        for i, t in enumerate(toks[1:-1], start=1):
            if re.match(r"^-[A-Za-z]*c[A-Za-z]*$", t) or t.lower() in {"-command", "-c"}:
                return bash_decision(toks[i + 1], cwd, depth + 1)
    if head == "eval" and depth < 3 and len(toks) > 1:
        return bash_decision(" ".join(toks[1:]), cwd, depth + 1)
    if head == "git":
        return check_git(toks, cwd)
    if head == "rm":
        return check_rm(toks)
    if head == "find":
        verdicts = []
        for i, t in enumerate(toks):
            if t in {"-exec", "-execdir", "-ok", "-okdir"} and i + 1 < len(toks):
                inner = []
                for x in toks[i + 1:]:
                    if x in {";", "+", "\\;"}:
                        break
                    inner.append(x)
                if inner:  # analysed like any command line, file writes included
                    verdicts.append(bash_decision(shlex.join(inner), cwd, depth + 1))
        if "-delete" in toks:
            verdicts.append(("ask", "find -delete removes every matching file. Confirm the match set first."))
        r = _strongest(verdicts)
        if r:
            return r
    if head in SQL_TOOLS:
        return check_sql(seg)
    if head == "gh" and len(toks) > 2:
        pos = _positionals(toks[1:], GH_VALUE_OPTS)
        if pos[:2] == ["pr", "merge"]:
            return "deny", "merging is a human decision; never merge without explicit instruction."
        if pos[:1] == ["repo"] and pos[1:2] and pos[1] in {"delete", "archive", "rename", "edit"}:
            return "deny", f"gh repo {pos[1]} changes the repository itself. Ask the human."
        if pos[:2] == ["auth", "token"] or (pos[:1] == ["auth"] and ("--show-token" in toks or "-t" in toks)):
            return "deny", "printing the GitHub token exposes a credential."
        if pos[:1] and pos[0] in {"secret", "variable"} and pos[1:2] and pos[1] in {"set", "delete", "remove"}:
            return "deny", "managing repository secrets/variables is a human action."
    if head == "dotnet" and len(toks) > 1:
        sub = toks[1:]
        if sub[:2] == ["nuget", "push"]:
            return "deny", "publishing packages is a release action reserved for a human/CI."
        if sub[:2] == ["user-secrets", "list"]:
            return "deny", "dotnet user-secrets list prints secret values."
        if sub[:1] == ["ef"]:
            pos = _positionals(sub[1:], EF_VALUE_OPTS)
            if pos[:2] == ["database", "drop"]:
                return "deny", "dotnet ef database drop destroys a database. Only a human may run it."
            if pos[:2] == ["database", "update"]:
                return "ask", ("dotnet ef database update applies migrations to the database in the "
                               "active connection string. Confirm it targets a disposable local/test "
                               "database, never a persistent customer database.")
            if pos[:2] == ["migrations", "remove"]:
                return "ask", "dotnet ef migrations remove deletes migration files and may revert the database."
    compose = toks[1:] if head == "docker" and toks[1:2] == ["compose"] else (toks if head == "docker-compose" else None)
    if compose and "down" in compose and ("-v" in compose or "--volumes" in compose):
        return "ask", "docker compose down -v deletes named volumes, including local PostgreSQL data."
    if head == "docker" and len(toks) > 1 and (toks[1] == "push" or toks[1:3] == ["image", "push"]
                                               or (toks[1:3] == ["buildx", "build"] and "--push" in toks)):
        return "deny", "pushing container images is a deployment action reserved for a human/CI."
    if head in {"kubectl", "oc"} and len(toks) > 1 and toks[1] in {
            "apply", "create", "delete", "replace", "patch", "rollout", "scale", "edit", "set", "drain"}:
        return "deny", f"{head} {toks[1]} mutates a cluster. Deployment is a human/CI action."
    if head == "helm" and len(toks) > 1 and toks[1] in {"install", "upgrade", "uninstall", "delete", "rollback"}:
        return "deny", f"helm {toks[1]} is a deployment action reserved for a human/CI."
    if head in {"terraform", "tofu", "pulumi"} and len(toks) > 1 and toks[1] in {"apply", "destroy", "up", "import"}:
        return "deny", f"{head} {toks[1]} changes infrastructure. Reserved for a human/CI."
    if head == "dropdb":
        return "deny", "dropdb destroys a database. Only a human may run it."
    if (head in {"env", "printenv", "set"} and len(toks) == 1) or (head == "export" and toks[1:] in ([], ["-p"])) \
            or (head in {"declare", "typeset"} and set(toks[1:]) & {"-x", "-p", "-px", "-xp"}) \
            or any(re.match(r"^/proc/(self|\d+)/environ$", t) for t in toks[1:]):
        return "deny", "dumping the whole environment can expose credentials; print a specific variable instead."
    args = [t for t in toks[1:] if not t.startswith("-")]
    if head in COPIERS:
        args = args[:-1]  # the destination may legitimately be e.g. a new .env
    if (head in READERS or head in COPIERS or head in {"get-content", "select-string"}) and any(_is_secret_path(t, cwd) for t in args):
        return "deny", ("reading or copying a secret/credential file or store (.env, secrets.json, keys, "
                        "~/.ssh, ~/.config/gh, cloud CLI configs, user-secrets) can expose credentials.")
    return None


def _strongest(verdicts):
    """A deny always wins over an ask, so an ask in one segment of a compound
    command cannot mask a deny in another."""
    verdicts = [v for v in verdicts if v]
    return next((v for v in verdicts if v[0] == "deny"), None) or (verdicts[0] if verdicts else None)


# Optional client policy evaluated for each parsed command, including shell wrappers.
shell_policy = None


def bash_decision(cmd, cwd, depth=0):
    # Secret detection sees heredoc bodies too: `cat > f <<EOF` writes them.
    secret_label = find_secret(cmd)
    cmd, sql_bodies = expand_heredocs(cmd)
    verdicts = [check_sql(body) for body in sql_bodies]
    for seg in _segments(cmd):
        raw = _raw_tokens(seg)
        if depth < 3:
            verdicts += [bash_decision(inner, cwd, depth + 1) for inner in _env_split_strings(raw)]
        toks = _strip_prefix(raw)
        if toks:
            if shell_policy is not None:
                verdicts.append(shell_policy(toks, cwd))
            verdicts.append(segment_decision(toks, seg, cwd, depth))
    verdicts += shell_effects(cmd, cwd, project_root(cwd), secret_label)
    return _strongest(verdicts)


# ------------------------------------------------- shell writes and git writes

REDIRECT_OUT = {">", ">>", ">|", "&>", "&>>", ">&"}
COPY_LIKE = {"cp", "mv", "install", "ln", "rsync", "scp"}
MODIFIERS = {"touch", "mkdir", "rm", "rmdir", "truncate", "unlink"}
# How a target is modified: known content written (redirection, tee, sed -i, dd),
# content replaced by a copy (cp/mv/install/ln/rsync/scp destination), or touched/removed.
CONTENT, REPLACE = "content", "replace"
GIT_WRITE = {"commit", "push", "reset", "checkout", "switch", "merge", "rebase", "add", "rm",
             "mv", "clean", "stash", "tag", "branch", "cherry-pick", "revert", "restore", "am",
             "apply", "pull", "fetch", "remote", "config", "worktree", "update-ref", "init",
             "clone", "gc", "prune", "notes", "submodule", "filter-branch", "replace", "repack",
             "reflog", "lfs"}


def _git_read_only(sub, rest):
    """Listing/query forms of subcommands that otherwise write (so reading the
    central repository's branches, remotes, config or worktrees does not ask)."""
    pos = [a for a in rest if not a.startswith("-")]
    if sub == "branch":
        return not pos or bool({"--show-current", "--list", "-l"} & set(rest))
    if sub == "remote":
        return not pos or pos[0] in ("show", "get-url")
    if sub == "config":
        return any(a in ("--get", "--get-all", "--get-regexp", "--list", "-l") for a in rest)
    if sub == "tag":
        return not pos or bool({"--list", "-l"} & set(rest))
    if sub in ("stash", "worktree"):
        return pos[:1] == ["list"] or (sub == "stash" and pos[:1] == ["show"])
    return False


class _Op(str):
    """An unquoted shell operator token (a quoted '>' is a plain word)."""


def _unquote(tok):
    try:
        return "".join(shlex.split(tok)) if any(q in tok for q in ("'\"" if os.name == "nt" else "'\"\\")) else tok
    except ValueError:
        return tok.strip("\"'")


def _simple_commands(cmd):
    """Quote-aware split of a heredoc-stripped command into word lists, one per
    simple command. Unquoted redirection operators stay inside their command as
    _Op tokens. None if the command cannot be tokenized (unbalanced quotes)."""
    try:
        lex = shlex.shlex(re.sub(r"\\\r?\n", " ", cmd).replace("\n", " ; "), posix=False,
                          punctuation_chars=True)
        lex.whitespace_split = True
        toks = list(lex)
    except ValueError:
        return None
    cmds, cur = [], []
    for t in toks:
        if t and set(t) <= set("|&;()"):
            if cur:
                cmds.append(cur)
            cur = []
        elif t and set(t) <= set("|&;()<>"):
            cur.append(_Op(t))
        else:
            cur.append(_unquote(t))
    if cur:
        cmds.append(cur)
    return cmds


def _resolve(base, p):
    """Absolute path for a shell word, or None if it depends on expansion.
    A glob (`dir/*.md`) resolves to its literal directory prefix."""
    if p and not any(c in p for c in "$`"):
        cut = min([p.index(c) for c in "*?[" if c in p], default=-1)
        if cut >= 0:
            p = os.path.dirname(p[:cut]) or "."
    if not p or any(c in p for c in "$`") or (base is None and not (os.path.isabs(p) or p.startswith("~"))):
        return None
    return os.path.abspath(os.path.join(base or "/", os.path.expanduser(p)))


def _sed_like_files(rest):
    """File operands of sed/perl: positionals after the script, unless -e gave it."""
    args, script_given, skip = [], False, False
    for t in rest:
        if skip:
            skip = False
            continue
        if t in ("-e", "--expression", "-f", "--file"):
            script_given, skip = True, True
            continue
        if re.match(r"^-[A-Za-z]*e$", t):  # perl -pe 'script'
            script_given, skip = True, True
            continue
        if t.startswith("-"):
            continue
        args.append(t)
    return args if script_given else args[1:]


def _write_targets(prog, rest):
    """(path, writes_content) pairs a command modifies."""
    args = [t for t in rest if not t.startswith("-")]
    if prog == "tee":
        return [(a, CONTENT) for a in args]
    if prog == "dd":
        return [(t[3:], CONTENT) for t in rest if t.startswith("of=")]
    if prog in ("sed", "perl") and any(re.match(r"^-[A-Za-z]*i", t) or t.startswith("--in-place")
                                       for t in rest):
        return [(a, CONTENT) for a in _sed_like_files(rest)]
    if prog in COPY_LIKE:
        if prog == "install" and any(t in ("-d", "--directory") for t in rest):
            return [(a, False) for a in args]  # install -d DIR... creates directories
        dest, sources = None, args
        for i, t in enumerate(rest):
            if t.startswith("--target-directory="):
                dest = t.split("=", 1)[1]
            elif t in ("-t", "--target-directory") and i + 1 < len(rest):
                dest = rest[i + 1]
                sources = [a for a in args if a != dest]
        if dest is None:
            if len(args) < 2 or (prog in ("scp", "rsync") and re.match(r"^[^/]*:", args[-1])):
                return []
            dest, sources = args[-1], args[:-1]
        out = [(dest, REPLACE)]  # the destination's content is replaced by the source
        if prog == "mv":  # a move deletes its sources
            out += [(a, False) for a in sources]
        return out
    if prog in MODIFIERS:
        if prog == "truncate":
            args = [a for i, a in enumerate(rest) if not a.startswith("-")
                    and not (i > 0 and rest[i - 1] in ("-s", "-r", "--size", "--reference"))]
        return [(a, False) for a in args]
    return []


def _git_ignored(path, root):
    """Whether the repository that owns `path` ignores it. Run from the file's
    nearest existing directory, not from `root`: a feature worktree nested in
    the project (.worktrees/<x>, ignored by the canonical checkout) has
    its own ignore rules (SIM-000)."""
    d = os.path.dirname(os.path.abspath(path))
    while d and not os.path.isdir(d) and os.path.dirname(d) != d:
        d = os.path.dirname(d)
    try:
        return subprocess.run([executable("git"), "check-ignore", "-q", path], cwd=d if os.path.isdir(d) else root,
                              capture_output=True, timeout=10).returncode == 0
    except Exception:
        return False  # cannot prove it is ignored: treat as tracked


def _project_path_rule(rel, path, content, secret_label, root, via):
    """The file rules for a project path written through the shell."""
    if content in (CONTENT, REPLACE) and (re.search(r"(?i)(?:^|/)(?:bin|obj)(?:/|$)", rel)
                                          or rel.lower().endswith((".g.cs", ".g.i.cs"))):
        return "deny", (f"{via} writes {rel}, which is build output or generated code. Change the "
                        "source (.proto, .csproj, generator input) instead.")
    if content == CONTENT and secret_label and not _git_ignored(path, root):
        return "deny", (f"{via} writes what looks like a {secret_label} into {rel}, which git does not "
                        "ignore. Use a secret reference resolved by protected runtime configuration (environment / "
                        "protected file) instead.")
    if ".verified." in os.path.basename(rel):
        return "ask", (f"{via} changes {rel}, an approved contract/snapshot file. Do not "
                       "overwrite expected snapshots to make tests pass; confirm the change is approved.")
    if rel.endswith(".proto"):
        return "ask", (f"{via} changes {rel}, a Protobuf contract owned by the integlyn-telops system "
                       "repository; local edits need explicit approval.")
    if is_migration_path(rel):
        return "ask", (f"{via} changes the EF Core migration file {rel}. Migrations are generated by "
                       "`dotnet ef migrations add` and applied ones must not be rewritten.")
    return None


def _git_dirs(glob, env):
    """Repository locations given by --git-dir/--work-tree or GIT_DIR/GIT_WORK_TREE."""
    dirs = [v for k, v in env.items() if k in ("GIT_DIR", "GIT_WORK_TREE")]
    for i, t in enumerate(glob):
        for opt in ("--git-dir", "--work-tree"):
            if t.startswith(opt + "="):
                dirs.append(t.split("=", 1)[1])
            elif t == opt and i + 1 < len(glob):
                dirs.append(glob[i + 1])
    return dirs


def shell_effects(cmd, cwd, root, secret_label):
    """Verdicts for shell file writes and git writes, with `cd`/`pushd` tracked
    across the command."""
    cmds = _simple_commands(cmd)
    if cmds is None:
        return []
    eff, verdicts, exported = os.path.abspath(cwd), [], {}
    oldpwd, dirstack = None, []
    for words in cmds:
        targets, plain, i = [], [], 0
        while i < len(words):
            w = words[i]
            if (isinstance(w, _Op) and ("<" in w or ">" in w)
                    and i + 1 < len(words) and _is_secret_path(words[i + 1], eff or cwd)):
                verdicts.append(("deny", "Keep credential paths outside shell redirections."))
            if isinstance(w, _Op) and w in REDIRECT_OUT:
                if plain and plain[-1].isdigit():
                    plain.pop()  # the fd of `2>file`
                tgt = words[i + 1] if i + 1 < len(words) else ""
                if not (w == ">&" and re.fullmatch(r"\d+-?|-", tgt)):
                    targets.append((tgt, CONTENT))
                i += 2
                continue
            if isinstance(w, _Op):
                i += 2 if w in ("<", "<<<") else 1  # skip the input operand too
                continue
            plain.append(w)
            i += 1
        assigns = dict(t.split("=", 1) for t in plain if ASSIGN_RX.match(t))
        toks = _strip_prefix(plain)
        prog = toks[0] if toks else ""
        if not toks or prog in ("export", "declare", "typeset", "readonly"):
            # `export GIT_DIR=...` (or a bare assignment) affects later git commands.
            exported.update({k: v for k, v in assigns.items() if k in ("GIT_DIR", "GIT_WORK_TREE")})
        elif prog in ("cd", "pushd"):
            args = [t for t in toks[1:] if not t.startswith("-")]
            if prog == "pushd":
                dirstack.append(eff)
            if toks[1:2] == ["-"]:
                eff, oldpwd = oldpwd, eff  # `cd -`: previous directory (None if unknown)
            else:
                oldpwd, eff = eff, (_resolve(eff, args[0]) if args else HOME)
            continue
        elif prog == "popd":
            oldpwd, eff = eff, (dirstack.pop() if dirstack else None)
            continue
        else:
            git = _git_subcommand(toks)
            try:
                verdicts += _gate_effects(prog, toks, git, eff, {**exported, **assigns}, cwd)
            except Exception as e:  # fail closed without dropping the other verdicts
                verdicts.append(("deny", f"the synchronization gate could not evaluate this git "
                                         f"command ({type(e).__name__}: {e})."))
            if git and git[0] in GIT_WRITE and not _git_read_only(git[0], git[1]):
                glob = git[2]
                gdir = eff
                for j in range(len(glob) - 1):  # git -C options are cumulative
                    if glob[j] == "-C":
                        gdir = _resolve(gdir, glob[j + 1])
                env = {**exported, **assigns}
                locations = [gdir] if gdir is not None else []
                locations += [_resolve(eff, d) for d in _git_dirs(glob, env)]
                gpos = [a for a in git[1] if not a.startswith("-")]
                if git[0] == "worktree" and gpos[:1] == ["add"] and len(gpos) > 1:
                    locations.append(_resolve(gdir, gpos[1]))
                if git[0] == "clone" and len(gpos) > 1:
                    locations.append(_resolve(gdir, gpos[1]))
                if git[0] == "config" and ({"--global", "--system"} & set(git[1])):
                    verdicts.append(("ask", "git config --global/--system changes settings outside "
                                            "this repository. Ask the human."))
                for loc in locations:
                    if loc and not _inside(loc, root) and not _allowed_outside(loc):
                        verdicts.append(("ask", f"git {git[0]} would run in another repository ({loc}). "
                                                "Do not modify other repositories; return the change as a "
                                                "coordinated follow-up or get the human's approval."))
            elif prog == "find":
                # Commands run by -exec/-execdir/-ok/-okdir, up to `;` or `+`.
                for j, t in enumerate(toks):
                    if t in ("-exec", "-execdir", "-ok", "-okdir"):
                        inner = []
                        for u in toks[j + 1:]:
                            if u in (";", "\\;", "\\", "+"):
                                break
                            inner.append(u)
                        inner = _strip_prefix(inner)
                        if inner:
                            starts = []
                            for u in toks[1:]:
                                if u.startswith(("-", "(", "!")):
                                    break
                                starts.append(u)
                            for word, kind in _write_targets(inner[0], inner[1:]):
                                if "{}" in word:  # each found file lives under a start path
                                    targets += [(st, kind) for st in (starts or ["."])]
                                else:
                                    targets.append((word, kind))
            elif not git:
                targets += _write_targets(prog, toks[1:])
        for word, content in targets:
            path = _resolve(eff, word)
            if not path or word == "/dev" or word.startswith("/dev/"):
                continue
            via = prog or "a redirection"
            if _inside(path, root):
                rel = os.path.relpath(os.path.realpath(path), os.path.realpath(root)).replace("\\", "/")
                verdicts.append(_project_path_rule(rel, path, content, secret_label, root, via))
            elif not _allowed_outside(path):
                verdicts.append(("ask", f"{via} would write {path}, outside this repository. Do not "
                                        "modify other repositories or global settings without the "
                                        "human's explicit approval."))
    return verdicts


# ------------------------------------------------------------- file rules

def file_decision(tool, ti, cwd):
    fp = ti.get("file_path") or ti.get("notebook_path") or ""
    if not isinstance(fp, str) or not fp:
        return None
    root = project_root(cwd)
    path = os.path.abspath(os.path.join(cwd, fp))
    if not _inside(path, root):
        if _allowed_outside(path):
            return None  # temp/scratch directories
        return "ask", (f"{path} is outside this repository. Do not modify other repositories (for "
                       "example integlyn-telops, whose shared contracts are read-only here) or "
                       "global Codex settings without the human's explicit approval.")
    rel = os.path.relpath(path, root).replace("\\", "/")
    if tool == "Write":
        new_text = ti.get("content") or ""
    elif tool == "MultiEdit":
        new_text = "\n".join(str((e or {}).get("new_string") or "") for e in ti.get("edits") or [])
    elif tool == "NotebookEdit":
        new_text = ti.get("new_source") or ""
    else:
        new_text = ti.get("new_string") or ""

    if re.search(r"(?i)(?:^|/)(?:bin|obj)/", rel) or rel.lower().endswith((".g.cs", ".g.i.cs")):
        return "deny", (f"{rel} is build output or generated code. Change the source "
                        "(.proto, .csproj, generator input) instead of hand-editing it.")

    label = find_secret(new_text)
    if label:
        if not _git_ignored(path, root):
            return "deny", (f"this write puts what looks like a {label} into {rel}, which git does "
                            "not ignore. Use a secret reference resolved by protected runtime configuration "
                            "(environment / protected file) instead.")

    if ".verified." in os.path.basename(rel):
        return "ask", (f"{rel} is an approved contract/snapshot file. Do not overwrite "
                       "expected snapshots to make tests pass; confirm the contract change is intended "
                       "and approved.")
    if rel.endswith(".proto"):
        return "ask", (f"{rel} is a Protobuf contract. Canonical .proto files are owned by the "
                       "integlyn-telops system repository; local edits need explicit approval.")
    if is_migration_path(rel):
        if rel.endswith(("ModelSnapshot.cs", ".Designer.cs")) or os.path.exists(path):
            return "ask", (f"{rel} is an existing or generated EF Core migration artifact. Applied "
                           "migrations must not be rewritten; add a new migration instead.")
        m = DESTRUCTIVE_MIGRATION_RX.search(migration_up_body(new_text))
        if m:
            return "ask", (f"new migration {rel} has a destructive operation in Up() "
                           f"({m.group(0).strip()}). confirm the data-preservation plan.")
    return None


def main():
    try:
        data = json.load(sys.stdin)
    except Exception:
        sys.exit(0)
    tool = data.get("tool_name", "")
    ti = data.get("tool_input") or {}
    cwd = data.get("cwd") or os.getcwd()
    if not os.path.isdir(cwd):
        cwd = os.environ.get("TELOPS_PROJECT_DIR") or os.getcwd()
    try:
        if tool == "Bash":
            result = bash_decision(ti.get("command", "") or "", cwd)
        elif tool in {"Edit", "Write", "MultiEdit", "NotebookEdit"}:
            result = file_decision(tool, ti, cwd)
        else:
            result = None
    except SystemExit:
        raise
    except Exception:
        sys.exit(0)
    if result:
        kind, msg = result
        deny(msg) if kind == "deny" else ask(msg)
    sys.exit(0)


if __name__ == "__main__":
    main()
