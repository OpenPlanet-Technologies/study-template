"""Git plumbing of the pre-push check: which branch, compared with what, and exactly which files changed.

Everything here only reads the repository. Nothing is fetched: a remote branch is as fresh as your last fetch.

    root(path)                       -> top folder of the repository `path` lies in
    find_base(repo, branch, names)   -> what the branch is compared with: its remote copy, else a base branch, else nothing
    changes(repo, base, branch, …)   -> the files that differ, with size, kind and the lines that were added
    diff_chunks(repo, base, branch)  -> the unified diff of the tracked files, one piece per file
    export(repo, branch, into)       -> the files of a branch that is not checked out, as plain files
"""
import os, re, subprocess, tarfile

MAGIC = ((b'\xcf\xfa\xed\xfe', 'executable'), (b'\xce\xfa\xed\xfe', 'executable'), (b'\xfe\xed\xfa\xcf', 'executable'), (b'\xfe\xed\xfa\xce', 'executable'),
         (b'\xca\xfe\xba\xbe', 'executable'), (b'\x7fELF', 'executable'), (b'MZ', 'executable'), (b'!<arch>\n', 'library'))
HUNK = re.compile(r'^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@')
MAX_TEXT = 2_000_000                                    # a larger file is not read line by line (hygiene reports it as large anyway)


class GitError(RuntimeError):
    pass


def git(repo, *args, check=True):
    p = subprocess.run(['git', '-C', repo, '-c', 'core.quotepath=off'] + list(args), capture_output=True, text=True, encoding='utf-8', errors='replace')
    if check and p.returncode != 0:
        raise GitError(f'git {" ".join(args[:2])} failed: {(p.stderr or p.stdout).strip()[:300]}')
    return p


def root(path):
    p = git(path, 'rev-parse', '--show-toplevel', check=False)
    if p.returncode != 0:
        raise GitError(f'{path} is not inside a git repository')
    return os.path.realpath(p.stdout.strip())


def rev(repo, ref):
    """The commit a ref names, or None."""
    p = git(repo, 'rev-parse', '--verify', '--quiet', ref + '^{commit}', check=False)
    return p.stdout.strip() if p.returncode == 0 and p.stdout.strip() else None


def current_branch(repo):
    """Name of the checked-out branch, or None on a detached HEAD."""
    p = git(repo, 'symbolic-ref', '--short', '-q', 'HEAD', check=False)
    return p.stdout.strip() or None


def branch_exists(repo, name):
    return bool(name) and rev(repo, 'refs/heads/' + name) is not None


def merge_base(repo, a, b):
    p = git(repo, 'merge-base', a, b, check=False)
    return p.stdout.strip() or None


def pushed_base(repo, branch, pushed, base_names):
    """What a push is compared with, from what git tells its pre-push hook: exactly the commits the remote does not have.

    pushed: dict(sha, remote_sha, remote, remote_branch). A remote_sha of zeros means the branch is new on the remote
    (then, as for any new branch, the base branch decides); so does a remote commit this repository has never fetched.
    """
    tip, old = pushed['sha'], pushed.get('remote_sha') or ''
    there = rev(repo, old) if old.strip('0') else None
    mb = there and merge_base(repo, there, tip)
    if not mb:
        return find_base(repo, branch, base_names, tip=tip)
    ahead = int(git(repo, 'rev-list', '--count', f'{mb}..{tip}').stdout.strip() or 0)
    return dict(kind='push', ref=f'{pushed["remote"]}/{pushed["remote_branch"]}', commit=mb, ahead=ahead, tip=tip)


