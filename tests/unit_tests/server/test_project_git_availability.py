from __future__ import annotations

import subprocess
from types import SimpleNamespace

from jiuwenswarm.server.runtime.gateway_adapter import project_adapter
from jiuwenswarm.server.runtime.session import project_git
from jiuwenswarm.server.runtime.session.project_store import Project


def test_unusable_git_is_reported_during_project_creation_probe_and_init(monkeypatch, tmp_path):
    project = Project(
        project_id="test-project",
        name="test",
        project_dir=str(tmp_path),
        work_mode="code",
    )
    commands: list[list[str]] = []
    stderr = "xcrun: error: invalid active developer path"

    def fail_to_run_git(command, **_options):
        assert command[0] == "/usr/bin/git"
        commands.append(command[1:])
        return subprocess.CompletedProcess(command, 1, "", stderr)

    monkeypatch.setattr(project_git, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(project_git, "_find_git_executable", lambda: "/usr/bin/git")
    monkeypatch.setattr(project_git.subprocess, "run", fail_to_run_git)
    monkeypatch.setattr(project_git, "update_project_git", lambda _project: None)
    monkeypatch.setattr(project_git, "resolve_git_project", lambda *_args, **_options: (project, None, None))

    service = project_git.ProjectGitService()
    creation = service.ensure_on_project_create(project)
    assert creation.status == "git_missing"
    assert creation.error is not None
    assert creation.error.code == "GIT_NOT_FOUND"
    assert project.git["status"] == "git_missing"

    payload, probe_error = project_adapter._run_git_status({"project_id": project.project_id}, probe=True)
    assert payload is None
    assert probe_error["code"] == "GIT_NOT_FOUND"
    assert project.git["status"] == "git_missing"

    payload, init_error = project_adapter._run_git_init({"project_id": project.project_id})
    assert payload is None
    assert init_error["code"] == "GIT_NOT_FOUND"
    assert init_error["detail"]["stderr"] == stderr
    assert "xcode-select --install" in init_error["detail"]["hint"]
    assert not (tmp_path / ".git").exists()
    assert commands == [
        ["rev-parse", "--show-toplevel"],
        ["--version"],
        ["rev-parse", "--show-toplevel"],
        ["--version"],
        ["check-ref-format", "--branch", "main"],
        ["--version"],
    ]


def test_working_git_keeps_distinct_repository_and_branch_errors(monkeypatch, tmp_path):
    project = Project(
        project_id="test-project",
        name="test",
        project_dir=str(tmp_path),
        work_mode="code",
    )

    def run_git(args, *, cwd):
        responses = {
            ("rev-parse", "--show-toplevel"): (128, "", "fatal: not a git repository"),
            ("check-ref-format", "--branch", "bad..branch"): (128, "", "fatal: invalid branch name"),
            ("--version",): (0, "git version 2.52.0\n", ""),
        }
        return subprocess.CompletedProcess(args, *responses[tuple(args)])

    monkeypatch.setattr(project_git, "_find_git_executable", lambda: "git")
    monkeypatch.setattr(project_git, "_run_git", run_git)

    service = project_git.ProjectGitService()
    status = service.status(project)
    assert status.error is not None
    assert status.error.code == "NOT_GIT_REPOSITORY"

    init = service.init(project, "bad..branch")
    assert init.error is not None
    assert init.error.code == "BRANCH_INVALID"
    assert not (tmp_path / ".git").exists()
