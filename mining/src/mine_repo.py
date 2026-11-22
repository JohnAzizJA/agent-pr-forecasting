"""Mine one repository: clone -> extract tables -> MA-SZZ -> write Parquet -> (caller deletes clone).

Tables written under data/mined/<table>/<repo_id>.parquet:
  commits, commit_files, pr_landing, pr_commit_map, issues, bug_fixes, szz_links, szz_evidence, szz_fix_diffs, reverts

v4.4.1 (evidence only; SZZ and the raw labels are unchanged): fix candidates rejected by the message rules are mined too
(bug_fixes.filtered_by), evidence diffs are kept up to 50,000 characters, fix diffs show whole functions and merge fixes
are diffed against their first parent, and SZZ/evidence failures are counted in the manifest.
"""
import json
import os
import re
import subprocess
import tempfile
import time
from datetime import timedelta

import pandas as pd
import requests

os.environ.setdefault("GIT_TERMINAL_PROMPT", "0")  # never hang on a credential prompt (repo went private)

WINDOW_DAYS = 183  # bug must be fixed within ~6 months of merge
BUG_LABEL = re.compile(r"bug|regression|defect", re.I)
FIX_MSG = re.compile(r"\b(fix(e[sd])?|bug|hotfix|regression|crash)\b", re.I)
NON_FIX_TYPE = re.compile(r"^(docs|test|tests|style|chore|ci|build|feat|feature|refactor|perf)(\(.*?\))?!?:", re.I)
NON_BUG_FIX = re.compile(r"\b(deprecat\w*|compat|warnings?|no-explicit-any|sync with|reapply|merge|deploy\w*|dashboard"
                         r"|playwright|cron|bump|dependenc\w*|deps|version|linter|docs? build|ci|makefile|docker\w*|compose"
                         r"|code quality|codacy|semgrep|sonar\w*|refactor\w*|cleanup|clean up|standardi[sz]e\w*|harden\w*"
                         r"|enhancement|a11y|accessibility|instrumentation|move|rename\w*|toml|requirements|package\.json"
                         r"|review feedback|pr feedback|review comments?|migrat\w*"
                         r"|upgrade\w*|npm audit|audit advisor\w*|baselines?)\b", re.I)
BARE_FIX = re.compile(r"^\W*(fix(es|ed)?|bug ?fix(es)?|fixup|hotfix)\W*$", re.I)  # no information at all
NON_BUG_SCOPE = re.compile(r"^fix\((tests?|ci|docs?|build|deps|lint|e2e|a11y|ui|style|i18n)\)", re.I)
FEATURE_TYPE = re.compile(r"^(feat|feature|refactor|perf|chore|docs|ci|build|test)(\(.*?\))?!?:|^\[(enhancement|feature|refactor|docs?)\]", re.I)
MAX_PRS_PER_FIX = 5  # a fix blaming more agent PRs than this is a tangled change: ignored for labels
REVERT_MSG = re.compile(r"This reverts commit ([0-9a-f]{7,40})", re.I)
NON_CODE = re.compile(r"(\.(md|mdx|rst|txt|adoc|lock|snap|svg|png|jpe?g|gif|ico|csv)$)"
                      r"|(^|/)(docs?|[\w-]*-docs|tests?|__tests__|spec|e2e|fixtures?|examples?|samples?|demos?|i18n|locales?|translations?"
                      r"|vendor|third_party|node_modules|dist|generated|__generated__"
                      r"|\.github|\.circleci|\.vscode)/"
                      r"|(_test|\.test|\.spec)\.|(^|/)(test_[^/]*|\.gitlab-ci\.yml|CHANGES[^/]*|CHANGELOG[^/]*)$"
                      r"|\.min\.(js|css)$|\.pb\.go$|_pb2(_grpc)?\.py$|\.g\.dart$|\.generated\.\w+$|\.designer\.cs$"
                      r"|(^|/)(package-lock\.json|npm-shrinkwrap\.json|pnpm-lock\.yaml|go\.sum|pyproject\.toml|generated\.\w+)$"
                      r"|(^|/)benchmarks?/.*\.json$", re.I)
COSMETIC = re.compile(r"\b(typos?|spelling|lint(ing)?|format(ting)?|whitespace|wording|grammar|comments?|docblocks?|docstrings?|jsdoc"
                      r"|typing|type hints?|annotations?"
                      r"|mypy|pyright|ruff|flake8|pylint|eslint|prettier|isort|stylelint|clippy|tsc)\b", re.I)
