"""MA-SZZ (meta-change-aware SZZ; da Costa et al., IEEE TSE 2017), following pySZZ's MA-SZZ (Rosa et al., ICSE 2021).

For one bug-fixing commit:
  1. Take the lines the fix DELETED or MODIFIED in each changed file (whitespace-only changes ignored, git diff -w),
     dropping blank lines and comment-only lines (the AG-SZZ part).
  2. git blame those lines in the fix's parent (-w ignores whitespace, -M follows lines moved within the file).
  3. If a blamed commit is a META-CHANGE for that file -- a merge commit, a rename/copy of the file, or a file-mode
     change -- it did not author the code: re-blame with that commit ignored, until no meta-changes remain.
  4. The remaining blamed commits are the bug-inducing candidates.

Works on clones without a checked-out working tree (everything goes through git objects), so it runs on Windows.
Deviation from pySZZ defaults (documented): no `max_change_size` filter (pySZZ drops candidates touching >20 files,
which would systematically exempt large agent PRs).
"""
import re
import subprocess

MAX_ROUNDS = 5  # re-blame rounds when skipping meta-changes

# Comment-only lines, decided per language (by file extension). Unknown languages: only blank lines are skipped.
_SLASH = r"//|/\*|\*/|\*\s|\*$"      # C-family line/block comments
_HASH = r"#(?![\[!])"                 # '#' comments, but not Rust attributes '#[..]' or shebangs '#!'
COMMENT_BY_EXT = {}
for _exts, _pat in [
    (("c", "h", "cc", "cpp", "cxx", "hpp", "hh", "hxx", "cs", "java", "js", "jsx", "mjs", "cjs", "ts", "tsx", "mts", "cts",
      "go", "rs", "swift", "kt", "kts", "scala", "dart", "css", "scss", "less", "groovy", "gradle", "zig", "sol", "proto",
      "m", "mm"), _SLASH),
    (("py", "pyi", "rb", "sh", "bash", "zsh", "fish", "pl", "pm", "r", "jl", "ex", "exs", "nim", "cmake", "tf", "toml",
      "yaml", "yml", "cfg", "conf", "ps1", "coffee", "cr"), _HASH + r"|'''|\"\"\""),
    (("php",), _SLASH + "|" + _HASH),
    (("sql", "lua", "hs", "elm", "ada"), r"--"),
    (("html", "htm", "xml", "vue", "svelte", "xaml", "axaml", "csproj"), r"<!--|-->|//|/\*|\*/"),
    (("erl", "hrl", "tex"), r"%"),
    (("lisp", "clj", "cljs", "el", "scm", "asm", "s", "ini"), r";"),
]:
    for _e in _exts:
        COMMENT_BY_EXT[_e] = re.compile(r"^\s*(" + _pat + ")")


def is_comment(file, text):
    name = file.rsplit("/", 1)[-1]
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    pat = COMMENT_BY_EXT.get(ext)
    return bool(pat and pat.match(text))
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@")


def _git(path, *args, timeout=600):
    r = subprocess.run(["git", "-C", path, *args], capture_output=True, text=True, timeout=timeout, errors="replace")
    return r.stdout


def deleted_lines(path, fix_sha):
    """{old_path: [line numbers in the parent]} for lines the fix deleted/modified (code lines only)."""
    out = _git(path, "diff", "-w", "-U0", "--no-color", "--find-renames", f"{fix_sha}^", fix_sha)
    result, old_path, line_no = {}, None, None
    for line in out.splitlines():
        if line.startswith("--- "):
            old_path = None if line.endswith("/dev/null") else line[6:] if line.startswith("--- a/") else line[4:]
        elif line.startswith("+++ "):
            continue
        elif line.startswith("@@"):
            m = HUNK.match(line)
            line_no = int(m.group(1)) if m else None
        elif line.startswith("-") and old_path and line_no is not None:
            text = line[1:]
            if text.strip() and not is_comment(old_path, text):
                result.setdefault(old_path, []).append(line_no)
            line_no += 1
    return result


def _ranges(nums):
    nums = sorted(set(nums))
    out, start, prev = [], nums[0], nums[0]
    for n in nums[1:]:
        if n != prev + 1:
            out.append((start, prev)); start = n
        prev = n
    out.append((start, prev))
    return out


def blame(path, rev, file, lines, ignore):
    return {b["sha"] for b in blame_lines(path, rev, file, lines, ignore)}


def blame_lines(path, rev, file, lines, ignore):
    """One record per blamed line: {sha, line (in rev), orig_line, orig_file} (git blame --line-porcelain)."""
    args = ["blame", "-w", "-M", "--line-porcelain"]
    for a, b in _ranges(lines):
        args += ["-L", f"{a},{b}"]
    for s in ignore:
        args += ["--ignore-rev", s]
    out = _git(path, *args, rev, "--", file)
    recs, cur = [], None
    for l in out.splitlines():
        m = re.match(r"^([0-9a-f]{40}) (\d+) (\d+)", l)
        if m:
            cur = dict(sha=m.group(1), orig_line=int(m.group(2)), line=int(m.group(3)), orig_file=file)
            recs.append(cur)
        elif cur is not None and l.startswith("filename "):
            cur["orig_file"] = l[9:]
    return recs


