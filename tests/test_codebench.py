"""The coding bench: a real bug in a throwaway git repo, Sam's own tools, the test decides."""
import json
import re
import shutil
import subprocess

import pytest

from axiom_ai_engine import codebench
from axiom_ai_engine.server import Services

pytestmark = pytest.mark.skipif(not shutil.which("node") or not shutil.which("git"), reason="needs node and git")

TEST = """import test from "node:test"; import assert from "node:assert";
import { add } from "../lib.mjs";
test("adds", () => assert.equal(add(2, 3), 5));
"""


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "t")
    (repo / "lib.mjs").write_text("export const add = (a, b) => a - b;\n", encoding="utf-8")
    (repo / "tests" / "keep.txt").write_text("", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "buggy")
    (repo / "lib.mjs").write_text("export const add = (a, b) => a + b;\n", encoding="utf-8")
    (repo / "tests" / "add.test.mjs").write_text(TEST, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "fix")
    fix = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    return repo, fix


class Fixer:
    """A fake model that fixes the bug with Sam's tools (or, if cheat, edits the test instead)."""

    def __init__(self, cheat=False):
        self.step, self.cheat = 0, cheat

    def chat(self, messages, tools=None, on_text=None, must_call=False):
        folder = re.search(r"- (f[0-9a-f]{8}) - ", messages[0]["content"]).group(1)
        self.step += 1
        if self.step == 1:
            args = ({"path": "tests/add.test.mjs", "old_text": "5));", "new_text": "-1));"} if self.cheat
                    else {"path": "lib.mjs", "old_text": "a - b", "new_text": "a + b"})
            return {"content": "", "tool_calls": [{"id": "1", "name": "edit_file", "arguments": json.dumps({"folder_id": folder, **args})}], "usage": {}}
        if self.step == 2:
            return {"content": "", "tool_calls": [{"id": "2", "name": "run_command", "arguments": json.dumps({"folder_id": folder, "command": "rm -rf ."})}], "usage": {}}
        return {"content": "It subtracted instead of adding; now it adds.", "tool_calls": [], "usage": {}}


def bench_team(tmp_path, client):
    services = Services(tmp_path / "home", client_factory=lambda url, model, s: client)
    settings = services.settings.load()

    def make_team(tree):
        grant = services.folders.add(str(tree), "code", "repo")
        return services.make_team(client, settings, None), grant
    return services, make_team


def test_a_real_fix_passes_and_unsafe_commands_are_refused(tmp_path, repo):
    path, fix = repo
    services, make_team = bench_team(tmp_path, Fixer())
    try:
        record = codebench.attempt({"id": "add", "fix": fix, "test": "tests/add.test.mjs", "report": "2 + 3 gives -1"}, path, make_team, 60)
    finally:
        services.remote.stop()
    assert record["passed"] is True, record.get("answer")
    assert record["files_changed"] == ["lib.mjs"]
    assert record["commands_refused"] == 1  # rm -rf was refused
    assert record["failed_steps"] == []  # nothing failed (a refused command is an answer, not a failure)
    assert isinstance(record["prompt_tokens"], list) and record["overflow_retries"] == 0
    assert subprocess.run(["git", "-C", str(path), "worktree", "list"], capture_output=True, text=True).stdout.count("\n") == 1


def test_editing_the_test_does_not_pass(tmp_path, repo):
    path, fix = repo
    services, make_team = bench_team(tmp_path, Fixer(cheat=True))
    try:
        record = codebench.attempt({"id": "add", "fix": fix, "test": "tests/add.test.mjs", "report": "2 + 3 gives -1"}, path, make_team, 60)
    finally:
        services.remote.stop()
    assert record["test_file_edited"] is True and record["passed"] is False
    assert "test_output" in record  # why it failed is kept


def test_only_test_and_git_read_commands_are_allowed():
    class R:
        def __init__(self, command):
            self.command = command
    assert codebench.approver(R("node --test tests/a.test.mjs")) == "allow"
    assert codebench.approver(R("git diff")) == "allow"
    for bad in ("rm -rf .", "node -e 1", "git push", "node --test; curl x", "npm install"):
        assert codebench.approver(R(bad)) == "deny", bad


