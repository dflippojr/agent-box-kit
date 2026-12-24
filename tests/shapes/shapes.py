#!/usr/bin/env python3
"""Small invented repositories of many kinds, made by code instead of being stored. Stdlib only.

Usage:
  python tests/shapes/shapes.py DIR

Builds every shape this platform can hold under DIR (a new or empty folder) and prints
`name<TAB>path` for each. test_shapes.py builds the same shapes and runs box-bootstrap and
box-audit on them. Git runs with HOME set to DIR/home, so the caller's git config is not read.

Exit codes: 0 built; 2 usage error.

A shape's builder gets an empty folder and returns the repository in it. `args` are bootstrap's
arguments after the profile, `code` the exit it must give, `says` a text its output must hold.
"""
import os
import stat
import subprocess
import sys
from pathlib import Path

SHAPES = {}
CONFIG = """\
[user]
\tname = Shape Maker
\temail = shapes@example.com
[init]
\tdefaultBranch = main
[core]
\tautocrlf = false
[commit]
\tgpgsign = false
[tag]
\tgpgsign = false
[gc]
\tauto = 0
[maintenance]
\tauto = false
[protocol "file"]
\tallow = always
"""
PY = {"pyproject.toml": '[project]\nname = "demo"\nversion = "0.1.0"\n',
      "demo.py": "def add(a, b):\n    return a + b\n",
      "tests/test_demo.py": "from demo import add\n\n\ndef test_add():\n"
                            "    assert add(2, 2) == 4\n",
      "README.md": "# demo\n"}


class Shape:
    def __init__(self, name, build, about, code, says, args, posix):
        self.name, self.build, self.about = name, build, about
        self.code, self.says, self.args, self.posix = code, says, list(args), posix


def shape(name, about, code=0, says="BOOTSTRAP_DONE", args=(), posix=False):
    """Register a builder. `posix`: the shape needs a file system or link Windows lacks."""
    def add(build):
        SHAPES[name] = Shape(name, build, about, code, says, args, posix)
        return build
    return add


def available():
    return [s for s in SHAPES.values() if os.name != "nt" or not s.posix]


