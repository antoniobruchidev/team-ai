"""TeamAI promises Python 3.11 (pyproject.toml), but is developed on a newer one. This finds what 3.11 cannot
run in the code that ships, without needing a 3.11 to try it on: Debian 12 has 3.11, and one f-string
is enough to stop TeamAI there.

Three looks: the grammar, by ast; f-strings, which ast accepts in their newer form whatever version it is
asked for; and the library calls that are newer, from the list below, which is not complete."""
import ast
import io
import subprocess
import sys
import tokenize
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
OLDEST = (3, 11)

# New in 3.12 or later. Names that other things have too, such as Path.walk (ast.walk), cannot be listed.
NEWER_KEYWORDS = {"onexc", "walk_up", "delete_on_close", "case_sensitive", "recurse_symlinks", "eager_start"}
NEWER_NAMES = {"batched", "override", "get_protocol_members", "is_protocol", "TypeIs", "ReadOnly", "NoDefault",
               "TypeAliasType", "get_original_bases", "eager_task_factory", "create_eager_task_factory",
               "markcoroutinefunction", "sumprod", "binomialvariate", "is_junction", "full_match", "from_uri",
               "process_cpu_count", "QueueShutDown", "PythonFinalizationError", "uuid7", "Buffer"}
STANDARD = {"itertools", "typing", "types", "asyncio", "inspect", "math", "random", "os", "pathlib", "uuid",
            "collections.abc", "queue", "builtins"}


def newer_than_oldest(source: str) -> list[str]:
    """What Python 3.11 would refuse or not find, as 'line: what'."""
    try:
        tree = ast.parse(source, feature_version=OLDEST)
    except SyntaxError as error:
        return [f"{error.lineno}: {error.msg}"]
    return _newer_fstrings(source) + _newer_calls(tree)


def _newer_fstrings(source: str) -> list[str]:
    """Before 3.12 an f-string was one string to the tokenizer: it ended at the first quote like its own,
    and what is between { and } could hold no backslash, no comment, and no line break unless in triple quotes."""
    found, open_strings = [], []
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        kind, line = token.type, token.start[0]
        if kind == tokenize.FSTRING_START:
            if any(quote in token.string for quote in open_strings):
                found.append(f"{line}: an f-string inside another one with the same quotes")
            open_strings.append(token.string.lstrip("rRfFbBuU"))
        elif kind == tokenize.FSTRING_END:
            open_strings.pop()
        elif open_strings and kind != tokenize.FSTRING_MIDDLE:  # inside the braces
            if any(quote in token.string for quote in open_strings):
                found.append(f"{line}: the f-string's own quotes inside its braces")
            if "\\" in token.string:
                found.append(f"{line}: a backslash inside the braces of an f-string")
            if kind == tokenize.COMMENT:
                found.append(f"{line}: a comment inside the braces of an f-string")
            if kind == tokenize.NL and any(len(quote) == 1 for quote in open_strings):
                found.append(f"{line}: a line break inside the braces of an f-string")
    return found


def _newer_calls(tree: ast.AST) -> list[str]:
    guarded = {id(inner) for node in ast.walk(tree) if isinstance(node, ast.If) and "version_info" in ast.dump(node.test)
               for inner in ast.walk(node)}
    found = []
    for node in ast.walk(tree):
        if id(node) in guarded:
            continue
        if isinstance(node, ast.Call):
            found += [f"{node.lineno}: {word.arg}=" for word in node.keywords if word.arg in NEWER_KEYWORDS]
        elif isinstance(node, ast.ImportFrom) and node.module in STANDARD:
            found += [f"{node.lineno}: {node.module}.{name.name}" for name in node.names if name.name in NEWER_NAMES]
        elif isinstance(node, ast.Attribute) and node.attr in NEWER_NAMES and isinstance(node.value, ast.Name) \
                and node.value.id in STANDARD:
            found.append(f"{node.lineno}: {node.value.id}.{node.attr}")
    return found


def shipped() -> list[Path]:
    """Everything in the repository but the tests: an install is a clone of it."""
    listed = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "*.py"], cwd=REPO,
                            capture_output=True, text=True)
    names = listed.stdout.split("\0") if listed.returncode == 0 else \
        [str(file.relative_to(REPO)) for folder in ("backend/app", "scripts") for file in (REPO / folder).rglob("*.py")]
    return [REPO / name for name in names if name and "/tests/" not in name and (REPO / name).is_file()]


@pytest.mark.skipif(sys.version_info < (3, 12), reason="this Python refuses such code by itself")
def test_the_code_that_ships_runs_on_python_3_11():
    files = shipped()
    assert len(files) > 200
    found = [f"{file.relative_to(REPO)}:{problem}" for file in files
             for problem in newer_than_oldest(file.read_text(encoding="utf-8"))]
    assert not found, "\n" + "\n".join(found)


@pytest.mark.skipif(sys.version_info < (3, 12), reason="this Python refuses such code by itself")
@pytest.mark.parametrize("source", [
    '''f"{d["a"]}"''', '''f"{f"{x}"}"''', """f'{d['a']}'""", r'''f"{'\n'.join(x)}"''', 'f"""{x # why\n}"""',
    'f"{\nx}"', '''f"{x:{d["a"]}}"''', '''rf"{d["a"]}"''', '''f\'\'\'{\'\'\'a\'\'\'}\'\'\'''',
    "type A = int", "def f[T](x: T): ...", "class A[T]: ...",
    "import shutil\nshutil.rmtree(x, onexc=y)", "from itertools import batched", "import itertools\nitertools.batched(x, 2)"])
def test_it_sees_what_python_3_11_refuses(source):
    assert newer_than_oldest(source)


@pytest.mark.parametrize("source", [
    '''f"{d['a']}"''', '''f"{x!r:>{width}}\\n"''', '''f"{x}" "\\n" f"{y}"''', 'f"""{d["a"]}\n{\nx}"""', '''f"{{{x}}}"''',
    '''f"{f'{x}'}"''', '''g(f"{x}", "a")''', '''f"{x}" \\\n  f"{y}"''',
    "import sys\nif sys.version_info >= (3, 12):\n    rmtree(x, onexc=y)\nelse:\n    rmtree(x, onerror=y)"])
def test_it_accepts_what_python_3_11_accepts(source):
    assert not newer_than_oldest(source)