NEGATIVE_RULES = [("NON_FIX_TYPE", NON_FIX_TYPE), ("COSMETIC", COSMETIC), ("NON_BUG_FIX", NON_BUG_FIX),
                  ("NON_BUG_SCOPE", NON_BUG_SCOPE), ("BARE_FIX", BARE_FIX)]  # a fix_message must match none of these


def git(path, *args, timeout=1800):
    return subprocess.run(["git", "-C", path, *args], capture_output=True, text=True,
                          timeout=timeout, errors="replace").stdout


MAX_REPO_MB = int(os.environ.get("MAX_REPO_MB", 1500))  # larger repos are deferred to a separate one-worker run
CLONE_TIMEOUT = int(os.environ.get("CLONE_TIMEOUT", 3600))


class Deferred(Exception):
    """Repo too large for the main run; mined later with MINE_LARGE=1 (see docs/DISTRIBUTED_MINING.md)."""


def repo_size_mb(full_name, token):
    """Size GitHub reports for the repo (all branches, so an upper bound for the clone); None if unknown."""
    try:
        r = requests.get(f"https://api.github.com/repos/{full_name}", timeout=30,
                         headers={"Authorization": f"bearer {token}"} if token else {})
        return r.json().get("size", 0) / 1024 if r.status_code == 200 else None
    except (requests.RequestException, ValueError):
        return None


def clone(full_name, dest):
    """v4.5: stderr goes to a file and a timeout kills the whole process tree. subprocess.run(timeout=) on Windows killed
    only git.exe; its helpers (git-remote-https, index-pack) kept the pipes open and the worker hung for hours."""
    with tempfile.TemporaryFile() as err:
        p = subprocess.Popen(["git", "-c", "core.longpaths=true", "clone", "--quiet", "--no-checkout", "--single-branch",
                              f"https://github.com/{full_name}.git", dest], stdout=subprocess.DEVNULL, stderr=err)
        try:
            rc = p.wait(timeout=CLONE_TIMEOUT)
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
            else:
                p.kill()
            p.wait()
            raise RuntimeError(f"clone timed out after {CLONE_TIMEOUT}s")
        if rc != 0:
            err.seek(0)
            raise RuntimeError(f"clone failed: {err.read().decode(errors='replace').strip()[:200]}")


def dump_commits(path, repo_id):
    """Whole history of the default branch: one row per commit, one row per (commit, file)."""
    out = git(path, "log", "--format=%x1e%H%x1f%an%x1f%ae%x1f%ct%x1f%P%x1f%B%x1d", "--numstat", "--no-renames", "--diff-merges=first-parent")
    commits, files = [], []
    for block in out.split("\x1e")[1:]:
        head, _, stats = block.partition("\x1d")
        parts = head.split("\x1f", 5)
        if len(parts) != 6 or not re.fullmatch(r"[0-9a-f]{40}", parts[0].strip()):
            continue  # malformed record (e.g. control characters inside a commit message)
        sha, name, email, date, parents, body = parts
        sha = sha.strip()
        commits.append(dict(repo_id=repo_id, sha=sha, author=name, email=email,
                            committed_at=date.strip(),  # UNIX seconds (%ct); parsed in bulk below
                            is_merge=len(parents.split()) > 1, message=body.strip()))
        for line in stats.strip().splitlines():
            parts = line.split("\t", 2)
            if len(parts) == 3:
                add, dele, p = parts
                files.append(dict(repo_id=repo_id, sha=sha, path=p,
                                  added=int(add) if add.isdigit() else None,
                                  deleted=int(dele) if dele.isdigit() else None))
    if not commits:  # git log died (e.g. out of memory) or the clone is empty; fail loudly instead of a KeyError later
        raise RuntimeError("git log returned no commits")
    cdf = pd.DataFrame(commits)
    # A commit date can be unusable: minsky carries a committer timezone of +325243:31, and a stored
    # timestamp can fall outside pandas' 1677-2262 range. Coerce to NaT rather than losing the repo --
    # NaT compares False in the fix-candidate window (see find_bug_fixes), so such a commit is never
    # counted as dated evidence, and PR landing matches on sha, not on date.
    cdf["committed_at"] = pd.to_datetime(pd.to_numeric(cdf.committed_at, errors="coerce"),
                                         unit="s", utc=True, errors="coerce")
    undated = int(cdf.committed_at.isna().sum())
    if undated:
        print(f"  WARNING: {undated} of {len(cdf)} commits have an unusable committer date; "
              f"they cannot serve as dated bug-fix evidence", flush=True)
    return cdf, pd.DataFrame(files)