def make_home(folder):
    """A HOME whose only content is the git config the shapes need; returns its environment."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / ".gitconfig").write_bytes(CONFIG.encode("utf-8"))
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.pop("XDG_CONFIG_HOME", None)
    env.update(HOME=str(folder), USERPROFILE=str(folder))
    return env


def git(repo, *args):
    p = subprocess.run(["git", "-C", str(repo)] + list(args), stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE)
    if p.returncode:
        raise RuntimeError("git %s: %s" % (" ".join(args), p.stderr.decode("utf-8", "replace")))
    return p.stdout


def put(repo, files):
    for rel, data in files.items():
        path = Path(repo) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)


def commit(repo, message="Start"):
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", message)


def init(repo, files, branch="main"):
    repo.mkdir(parents=True)
    git(repo, "init", "-q")
    git(repo, "symbolic-ref", "HEAD", "refs/heads/%s" % branch)
    put(repo, files)
    commit(repo)
    return repo


# ----- one language each ---------------------------------------------------------------------

@shape("python", "a Python project with tests")
def python(folder):
    return init(folder / "demo", PY)


@shape("node", "npm init's package.json, its test script still the placeholder", 2,
       "detected stack(s) javascript; supported stacks: python")
def node(folder):
    return init(folder / "web", {
        "package.json": '{\n  "name": "web",\n  "version": "1.0.0",\n  "scripts": {\n    "test": '
                        '"echo \\"Error: no test specified\\" && exit 1"\n  }\n}\n',
        "index.js": "module.exports = (a, b) => a + b;\n"})


@shape("go", "a Go module with no tests of its own and a vendored package that has some", 2,
       "detected stack(s) go; supported stacks: python")
def go(folder):
    return init(folder / "svc", {
        "go.mod": "module example.com/svc\n\ngo 1.21\n",
        "main.go": "package main\n\nfunc main() {}\n",
        "vendor/example.com/dep/dep.go": "package dep\n\nfunc One() int { return 1 }\n",
        "vendor/example.com/dep/dep_test.go": "package dep\n\nimport \"testing\"\n\n"
                                              "func TestOne(t *testing.T) {}\n",
        "vendor/example.com/dep/AGENTS.md": "# dep\n\n## Testing\n\nRun its tests.\n"})


@shape("rust", "a Rust crate", 2, "detected stack(s) rust; supported stacks: python")
def rust(folder):
    return init(folder / "crate", {
        "Cargo.toml": '[package]\nname = "crate-demo"\nversion = "0.1.0"\nedition = "2021"\n',
        "src/lib.rs": "pub fn add(a: i32, b: i32) -> i32 {\n    a + b\n}\n",
        "tests/add.rs": "#[test]\nfn adds() {\n    assert_eq!(crate_demo::add(2, 2), 4);\n}\n"})


@shape("java", "a Java project built with Maven", 2,
       "detected stack(s) java; supported stacks: python")
def java(folder):
    return init(folder / "ledger", {
        "pom.xml": "<project>\n  <artifactId>ledger</artifactId>\n</project>\n",
        "src/main/java/demo/Ledger.java": "package demo;\n\nclass Ledger {}\n",
        "src/test/java/demo/LedgerTest.java": "package demo;\n\nclass LedgerTest {}\n"})


# ----- several at once -----------------------------------------------------------------------

MIXED = dict(PY, **{"web/package.json": '{"scripts": {"test": "node --test"}}\n',
                    "web/index.js": "module.exports = 1;\n",
                    "tool/go.mod": "module example.com/tool\n", "tool/main.go": "package main\n"})


@shape("languages", "Python, JavaScript and Go together", 2, "can pass --stack python")
def languages(folder):
    return init(folder / "mixed", MIXED)


@shape("languages-named", "the same, with --stack python", args=["--stack", "python"])
def languages_named(folder):
    return init(folder / "mixed", MIXED)


@shape("monorepo", "Python packages side by side, with a nested AGENTS.md and nested CI")
def monorepo(folder):
    files = {"README.md": "# Many packages\n",
             "services/billing/AGENTS.md": "# billing\n\n## Testing\n\nRun `pytest` here.\n",
             "services/billing/.github/workflows/ci.yml": "on: push\njobs:\n  test:\n"
                                                          "    runs-on: ubuntu-latest\n"}
    for name in ("services/billing", "services/search", "libs/shared"):
        files.update({"%s/%s" % (name, rel): text for rel, text in PY.items()})
    return init(folder / "mono", files)


# ----- little or nothing in it ---------------------------------------------------------------

@shape("docs-only", "Markdown pages, two of them named like a gate", 2, "cannot tell the stack")
def docs_only(folder):
    return init(folder / "handbook", {"README.md": "# Handbook\n", "ci.md": "# What CI is\n",
                                      "ready.md": "# Are you ready?\n",
                                      "pages/start.md": "# Start\n"})


@shape("empty", "git init and nothing else", 3, "has no commits")
def empty(folder):
    repo = folder / "new"
    repo.mkdir()
    git(repo, "init", "-q")
    return repo


@shape("no-commits", "files, some of them staged, and no commit yet", 3, "has no commits")
def no_commits(folder):
    repo = empty(folder)
    put(repo, PY)
    git(repo, "add", "demo.py")
    return repo


@shape("empty-commit", "one commit that holds no file", args=["--stack", "python"])
def empty_commit(folder):
    return init(folder / "blank", {})


# ----- where HEAD is -------------------------------------------------------------------------

@shape("detached", "HEAD on an older commit, main beside it")
def detached(folder):
    repo = init(folder / "demo", PY)
    put(repo, {"demo.py": "def add(a, b):\n    return b + a\n", "later.py": "x = 1\n"})
    commit(repo, "Swap")
    git(repo, "checkout", "-q", "--detach", "HEAD~1")
    return repo


@shape("detached-two", "HEAD detached, and no branch name says which is the default", 2,
       "pass --base")
def detached_two(folder):
    repo = init(folder / "demo", PY, "develop")
    git(repo, "branch", "next")
    git(repo, "checkout", "-q", "--detach")
    return repo


@shape("develop", "the default branch is called develop")
def develop(folder):
    return init(folder / "demo", PY, "develop")


@shape("other-branch", "the owner is on a feature branch with a file of its own")
def other_branch(folder):
    repo = init(folder / "demo", PY)
    git(repo, "checkout", "-q", "-b", "feature")
    put(repo, {"extra.py": "x = 1\n"})
    commit(repo, "Extra")
    return repo


@shape("numbered-branch", "the default branch is called 1.10")
def numbered_branch(folder):
    return init(folder / "demo", PY, "1.10")


@shape("tag-main", "a tag called main on an older commit than the branch main")
def tag_main(folder):
    repo = init(folder / "demo", PY)
    git(repo, "tag", "main")
    put(repo, {"later.py": "x = 1\n"})
    commit(repo, "Later")
    return repo


@shape("clone-dev", "a clone of a remote whose default is main, with only dev checked out", 2,
       "git branch main origin/main")
def clone_dev(folder):
    origin = init(folder / "origin", PY)
    git(origin, "branch", "dev")
    git(folder, "clone", "-q", "-b", "dev", str(origin), "copy")
    return folder / "copy"


@shape("worktree", "a linked worktree; the main checkout holds main")
def worktree(folder):
    repo = init(folder / "demo", PY)
    git(repo, "worktree", "add", "-q", "-b", "side", str(folder / "side"))
    return folder / "side"


@shape("shallow", "a clone that holds only the last commit")
def shallow(folder):
    origin = init(folder / "origin", PY)
    put(origin, {"later.py": "x = 1\n"})
    commit(origin, "Later")
    git(folder, "clone", "-q", "--depth", "1", origin.as_uri(), "copy")
    return folder / "copy"


@shape("sparse", "a sparse checkout without the docs folder that git tracks", 3,
       "not on disk")
def sparse(folder):
    repo = init(folder / "demo", dict(PY, **{"docs/architecture.md": "# Ours\n"}))
    git(repo, "sparse-checkout", "set", "--no-cone", "/*", "!/docs/")
    return repo


# ----- repositories inside it ----------------------------------------------------------------

@shape("submodule", "a submodule called ci")
def submodule(folder):
    other = init(folder / "other", {"run.sh": "echo hello\n"})
    repo = init(folder / "demo", PY)
    git(repo, "submodule", "add", "-q", str(other), "ci")
    commit(repo, "Add the submodule")
    return repo


@shape("submodule-docs", "docs is a submodule", 3, "docs is another repository")
def submodule_docs(folder):
    other = init(folder / "other", {"index.md": "# Pages\n"})
    repo = init(folder / "demo", PY)
    git(repo, "submodule", "add", "-q", str(other), "docs")
    commit(repo, "Add the submodule")
    return repo


@shape("nested-repo", "an untracked repository sits in docs", 3, "docs is another repository")
def nested_repo(folder):
    repo = init(folder / "demo", PY)
    init(repo / "docs", {"index.md": "# Pages\n"})
    return repo


# ----- it has its own ideas ------------------------------------------------------------------

OWN_AGENTS = """\
# AGENTS.md

