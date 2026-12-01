from contextlib import chdir
from dataclasses import dataclass
from pathlib import Path
import sys
import time

import pytest
from brei.lazy import Phony
from brei.program import Program, resolve_tasks
from brei.task import Task
from brei.utility import stat
from brei.errors import HelpfulUserError


@dataclass
class LoomTest:
    script: str
    post_state: list[tuple[str, str]]


hello_world = LoomTest("""
[[task]]
name = "all"
requires = ["hello.txt"]

[[task]]
stdout = "hello.txt"
script = "echo 'Hello, World'"
""", [ ("hello.txt", "Hello, World") ])


include = LoomTest("""
include = [
    "generated_wf.toml"
] 

[[task]]
stdout = "generated_wf.toml"
runner = "python"
script = '''
print(\"\"\"
[[task]]
stdout = "hello.txt"
script = "echo 'Hello, World'"
\"\"\")
'''

[[task]]
name = "all"
requires = ["hello.txt"]
""", [ ("hello.txt", "Hello, World") ])


template = LoomTest("""
[template.echo]
stdout = "${stdout}"
runner = "python"
script = '''
print("${text}")
'''

[[task]]
name = "all"
requires = ["hello.txt"]

[[call]]
template = "echo"
args = { stdout = "hello.txt", text = "Hello, World" }
""", [ ("hello.txt", "Hello, World") ])


rot_13 = LoomTest("""
[[task]]
stdout = "secret.txt"
runner = "python"
script = \"\"\"
print("Uryyb, Jbeyq!")
\"\"\"

[template.rot13]
stdout = "${stdout}"
stdin = "${stdin}"
script = "tr a-zA-Z n-za-mN-ZA-M"

[[call]]
template = "rot13"
  [call.args]
  stdin = "secret.txt"
  stdout = "hello.txt"

[[task]]
name = "all"
requires = ["hello.txt"]
""", [ ("hello.txt", "Hello, World!") ])


templated_task = LoomTest("""
[environment]
msg = "Hello, World!"

[[task]]
stdout = "hello.txt"
script = "echo '${msg}'"

[[task]]
name = "all"
requires = ["hello.txt"]
""", [("hello.txt", "Hello, World!")])


variable_stdout = LoomTest("""
[template.echo]
script = "echo '${text}'"
stdout = "${stdout}"

[[call]]
template = "echo"
  [call.args]
  text = "Hello, World!"
  stdout = "var(msg)"

[[task]]
script = "cat"
stdin = "var(msg)"
stdout = "hello.txt"

[[call]]
template = "echo"
  [call.args]
  text = "goodbye.txt"
  stdout = "var(file_name)"

[[task]]
script = "cat"
stdin = "var(msg)"
stdout = "${file_name}"

[[task]]
name = "all"
requires = ["hello.txt", "${file_name}"]
""", [("hello.txt", "Hello, World!"), ("goodbye.txt", "Hello, World!")])


array_call = LoomTest("""
[template.echo]
script = "echo '${a}${b}'"
stdout = "${pre}-${a}-${b}"

[[call]]
template = "echo"
collect = "inner"
  [call.args]
  pre = "zip"
  a = ["1", "2", "3"]
  b = ["a", "b", "c"]

[[call]]
template = "echo"
join = "outer"
collect = "outer"
  [call.args]
  pre = "prod"
  a = ["1", "2"]
  b = ["a", "b"]

[[task]]
name = "all"
requires = ["#inner", "#outer"]
""", [("zip-1-a", "1a"), ("zip-2-b", "2b"), ("zip-3-c", "3c"),
      ("prod-1-a", "1a"), ("prod-1-b", "1b"), ("prod-2-a", "2a"), ("prod-2-b", "2b")])


force_run = """
[[task]]
name = "forced"
force = true
creates = ["forced.txt"]
script = "touch forced.txt"

[[task]]
name = "unforced"
force = false
creates = ["unforced.txt"]
script = "touch unforced.txt"

[[task]]
name = "all"
requires = ["#forced", "#unforced"]
"""

@pytest.mark.asyncio
async def test_forcing(tmp_path):
    with chdir(tmp_path):
        src = Path("brei.toml")
        src.write_text(force_run)
        prg = Program.read(src)
        db = await resolve_tasks(prg)
        await db.run(Phony("all"), db=db)

        p1, p2 = Path("forced.txt"), Path("unforced.txt")
        assert p1.exists() and p2.exists()
        s1 = stat(p1)
        s2 = stat(p2)
        
        time.sleep(0.01)
        db.reset()
        await db.run(Phony("all"), db=db)
        assert stat(p1) > s1
        assert not stat(p2) > s2


@pytest.mark.parametrize("test", [hello_world, include, template, rot_13, templated_task, variable_stdout, array_call])
@pytest.mark.asyncio
async def test_loom(tmp_path, test):
    with chdir(tmp_path):
        src = Path("brei.toml")
        src.write_text(test.script)
        prg = Program.read(src)
        db = await resolve_tasks(prg)

        await db.run(Phony("all"), db=db)

        for (tgt, content) in test.post_state:
            tgt = Path(tgt)
            assert tgt.exists()
            assert tgt.read_text().strip() == content.strip()