class MetaChanges:
    """Caches which commits are meta-changes for which file."""

    def __init__(self, path, merges):
        self.path, self.merges, self.cache = path, set(merges), {}

    def is_meta(self, sha, file):
        if sha in self.merges:
            return True
        if sha not in self.cache:
            self.cache[sha] = self.meta_files(sha)
        return file in self.cache[sha]

    def meta_files(self, sha):
        """Paths the commit renamed or copied (old and new name) or changed the mode of.
        v4.5: exact paths from `git show --raw -z`; v4.4 matched the base name anywhere in --summary, so renaming any
        `index.ts` made the commit a meta-change for every `index.ts` and its real edits were blamed on older commits."""
        out = _git(self.path, "show", "--raw", "-z", "--format=", "-M", "-C", sha).split("\0")
        files, i = set(), 0
        while i < len(out):
            head = out[i].strip()
            if not head.startswith(":"):
                i += 1
                continue
            old_mode, new_mode, _, _, status = head[1:].split()[:5]
            n_paths = 2 if status[:1] in ("R", "C") else 1
            paths = out[i + 1:i + 1 + n_paths]
            if n_paths == 2 or (old_mode != new_mode and "000000" not in (old_mode, new_mode)):
                files.update(paths)
            i += 1 + n_paths
        return files


def deleted_line_texts(path, fix_sha):
    """{old_path: {line number in the parent: text}} for the code lines the fix deleted/modified."""
    out = _git(path, "diff", "-w", "-U0", "--no-color", "--find-renames", f"{fix_sha}^", fix_sha)
    result, old_path, line_no = {}, None, None
    for line in out.splitlines():
        if line.startswith("--- "):
            old_path = None if line.endswith("/dev/null") else line[6:] if line.startswith("--- a/") else line[4:]
        elif line.startswith("+++ "):
            continue
        elif line.startswith("@@"):
            m = HUNK.match(line)
            line_no = int(m.group(1)) if m else None
        elif line.startswith("-") and old_path and line_no is not None:
            text = line[1:]
            if text.strip() and not is_comment(old_path, text):
                result.setdefault(old_path, {})[line_no] = text
            line_no += 1
    return result


def find_bic(path, fix_sha, meta, keep_file=lambda f: True, detail=None):
    """{file: set(bug-inducing commit shas)} for one fix.

    If `detail` is a dict, it is filled with {(file, sha): [blame records of the deleted lines blamed to sha]}
    and detail["_deleted"] = {file: number of code lines the fix deleted} (evidence only; the result is unchanged)."""
    result = {}
    texts = deleted_line_texts(path, fix_sha) if detail is not None else {}
    for file, lines in deleted_lines(path, fix_sha).items():
        if not keep_file(file):
            continue
        if detail is not None:
            detail.setdefault("_deleted", {})[file] = len(lines)
        ignore = set()
        recs = []
        for _ in range(MAX_ROUNDS):
            recs = blame_lines(path, f"{fix_sha}^", file, lines, ignore)
            shas = {r["sha"] for r in recs}
            metas = {s for s in shas if meta.is_meta(s, file)}
            if not metas - ignore:
                break
            ignore |= metas
        shas = {r["sha"] for r in recs if not meta.is_meta(r["sha"], file)}
        if shas:
            result[file] = shas
            if detail is not None:
                for r in recs:
                    if r["sha"] in shas:
                        r["text"] = texts.get(file, {}).get(r["line"], "")
                        detail.setdefault((file, r["sha"]), []).append(r)
    return result


def what_commit_did(path, sha, file, orig_lines):
    """For lines a commit left in `file` (line numbers in that commit), what it replaced:
    {orig_line: (action, before_lines)}; action is 'added' (no old lines in its hunk), 'modified' or 'unknown'."""
    out = _git(path, "show", "-w", "-U0", "--no-color", "--format=", sha, "--", file)
    hunks, cur = [], None
    for line in out.splitlines():
        m = re.match(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line)
        if m:
            start, n = int(m.group(2)), int(m.group(3)) if m.group(3) is not None else 1
            cur = dict(start=start, end=start + n - 1, before=[])
            hunks.append(cur)
        elif cur is not None and line.startswith("-") and not line.startswith("--- "):
            cur["before"].append(line[1:])
    res = {}
    for L in orig_lines:
        h = next((h for h in hunks if h["start"] <= L <= h["end"]), None)
        res[L] = ("unknown", []) if h is None else (("modified" if h["before"] else "added"), h["before"])
    return res