def find_landing(commits, targets):
    """Match each merged agent PR to the commit that landed on the default branch."""
    shas = set(commits.sha)
    subj = commits.assign(subject=commits.message.str.split("\n").str[0])
    rows = []
    for t in targets.itertuples():
        sha, how = None, "unmatched"
        if isinstance(t.merge_sha, str) and t.merge_sha in shas:
            sha, how = t.merge_sha, "timeline_merge_sha"
        else:
            n = int(t.number)
            hit = subj[subj.subject.str.contains(rf"\(#{n}\)\s*$", regex=True)]
            if hit.empty:
                hit = subj[subj.subject.str.contains(rf"^Merge pull request #{n}\b", regex=True)]
            if not hit.empty:
                sha, how = hit.sha.iloc[-1], "message_pr_number"
        rows.append(dict(pr_id=t.pr_id, repo_id=t.repo_id, number=t.number, agent=t.agent,
                         merged_at=t.merged_at, landed_sha=sha, match_method=how))
    return pd.DataFrame(rows)


def pr_commit_map(path, commits, landing, pr_commits=None):
    """sha -> pr_id for every commit an agent PR brought to the default branch.
    Squash: the landed commit. Merge commit: the merge plus its branch commits (M^1..M^2).
    v4.5, with the PR's own commits from AIDev (pr_commits: pr_id, sha, subject): any of them found in history as is, and
    rebase merges -- the landed commit carries one of the PR's commit subjects, so walk back along the first parent
    while the subjects keep matching the PR's commits (before v4.5 only the last rebased commit was mapped)."""
    merges = set(commits.sha[commits.is_merge])
    shas = set(commits.sha)
    subject = dict(zip(commits.sha, commits.message.str.split("\n").str[0].str.strip()))
    own = {} if pr_commits is None else {k: g for k, g in pr_commits.groupby("pr_id")}
    rows = []
    for l in landing.dropna(subset=["landed_sha"]).itertuples():
        mapped = {l.landed_sha}
        if l.landed_sha in merges:
            mapped |= set(git(path, "rev-list", f"{l.landed_sha}^1..{l.landed_sha}^2").split())
        g = own.get(l.pr_id)
        if g is not None:
            mapped |= set(g.sha) & shas
            pr_subjects = set(g.subject.fillna("").str.strip())
            if len(g) > 1 and l.landed_sha not in merges and subject.get(l.landed_sha) in pr_subjects:
                for s in git(path, "rev-list", "--first-parent", f"--max-count={len(g)}", l.landed_sha).split()[1:]:
                    if subject.get(s) not in pr_subjects:
                        break
                    mapped.add(s)
        rows += [dict(repo_id=l.repo_id, pr_id=l.pr_id, sha=s) for s in sorted(mapped)]
    return pd.DataFrame(rows, columns=["repo_id", "pr_id", "sha"])