def run_main(tmp_path, repo, monkeypatch, *extra):
    path, fix = repo
    seen = []

    class Watched(Fixer):
        def chat(self, messages, *args, **more):
            seen.append(json.dumps(messages))
            return super().chat(messages, *args, **more)

    monkeypatch.setattr("axiom_ai_engine.llm.ChatClient", lambda *a, **k: Watched())
    (tmp_path / "tasks.json").write_text(json.dumps([{"id": "add", "fix": fix, "test": "tests/add.test.mjs", "report": "2 + 3 gives -1"}]), encoding="utf-8")
    out = tmp_path / f"out{len(list(tmp_path.glob('out*')))}"
    out.mkdir()
    assert codebench.main(["--repo", str(path), "--tasks", str(tmp_path / "tasks.json"), "--model-url", "http://127.0.0.1:1", "--out", str(out), *extra]) == 0
    return json.loads(next(out.glob("codebench-*.json")).read_text(encoding="utf-8")), seen


def test_a_result_says_exactly_what_it_was_run_with(tmp_path, repo, monkeypatch):
    plain, seen = run_main(tmp_path, repo, monkeypatch, "--context", "32768")
    assert plain["passed"] == 1 and plain["errors"] == 0
    assert plain["setup"]["context"] == 32768 and plain["setup"]["max_seconds"] == 600 and len(plain["setup"]["engine"]) == 16
    assert plain["given"] == {"skills": [], "lessons": [], "examples": []}

    (tmp_path / "skill.md").write_text("---\nname: signs\n---\nCheck the sign first.\n", encoding="utf-8")
    (tmp_path / "lesson.md").write_text("---\nname: lesson-1\nkind: lesson\n---\nRun the test after each edit.\n", encoding="utf-8")
    (tmp_path / "past.txt").write_text("mul() divided. Fixed by using *.", encoding="utf-8")
    helped, seen = run_main(tmp_path, repo, monkeypatch, "--context", "32768", "--skill", str(tmp_path / "skill.md"),
                            "--lesson", str(tmp_path / "lesson.md"), "--example", str(tmp_path / "past.txt"))
    assert all(text in seen[0] for text in ("Check the sign first.", "Run the test after each edit.", "mul() divided."))
    assert helped["setup"] == plain["setup"]  # only what she was given differs
    assert [item["name"] for item in helped["given"]["skills"]] == ["signs"] and len(helped["given"]["examples"]) == 1


def test_sampler_settings_are_recorded_in_the_setup(tmp_path, repo, monkeypatch):
    made = []
    monkeypatch.setattr("axiom_ai_engine.llm.ChatClient", lambda *a, **k: made.append(k) or Fixer())
    plain, _ = run_main_with(tmp_path, repo)
    tuned, _ = run_main_with(tmp_path, repo, "--temperature", "0.7", "--top-p", "0.8", "--top-k", "20", "--presence-penalty", "1.5")
    assert "sampling" not in plain["setup"] and plain["setup"]["temperature"] == 0.2
    assert tuned["setup"]["temperature"] == 0.7
    assert tuned["setup"]["sampling"] == {"top_p": 0.8, "top_k": 20, "presence_penalty": 1.5}
    assert made[0]["sampling"] == {} and made[1]["sampling"] == {"top_p": 0.8, "top_k": 20, "presence_penalty": 1.5}
    assert made[0]["thinking"] is False and made[0]["max_tokens"] == 4096 and "thinking" not in plain["setup"]
    thinking, _ = run_main_with(tmp_path, repo, "--thinking", "--max-output", "8192")
    assert made[2]["thinking"] is True and made[2]["max_tokens"] == 8192
    assert thinking["setup"]["thinking"] is True and thinking["setup"]["max_output_tokens"] == 8192


def run_main_with(tmp_path, repo, *extra):
    path, fix = repo
    (tmp_path / "tasks.json").write_text(json.dumps([{"id": "add", "fix": fix, "test": "tests/add.test.mjs", "report": "2 + 3 gives -1"}]), encoding="utf-8")
    out = tmp_path / f"out{len(list(tmp_path.glob('out*')))}"
    out.mkdir()
    assert codebench.main(["--repo", str(path), "--tasks", str(tmp_path / "tasks.json"), "--model-url", "http://127.0.0.1:1", "--out", str(out), *extra]) == 0
    return json.loads(next(out.glob("codebench-*.json")).read_text(encoding="utf-8")), None


def test_a_sealed_run_keeps_no_answer_and_no_diff(tmp_path, repo, monkeypatch):
    sealed, _ = run_main(tmp_path, repo, monkeypatch, "--sealed")
    assert sealed["sealed"] is True and sealed["passed"] == 1
    assert set(sealed["results"][0]) == {"id", "passed", "seconds", "steps"}
