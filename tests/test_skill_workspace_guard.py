"""resolve_toolchain(workspace=...) with and without sibling repository checkouts."""

import pytest

from asago_skill import workspace as ws
from asago_skill.workspace import InputError, resolve_toolchain


def fake_bindir(tmp_path, monkeypatch, *, stack: bool):
    bindir = tmp_path / "env" / "bin"
    bindir.mkdir(parents=True)
    python = bindir / "python"
    python.write_text("")
    monkeypatch.setattr(ws.sys, "executable", str(python))
    if stack:
        for _, exe, _ in ws.TOOLS.values():
            (bindir / exe).write_text("")
        (bindir / ws.ORCH[1]).write_text("")
    return bindir


def test_real_workspace_uses_each_checkouts_venv(tmp_path, monkeypatch):
    fake_bindir(tmp_path, monkeypatch, stack=False)
    root = tmp_path / "workspace"
    for repo, _, _ in ws.TOOLS.values():
        (root / repo).mkdir(parents=True)
    chain = resolve_toolchain(root)
    assert chain.mode == "workspace"
    repo, exe, lead = ws.TOOLS["stpa"]
    assert chain.commands["stpa"] == [str(root.resolve() / repo / ".venv/bin" / exe), *lead]
    assert chain.orch == str(root.resolve() / ws.ORCH[0] / ".venv/bin" / ws.ORCH[1])
    assert not any("no pipeline repository" in n for n in chain.notes)


def test_one_sibling_repository_is_enough(tmp_path, monkeypatch):
    fake_bindir(tmp_path, monkeypatch, stack=False)
    (tmp_path / "ws" / "asago-orch").mkdir(parents=True)
    assert resolve_toolchain(tmp_path / "ws").mode == "workspace"


@pytest.mark.parametrize("which", ["empty", "repo_root"])
def test_non_workspace_falls_back_to_the_installed_stack(tmp_path, monkeypatch, which):
    bindir = fake_bindir(tmp_path, monkeypatch, stack=True)
    target = tmp_path / "plain"
    target.mkdir()
    if which == "repo_root":
        target = ws.repo_root()
        assert target is not None
    chain = resolve_toolchain(target)
    assert chain.mode == "standalone"
    assert chain.commands["stpa"][0] == str(bindir / "asago-stpa")
    assert chain.orch == str(bindir / ws.ORCH[1])
    assert any("no pipeline repository checkouts" in n and str(bindir) in n for n in chain.notes)


@pytest.mark.parametrize("which", ["empty", "repo_root"])
def test_non_workspace_without_an_installed_stack_is_an_input_error(tmp_path, monkeypatch, which):
    fake_bindir(tmp_path, monkeypatch, stack=False)
    target = tmp_path / "plain"
    target.mkdir()
    if which == "repo_root":
        target = ws.repo_root()
    with pytest.raises(InputError, match="no pipeline repository checkouts"):
        resolve_toolchain(target)