def fetch_bug_issues(full_name, repo_id, token):
    """Closed issues whose label looks like a bug, with the commit/PR that closed them (GitHub GraphQL)."""
    if not token:
        return pd.DataFrame(columns=["repo_id", "issue_number", "labels", "closed_at", "closer_sha"])
    owner, name = full_name.split("/", 1)
    h = {"Authorization": f"bearer {token}"}

    def gql(q, v):
        for attempt in range(5):
            r = requests.post("https://api.github.com/graphql", json={"query": q, "variables": v}, headers=h, timeout=60)
            if r.status_code == 200 and "errors" not in r.json():
                rem = int(r.headers.get("x-ratelimit-remaining", 100))
                if rem < 50:  # wait for the hourly reset
                    time.sleep(max(0, int(r.headers.get("x-ratelimit-reset", time.time() + 60)) - time.time()) + 5)
                return r.json()["data"]
            time.sleep(10 * (attempt + 1))
        raise RuntimeError(f"GraphQL failed for {full_name}: {r.status_code} {r.text[:200]}")

    labels = gql("""query($o:String!,$n:String!){repository(owner:$o,name:$n){labels(first:100){nodes{name}}}}""",
                 {"o": owner, "n": name})["repository"]["labels"]["nodes"]
    bug_labels = [l["name"] for l in labels if BUG_LABEL.search(l["name"])]
    if not bug_labels:
        return pd.DataFrame(columns=["repo_id", "issue_number", "labels", "closed_at", "closer_sha"])
    q = """query($o:String!,$n:String!,$l:[String!],$a:String){repository(owner:$o,name:$n){
      issues(first:100,after:$a,states:CLOSED,labels:$l){pageInfo{hasNextPage endCursor}
        nodes{number closedAt labels(first:10){nodes{name}}
          timelineItems(itemTypes:[CLOSED_EVENT],first:1){nodes{... on ClosedEvent{closer{
            ... on Commit{oid} ... on PullRequest{mergeCommit{oid}}}}}}}}}}"""
    rows, after = [], None
    while True:
        d = gql(q, {"o": owner, "n": name, "l": bug_labels, "a": after})["repository"]["issues"]
        for n in d["nodes"]:
            closer = ((n["timelineItems"]["nodes"] or [{}])[0] or {}).get("closer") or {}
            sha = closer.get("oid") or (closer.get("mergeCommit") or {}).get("oid")
            rows.append(dict(repo_id=repo_id, issue_number=n["number"], closed_at=n["closedAt"],
                             labels=",".join(x["name"] for x in n["labels"]["nodes"]), closer_sha=sha))
        if not d["pageInfo"]["hasNextPage"]:
            break
        after = d["pageInfo"]["endCursor"]
    return pd.DataFrame(rows, columns=["repo_id", "issue_number", "labels", "closed_at", "closer_sha"])  # columns even when empty


def find_bug_fixes(commits, files, landing, issues, pr_map):
    """Bug-fix commits within the window after agent PRs, touching files those PRs changed.
    szz_needed: the fix touches a code file that an agent PR changed in the WINDOW_DAYS before it
    (only those fixes can produce a label, so SZZ skips the rest). v4.5: files of every commit the PR brought in
    (pr_map), not only of the landed commit."""
    landed = landing.dropna(subset=["landed_sha"])
    if landed.empty:
        return pd.DataFrame(columns=FIX_COLS)
    files_by_sha = files.groupby("sha").path.agg(set).to_dict()  # one lookup per commit, not a scan
    merged = {r.landed_sha: pd.Timestamp(r.merged_at).tz_localize("UTC") for r in landed.itertuples()}
    pr_time = {r.pr_id: pd.Timestamp(r.merged_at).tz_localize("UTC") for r in landed.itertuples()}
    agent_file_times = {}  # file -> merge times of agent PRs that changed it
    for sha, t in ((m.sha, pr_time[m.pr_id]) for m in pr_map.itertuples() if m.pr_id in pr_time):
        for p in files_by_sha.get(sha, ()):
            agent_file_times.setdefault(p, []).append(t)
            agent_file_times.setdefault("name:" + p.rsplit("/", 1)[-1], []).append(t)  # survives directory moves
    start = min(merged.values())
    end = max(merged.values()) + timedelta(days=WINDOW_DAYS)
    issue_fix = dict(zip(issues.closer_sha, issues.issue_number)) if len(issues) else {}
    # merge commits are skipped as fixes, except when they closed a bug-labeled issue (merge-commit repos)
    cand = commits[(commits.committed_at > start) & (commits.committed_at <= end)
                   & (~commits.is_merge | commits.sha.isin(issue_fix.keys()))]
    window = timedelta(days=WINDOW_DAYS)
    rows = []
    for c in cand.itertuples():
        touched = files_by_sha.get(c.sha, set())
        if not touched & agent_file_times.keys():
            continue
        code_files = [p for p in touched if not NON_CODE.search(p)]
        subject = c.message.split("\n")[0]
        # v4.4.1: commits the message rules reject are still mined (SZZ cannot be rerun without re-cloning), with
        # filtered_by = the rule that rejects them; build_labels drops them, so the raw labels are those of v4.4
        rejected_by = next((name for name, rule in NEGATIVE_RULES if rule.search(subject)), None)
        if c.sha in issue_fix and not FEATURE_TYPE.search(subject):
            evidence, filtered_by = "bug_issue", None
        elif FIX_MSG.search(subject) and rejected_by is None:
            evidence, filtered_by = "fix_message", None
        elif c.sha in issue_fix:
            evidence, filtered_by = "bug_issue", "FEATURE_TYPE"
        elif FIX_MSG.search(subject):
            evidence, filtered_by = "fix_message", rejected_by
        else:
            continue
        szz_needed = any(c.committed_at - window <= t < c.committed_at for p in code_files
                         for t in agent_file_times.get(p, []) + agent_file_times.get("name:" + p.rsplit("/", 1)[-1], []))
        rows.append(dict(repo_id=c.repo_id, fix_sha=c.sha, fixed_at=c.committed_at, evidence=evidence,
                         issue_number=issue_fix.get(c.sha), non_code_only=len(code_files) == 0,
                         szz_needed=szz_needed, subject=subject[:200], filtered_by=filtered_by))
    return pd.DataFrame(rows, columns=FIX_COLS)


