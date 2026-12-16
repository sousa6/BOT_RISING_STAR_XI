"""Testes da gravação do estado no GitHub com repositórios git verdadeiros e gravações ao mesmo tempo."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import date
from pathlib import Path

import pytest
import yaml
from test_core import story

from u23scout.feedback import FeedbackStore
from u23scout.statebranch import ATTEMPTS, AUTHOR, StateBranch

TODAY = date(2026, 12, 16)


def git(folder: Path, *args: str) -> str:
    return subprocess.run(["git", *AUTHOR, *args], cwd=folder, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def remote(tmp_path) -> Path:
    """Repositório remoto com um ramo main e um state/seen.json."""
    work = tmp_path / "seed"
    (work / "state").mkdir(parents=True)
    git(work, "init", "--quiet", "-b", "main")
    commit(work, "state/seen.json", "{}")
    git(tmp_path, "clone", "--quiet", "--bare", str(work), "remote.git")
    return tmp_path / "remote.git"


def clone(remote: Path, name: str) -> Path:
    """Cópia só com o último commit, como a do actions/checkout."""
    git(remote.parent, "clone", "--quiet", "--depth=1", f"file://{remote}", name)
    return remote.parent / name


def commit(folder: Path, file: str, text: str) -> None:
    (folder / file).write_text(text, encoding="utf-8")
    git(folder, "add", file)
    git(folder, "commit", "--quiet", "-m", file)


def rejected(remote: Path) -> list[str]:
    return [entry["player"] for entry in json.loads(git(remote, "show", "main:state/feedback.json"))["rejected"]]


def test_simultaneous_rejections_are_all_kept(remote):
    first, second = clone(remote, "a"), clone(remote, "b")
    stores = {folder: FeedbackStore(folder / "state" / "feedback.json") for folder in (first, second)}
    waits = []
    turns = []

    def reject_b() -> bool:
        """Entre ler e enviar, a outra execução grava primeiro."""
        done = stores[second].reject(story(name="B"), TODAY)
        if not turns:
            turns.append(1)
            assert StateBranch(first / "state", "main").save(
                stores[first].path, lambda: stores[first].reject(story(name="A"), TODAY), "a")
        return done

    branch = StateBranch(second / "state", "main", sleep=waits.append)
    assert branch.save(stores[second].path, reject_b, "b")
    assert rejected(remote) == ["A", "B"] and len(waits) == 1
    assert branch.save(stores[second].path, lambda: stores[second].reject(story(name="A"), TODAY), "c") is False


def test_gives_up_with_an_error_when_the_push_is_always_refused(remote):
    hook = remote / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    folder, waits = clone(remote, "a"), []
    store = FeedbackStore(folder / "state" / "feedback.json")
    with pytest.raises(RuntimeError, match="feedback.json"):
        StateBranch(folder / "state", "main", sleep=waits.append).save(
            store.path, lambda: store.reject(story(), TODAY), "x")
    assert len(waits) == ATTEMPTS - 1


@pytest.mark.parametrize("with_posts", [True, False])
def test_scout_save_step_survives_a_push_in_the_middle(remote, tmp_path, with_posts):
    """Corre o passo «Save state» do scout.yml, com outra gravação entre o pull e o push da primeira tentativa."""
    workflow = yaml.safe_load(Path(".github/workflows/scout.yml").read_text(encoding="utf-8"))
    script = next(s["run"] for s in workflow["jobs"]["scout"]["steps"] if s.get("name") == "Save state")
    scout, other = clone(remote, "scout"), clone(remote, "other")
    commit(other, "state/feedback.json", '{"rejected": []}')
    (scout / "state" / "seen.json").write_text('{"items": 1}', encoding="utf-8")
    if with_posts:
        (scout / "state" / "posts.json").write_text("{}", encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    real_git = subprocess.run(["which", "git"], capture_output=True, text=True, check=True).stdout.strip()
    scripts = {"sleep": "exit 0", "git": f'if [ "$1" = push ] && [ ! -f "{tmp_path}/raced" ]; then\n'
                                        f'  touch "{tmp_path}/raced"; {real_git} -C "{other}" push --quiet\nfi\n'
                                        f'exec {real_git} "$@"'}
    for name, body in scripts.items():
        (bin_dir / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    result = subprocess.run(["bash", "-e", "-c", script], cwd=scout, capture_output=True, text=True,
                            env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}, check=False)
    assert result.returncode == 0, result.stderr
    assert git(remote, "show", "main:state/seen.json") == '{"items": 1}'
    assert git(remote, "show", "main:state/feedback.json") == '{"rejected": []}'
    assert ("state/posts.json" in git(remote, "ls-tree", "-r", "--name-only", "main")) is with_posts