def find_base(repo, branch, base_names, tip=None):
    """What `branch` is compared with.

    -> dict(kind, ref, commit, ahead). kind 'remote': the branch exists on a remote, so the diff is what a push would
    add to it. kind 'base': a new branch, compared from where it left the first base branch that exists. kind 'none':
    nothing to compare with (no remote, no other branch), so only uncommitted changes count.
    """
    tip = tip or rev(repo, 'refs/heads/' + branch) or rev(repo, branch)
    if not tip:
        raise GitError(f'no branch named {branch}')
    remotes = git(repo, 'remote', check=False).stdout.split()
    up = git(repo, 'rev-parse', '--abbrev-ref', '--symbolic-full-name', branch + '@{upstream}', check=False)
    cands = [('remote', up.stdout.strip())] if up.returncode == 0 and up.stdout.strip() else []
    cands += [('remote', f'{r}/{branch}') for r in remotes]
    for r in remotes:                                    # the remote's default branch, then the configured names
        head = git(repo, 'symbolic-ref', '--short', '-q', f'refs/remotes/{r}/HEAD', check=False).stdout.strip()
        cands += [('base', head)] if head else []
    cands += [('base', f'{r}/{n}') for n in base_names for r in remotes] + [('base', n) for n in base_names]
    for kind, ref in cands:
        if kind == 'base' and ref in (branch, *(f'{r}/{branch}' for r in remotes)):
            continue                                     # a branch is not its own base
        commit = rev(repo, ref)
        mb = commit and merge_base(repo, commit, tip)
        if mb:
            ahead = int(git(repo, 'rev-list', '--count', f'{mb}..{tip}').stdout.strip() or 0)
            return dict(kind=kind, ref=ref, commit=mb, ahead=ahead, tip=tip)
    return dict(kind='none', ref=None, commit=tip, ahead=0, tip=tip)


def status_counts(repo, scope=None):
    """The working tree in three numbers: staged, changed but not staged, untracked."""
    out = git(repo, 'status', '--porcelain=v1', '-z', '--untracked-files=normal', *(['--', scope] if scope else [])).stdout
    staged = unstaged = untracked = 0
    parts = out.split('\0')
    i = 0
    while i < len(parts):
        e = parts[i]
        i += 1
        if len(e) < 3:
            continue
        x, y = e[0], e[1]
        if x in 'RC':
            i += 1                                       # the old name follows as its own entry
        if x == '?':
            untracked += 1
            continue
        staged += x not in ' ?'
        unstaged += y not in ' ?'
    return dict(staged=staged, unstaged=unstaged, untracked=untracked)


def _added_lines(diff):
    """{path: [(line number, text), …]} from a unified diff made with -U0."""
    out, path, n, in_hunk = {}, None, 0, False
    for line in diff.split('\n'):
        if line.startswith('diff --git '):
            path, in_hunk = None, False
        elif not in_hunk and line.startswith('+++ '):
            name = line[4:].rstrip('\t')
            path = None if name == '/dev/null' else name[2:] if name.startswith('b/') else name
        elif line.startswith('@@'):
            m = HUNK.match(line)
            if m:
                n, in_hunk = int(m.group(1)), True
        elif in_hunk and path is not None and line.startswith('+'):
            out.setdefault(path, []).append((n, line[1:]))
            n += 1
    return out


def _probe(path):
    """(size, is binary, kind of binary) of a file on disk."""
    try:
        size = os.path.getsize(path)
        with open(path, 'rb') as f:
            head = f.read(8192)
    except OSError:
        return None, False, None
    magic = next((kind for sig, kind in MAGIC if head.startswith(sig)), None)
    return size, magic is not None or b'\0' in head, magic


def _read_lines(path, size):
    if size is None or size > MAX_TEXT:
        return []
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            return [(i, l.rstrip('\n')) for i, l in enumerate(f, 1)]
    except OSError:
        return []