SZZ_COLS = ["repo_id", "fix_sha", "inducing_sha", "path", "inducing_pr_id"]
EVIDENCE_COLS = ["repo_id", "fix_sha", "inducing_sha", "path", "inducing_pr_id", "n_blamed", "n_deleted", "lines_json", "pr_file_diff"]
FIX_DIFF_COLS = ["repo_id", "fix_sha", "path", "diff"]
FIX_COLS = ["repo_id", "fix_sha", "fixed_at", "evidence", "issue_number", "non_code_only", "szz_needed", "subject", "filtered_by"]
REVERT_COLS = ["repo_id", "revert_sha", "reverted_sha", "reverted_at"]
MAX_DIFF_CHARS = 50000  # evidence diffs are truncated (v4.4: 6000 hid every blamed line in ~9% of links)


def run_szz(path, fixes, pr_map, merges):
    """MA-SZZ (see ma_szz.py): blame the code lines each fix deleted/modified, skipping meta-changes.

    Also returns the evidence behind every link to an agent PR (labels do not use it; it is kept so links can be
    checked or filtered later without re-mining): the fix's deleted lines blamed to the PR, what the PR did to each
    of them (added a new line, or modified an older one: the old text), the PR's diff of that file, and the fix's diff."""
    from ma_szz import MetaChanges, find_bic, what_commit_did, _git
    meta = MetaChanges(path, merges)
    agent = dict(zip(pr_map.sha, pr_map.pr_id))
    rows, ev_rows, diff_rows = [], [], []
    failed = dict(szz_failed=0, evidence_failed=0)  # reported in the manifest, so the loss is known
    for f in fixes[fixes.szz_needed.astype(bool)].itertuples():
        detail = {}
        try:
            origins = find_bic(path, f.fix_sha, meta, keep_file=lambda p: not NON_CODE.search(p), detail=detail)
        except Exception:
            failed["szz_failed"] += 1
            continue
        for file, shas in origins.items():
            for s in shas:
                rows.append(dict(repo_id=f.repo_id, fix_sha=f.fix_sha, inducing_sha=s, path=file,
                                 inducing_pr_id=agent.get(s)))
        try:  # evidence for agent links only; never allowed to break mining
            agent_files = set()
            n_del = detail.pop("_deleted", {})
            for (file, s), recs in detail.items():
                if agent.get(s) is None:
                    continue
                agent_files.add(file)
                did = {}
                for of in {r["orig_file"] for r in recs}:
                    for L, v in what_commit_did(path, s, of, [r["orig_line"] for r in recs if r["orig_file"] == of]).items():
                        did[(of, L)] = v
                lines = [dict(fix_line=r["line"], text=r["text"][:300], pr_file=r["orig_file"], pr_line=r["orig_line"],
                              pr_action=did.get((r["orig_file"], r["orig_line"]), ("unknown", []))[0],
                              pr_before=[t[:300] for t in did.get((r["orig_file"], r["orig_line"]), ("unknown", []))[1][:10]])
                         for r in sorted(recs, key=lambda r: r["line"])]
                pr_diff = "".join(_git(path, "show", "-w", "-U2", "--no-color", "--format=", s, "--", of)
                                  for of in sorted({r["orig_file"] for r in recs}))
                ev_rows.append(dict(repo_id=f.repo_id, fix_sha=f.fix_sha, inducing_sha=s, path=file, inducing_pr_id=agent[s],
                                    n_blamed=len(recs), n_deleted=n_del.get(file), lines_json=json.dumps(lines, ensure_ascii=False),
                                    pr_file_diff=pr_diff[:MAX_DIFF_CHARS]))
            for file in agent_files:  # whole enclosing functions (-W); merge fixes diffed against the first parent
                d = _git(path, "show", "-w", "-W", "--no-color", "--format=", "--diff-merges=first-parent", f.fix_sha, "--", file)
                diff_rows.append(dict(repo_id=f.repo_id, fix_sha=f.fix_sha, path=file, diff=d[:MAX_DIFF_CHARS]))
        except Exception:
            failed["evidence_failed"] += 1
    return (pd.DataFrame(rows, columns=SZZ_COLS), pd.DataFrame(ev_rows, columns=EVIDENCE_COLS),
            pd.DataFrame(diff_rows, columns=FIX_DIFF_COLS), failed)