failing = """
[[task]]
stdout = "runner.txt"
runner = "python"
script = '''
import sys
print("partial output")
sys.exit(3)
'''

[[task]]
stdout = "oneliner.txt"
script = "python -c 'import sys; sys.exit(4)'"
"""


@pytest.mark.parametrize("target", ["runner.txt", "oneliner.txt"])
@pytest.mark.asyncio
async def test_failing_command(tmp_path, target):
    with chdir(tmp_path):
        src = Path("brei.toml")
        src.write_text(failing)
        db = await resolve_tasks(Program.read(src))

        result = await db.run(Path(target), db=db)
        assert not result
        # The target may be written partially; it should be built again.
        assert Path(target) not in db.history


list_names = """
[[task]]
stdout = "listvar(names)"
script = '''python -c 'print("a"); print(""); print("b")' '''
"""

splice_call = list_names + """
[template.write]
stdout = "out-${name}.txt"
script = '''python -c 'print("${name}")' '''

[[call]]
template = "write"
collect = "outs"
args = { name = ["splice(names)", "c"] }

[[task]]
name = "all"
requires = ["#outs"]
"""


@pytest.mark.asyncio
async def test_splice_call(tmp_path):
    with chdir(tmp_path):
        src = Path("brei.toml")
        src.write_text(splice_call)
        db = await resolve_tasks(Program.read(src))
        assert await db.run(Phony("all"), db=db)
        for name in "abc":
            assert Path(f"out-{name}.txt").read_text().strip() == name
        assert not Path("out-.txt").exists()


splice_requires = """
[[task]]
stdout = "listvar(inputs)"
script = '''python -c 'print("in-1.txt"); print("in-2.txt")' '''

[[task]]
stdout = "summary.txt"
requires = ["splice(inputs)"]
script = '''python -c 'print(open("in-1.txt").read() + open("in-2.txt").read())' '''
"""


@pytest.mark.asyncio
async def test_splice_requires(tmp_path):
    with chdir(tmp_path):
        src = Path("brei.toml")
        src.write_text(splice_requires)
        Path("in-1.txt").write_text("1")
        Path("in-2.txt").write_text("2")
        db = await resolve_tasks(Program.read(src))
        assert await db.run(Path("summary.txt"), db=db)
        assert Path("summary.txt").read_text().strip() == "12"

        time.sleep(0.01)
        Path("in-2.txt").write_text("3")
        db.reset()
        assert await db.run(Path("summary.txt"), db=db)
        assert Path("summary.txt").read_text().strip() == "13"


@pytest.mark.asyncio
async def test_splice_empty_list(tmp_path):
    with chdir(tmp_path):
        src = Path("brei.toml")
        src.write_text("""
[[task]]
stdout = "listvar(nothing)"
script = "python -c 'pass'"

[template.write]
stdout = "out-${name}.txt"
script = "python -c 'pass'"

[[call]]
template = "write"
collect = "outs"
args = { name = ["splice(nothing)"] }
""")
        db = await resolve_tasks(Program.read(src))
        assert await db.run(Phony("outs"), db=db)
        assert not list(Path().glob("out-*"))


@pytest.mark.parametrize("workflow, message", [
    (list_names + """
[[task]]
stdout = "x.txt"
script = "python -c 'print(\\"${names}\\")'"
""", "list variable"),
    (list_names + """
[[task]]
stdout = "x.txt"
requires = ["listvar(names)"]
script = "python -c 'pass'"
""", "can only be used as `stdout`"),
    ("""
[[task]]
stdout = "var(name)"
script = "python -c 'print(1)'"

[template.write]
stdout = "out-${name}.txt"
script = "python -c 'pass'"

[[call]]
template = "write"
args = { name = ["splice(name)"] }
""", "needs a list variable"),
    (list_names + """
[template.write]
stdout = "out-${a}-${b}.txt"
script = "python -c 'pass'"

[[call]]
template = "write"
args = { a = ["splice(names)"], b = ["1", "2", "3"] }
""", "same length"),
])
@pytest.mark.asyncio
async def test_list_variable_errors(tmp_path, workflow, message):
    with chdir(tmp_path):
        src = Path("brei.toml")
        src.write_text(workflow)
        with pytest.raises(HelpfulUserError, match=message):
            db = await resolve_tasks(Program.read(src))
            await db.run(Path("x.txt"), db=db)


keep_going_toml = """
[[task]]
name = "fail"
runner = "python"
script = '''
import sys, time
time.sleep(0.1)
sys.exit(3)
'''

[[task]]
name = "slow"
runner = "python"
script = '''
import time
time.sleep(0.5)
'''

[[task]]
stdout = "after.txt"
requires = ["#slow"]
runner = "python"
script = "print('after')"

[[task]]
name = "all"
requires = ["#fail", "after.txt"]
"""


@pytest.mark.parametrize("keep_going", [True, False])
@pytest.mark.asyncio
async def test_keep_going(tmp_path, keep_going):
    with chdir(tmp_path):
        src = Path("brei.toml")
        src.write_text(keep_going_toml)
        db = await resolve_tasks(Program.read(src))
        db.keep_going = keep_going

        result = await db.run(Phony("all"), db=db)
        assert not result
        assert Path("after.txt").exists() == keep_going