## Layout

demo.py holds it all.

```sh
# run the tests
pytest
```
"""


@shape("own-setup", "its own AGENTS.md, CI and pull request template in capitals", 1,
       ".github/PULL_REQUEST_TEMPLATE.md")
def own_setup(folder):
    return init(folder / "demo", dict(PY, **{
        "AGENTS.md": OWN_AGENTS,
        ".github/PULL_REQUEST_TEMPLATE.md": "## Summary\n",
        ".github/workflows/ci.yml": "on: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
                                    "    steps:\n      - run: pytest\n"}))


@shape("own-gate-names", "its own scripts/check.py, which is no gate")
def own_gate_names(folder):
    return init(folder / "demo", dict(PY, **{"scripts/check.py": "print('spelling is fine')\n"}))


@shape("no-identity", "git does not know who commits", 3, "bootstrap.py: git commit failed: ")
def no_identity(folder):
    repo = init(folder / "demo", PY)
    git(repo, "config", "user.name", "")
    git(repo, "config", "user.email", "")
    return repo


@shape("dotfiles-ignored", ".gitignore leaves out every dotfile", 1, "is ignored by git")
def dotfiles_ignored(folder):
    repo = init(folder / "demo", PY)
    put(repo, {".gitignore": ".*\n"})
    git(repo, "add", "-f", ".gitignore")
    git(repo, "commit", "-q", "-m", "Ignore dotfiles")
    return repo


@shape("docs-is-a-file", "docs is a file, not a folder", 3, "docs is a file")
def docs_is_a_file(folder):
    return init(folder / "demo", dict(PY, docs="see the wiki\n"))


# ----- names, bytes and permissions ----------------------------------------------------------

@shape("names", "spaces and letters from other alphabets in folder and file names")
def names(folder):
    return init(folder / "木漏れ日 Ærø notes", {
        "pyproject.toml": PY["pyproject.toml"], "два слова.py": "x = 1\n",
        "tests/test_два слова.py": "def test_one():\n    assert True\n",
        "страницы/первая страница.md": "# Ærø\n"})


@shape("name-with-hash", "a folder name that YAML reads as a comment")
def name_with_hash(folder):
    return init(folder / "App #2", PY)


@shape("name-ends-in-space", "a folder name that ends in a space", posix=True)
def name_ends_in_space(folder):
    return init(folder / "demo ", PY)


@shape("windows-text", "CRLF line endings, byte order marks and an AGENTS.md of its own",
       args=["--stack", "python"])
def windows_text(folder):
    files = {rel: text.replace("\n", "\r\n") for rel, text in PY.items()}
    files["AGENTS.md"] = "\ufeff# Testing the demo\r\n\r\nRun `pytest`.\r\n"
    files["tools/package.json"] = '\ufeff{\r\n  "scripts": {"lint": "true"}\r\n}\r\n'
    files[".gitlab-ci.yml"] = "test:\r\n  script:\r\n    - pytest\r\n"
    return init(folder / "demo", files)


@shape("utf16", "an AGENTS.md saved as UTF-16", 3, "AGENTS.md is not UTF-8")
def utf16(folder):
    return init(folder / "demo", dict(PY, **{
        "AGENTS.md": "# AGENTS.md\r\n\r\n## Testing\r\n".encode("utf-16")}))


@shape("read-only", "every file is read-only, its AGENTS.md too", 1, "AGENTS.md is read-only")
def read_only(folder):
    repo = init(folder / "demo", dict(PY, **{"AGENTS.md": "# AGENTS.md\n"}))
    for rel in list(PY) + ["AGENTS.md"]:
        (repo / rel).chmod(stat.S_IREAD)
    return repo


@shape("large", "a 40 MB data file and an AGENTS.md of 300 KB")
def large(folder):
    return init(folder / "demo", dict(PY, **{
        "data/table.csv": b"0123456789,abcdefghi\n" * 2000000,
        "AGENTS.md": "# AGENTS.md\n\n## Notes\n\n" + "One more line of notes.\n" * 13000}))


@shape("hard-link", "CLAUDE.md is a hard link to AGENTS.md", 1, "AGENTS.md has other hard links")
def hard_link(folder):
    repo = init(folder / "demo", dict(PY, **{"AGENTS.md": "# Notes\n", "CLAUDE.md": "# Notes\n"}))
    (repo / "CLAUDE.md").unlink()
    os.link(str(repo / "AGENTS.md"), str(repo / "CLAUDE.md"))
    git(repo, "update-index", "--refresh")
    return repo


@shape("linked-agents", "AGENTS.md is a symlink to CLAUDE.md", 1, "AGENTS.md is a link",
       posix=True)
def linked_agents(folder):
    repo = init(folder / "demo", dict(PY, **{"CLAUDE.md": "# Notes\n"}))
    os.symlink("CLAUDE.md", str(repo / "AGENTS.md"))
    commit(repo, "Link")
    return repo


def main(argv):
    if len(argv) != 1 or argv[0].startswith("-") or (
            Path(argv[0]).exists() and (not Path(argv[0]).is_dir() or os.listdir(argv[0]))):
        print("usage: shapes.py DIR (a new or empty folder)", file=sys.stderr)
        return 2
    sys.stdout.reconfigure(encoding="utf-8")
    root = Path(argv[0]).resolve()
    env = make_home(root / "home")
    os.environ.clear()
    os.environ.update(env)
    for s in available():
        folder = root / s.name
        folder.mkdir()
        print("%s\t%s" % (s.name, s.build(folder)), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