def find_reverts(commits):
    rows = []
    for c in commits.itertuples():
        m = REVERT_MSG.search(c.message)
        if m:
            rows.append(dict(repo_id=c.repo_id, revert_sha=c.sha, reverted_sha=m.group(1), reverted_at=c.committed_at))
    return pd.DataFrame(rows, columns=REVERT_COLS)


TYPES = {"n_blamed": "Int64", "n_deleted": "Int64", "repo_id": "int64", "pr_id": "int64", "inducing_pr_id": "Int64", "issue_number": "Int64",
         "non_code_only": "boolean", "szz_needed": "boolean", "fixed_at": "datetime64[ns, UTC]", "reverted_at": "datetime64[ns, UTC]"}


def save(df, table, repo_id, out="data/mined"):
    os.makedirs(f"{out}/{table}", exist_ok=True)
    df = df.astype({c: TYPES.get(c, "string") for c in df.columns if df.empty or c in TYPES})
    df.to_parquet(f"{out}/{table}/{repo_id}.parquet", index=False)


def mine(repo_id, full_name, targets, clone_dir, token, pr_commits=None):
    size = repo_size_mb(full_name, token)
    if size is not None and size > MAX_REPO_MB and not os.environ.get("MINE_LARGE"):
        raise Deferred(f"{size:.0f} MB on GitHub (limit {MAX_REPO_MB} MB)")
    clone(full_name, clone_dir)
    commits, files = dump_commits(clone_dir, repo_id)
    landing = find_landing(commits, targets)
    try:
        issues = fetch_bug_issues(full_name, repo_id, token)
        issue_status = "ok" if token else "no_token"
    except Exception as e:  # keep mining with fix-message evidence only
        issues = pd.DataFrame(columns=["repo_id", "issue_number", "labels", "closed_at", "closer_sha"])
        issue_status = f"failed: {str(e)[:120]}"
    pr_map = pr_commit_map(clone_dir, commits, landing, pr_commits)
    fixes = find_bug_fixes(commits, files, landing, issues, pr_map)
    if len(fixes):
        links, evidence, fix_diffs, failed = run_szz(clone_dir, fixes, pr_map, commits.sha[commits.is_merge])
    else:
        links, evidence, fix_diffs, failed = (pd.DataFrame(columns=SZZ_COLS), pd.DataFrame(columns=EVIDENCE_COLS),
                                              pd.DataFrame(columns=FIX_DIFF_COLS), dict(szz_failed=0, evidence_failed=0))
    reverts = find_reverts(commits)
    for name, df in [("commits", commits), ("commit_files", files), ("pr_landing", landing), ("pr_commit_map", pr_map), ("issues", issues),
                     ("bug_fixes", fixes), ("szz_links", links), ("szz_evidence", evidence), ("szz_fix_diffs", fix_diffs),
                     ("reverts", reverts)]:
        save(df, name, repo_id)
    return dict(issue_status=issue_status, commits=len(commits), landed=int(landing.landed_sha.notna().sum()), prs=len(landing),
                pr_commits_mapped=len(pr_map),
                bug_issues=len(issues), fixes=int(fixes.filtered_by.isna().sum()), fixes_filtered=int(fixes.filtered_by.notna().sum()),
                agent_links=int(links.inducing_pr_id.notna().sum()) if len(links) else 0, **failed)