def changes(repo, base, branch, tree=None, scope=None, collapse=None, untracked=True):
    """The files that differ between the commit `base` and the branch (`branch` may also be a commit).

    tree = None: the branch is checked out, so the working tree counts: commits, staged and unstaged edits, and
    untracked files that are not ignored. tree = a folder: the branch was exported there; only its commits count.
    scope: a folder relative to the repository, to look at nothing outside it.
    collapse(path) -> True keeps an untracked folder as one entry instead of listing what is in it (build output).
    untracked=False leaves untracked files out: a push does not send them.
    Each entry: dict(path, status A | M | D | R | ?, old, tracked, is_dir, size, binary, magic, added=[(line, text)]).
    """
    live = tree is None
    tree = tree or repo
    lim = ['--', scope] if scope else []
    target = [] if live else [branch]
    names = git(repo, 'diff', '--name-status', '-z', '-M', base, *target, *lim).stdout.split('\0')
    added = _added_lines(git(repo, 'diff', '-U0', '--no-color', '-M', base, *target, *lim).stdout)
    out, i = [], 0
    while i < len(names) - 1 and names[i]:
        st, path, old = names[i][0], names[i + 1], None
        i += 2
        if st in 'RC':
            old, path = path, names[i]
            i += 1
        size, binary, magic = (None, False, None) if st == 'D' else _probe(os.path.join(tree, path))
        out.append(dict(path=path, status={'C': 'A', 'T': 'M'}.get(st, st), old=old, tracked=True, is_dir=False, size=size, binary=binary, magic=magic,
                        added=[] if binary else added.get(path, [])))
    if live and untracked:
        seen = {c['path'] for c in out}
        todo = [p for p in git(repo, 'ls-files', '--others', '--exclude-standard', '--directory', '--no-empty-directory', '-z', *lim).stdout.split('\0') if p]
        while todo:
            p = todo.pop(0)
            if p.endswith('/'):
                if collapse and collapse(p.rstrip('/')):
                    out.append(dict(path=p.rstrip('/'), status='?', old=None, tracked=False, is_dir=True, size=None, binary=False, magic=None, added=[]))
                else:
                    todo = [x for x in git(repo, 'ls-files', '--others', '--exclude-standard', '-z', '--', p).stdout.split('\0') if x] + todo
                continue
            if p in seen:
                continue
            size, binary, magic = _probe(os.path.join(repo, p))
            out.append(dict(path=p, status='?', old=None, tracked=False, is_dir=False, size=size, binary=binary, magic=magic,
                            added=[] if binary else _read_lines(os.path.join(repo, p), size)))
    return sorted(out, key=lambda c: c['path'])


def diff_chunks(repo, base, branch, tree=None, scope=None, context=3):
    """The unified diff between the commit `base` and the branch as [(path, text)], one piece per tracked file.

    tree as in changes(): None = the working tree counts. Untracked files are not in here: changes() has their lines.
    A binary file's piece has no lines, only git's "Binary files … differ".
    """
    out = []
    text = git(repo, 'diff', f'-U{int(context)}', '--no-color', '-M', base, *([] if tree is None else [branch]), *(['--', scope] if scope else [])).stdout
    for line in text.split('\n'):
        if line.startswith('diff --git '):
            out.append([line.split(' b/', 1)[-1], [line], False])
        elif out:
            piece = out[-1]
            if line.startswith('@@'):
                piece[2] = True
            elif not piece[2] and line.startswith('+++ b/'):
                piece[0] = line[6:].rstrip('\t')
            piece[1].append(line)
    return [(path, '\n'.join(lines).rstrip('\n')) for path, lines, _ in out]


def export(repo, branch, into):
    """Write the files of `branch` into the folder `into` (git archive): a branch can be checked without checking it out."""
    os.makedirs(into, exist_ok=True)
    p = subprocess.Popen(['git', '-C', repo, 'archive', '--format=tar', branch], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        with tarfile.open(fileobj=p.stdout, mode='r|') as tar:
            try:
                tar.extractall(into, filter='data')
            except TypeError:                            # a Python older than the extraction filters
                tar.extractall(into)
    except tarfile.TarError as ex:
        p.kill()
        raise GitError(f'could not read branch {branch}: {ex}')
    finally:
        err = p.stderr.read().decode('utf-8', 'replace')
        p.stdout.close()
        p.stderr.close()
        if p.wait() != 0:
            raise GitError(f'git archive {branch} failed: {err.strip()[:300]}')
    return into
