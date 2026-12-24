import json
import os
from pathlib import Path
import shlex
import subprocess
import textwrap

import pytest


WORKFLOW = Path(__file__).parents[1] / "examples/github-workflows/collection-write.yml"
FIRST = "2026-10-15-beethovens-piano-no-4"
SECOND = "2026-10-16-example-concert"


WRITE_STEP = "      - name: Hand the selected concerts to the existing article workflow\n"


@pytest.mark.parametrize("ids,expected", [
    ([FIRST], ["collection", FIRST, "--draft"]),
    ([FIRST, SECOND], ["collection", FIRST, SECOND, "--draft"]),
    ([FIRST, FIRST], None),
    (["../../outside"], None),
    (["2026-10-17-unknown-concert"], None),
])
def test_dispatch_validates_ids_and_runs_the_single_article_path(tmp_path, ids, expected):
    workspace = tmp_path / "workspace"
    (workspace / ".venv/bin").mkdir(parents=True)
    (workspace / "concerts").mkdir()
    (workspace / "concerts/index.json").write_text(json.dumps({"concerts": [{"id": FIRST}, {"id": SECOND}]}))
    executable = workspace / ".venv/bin/cm"
    executable.write_text('#!/bin/bash\nprintf "%s\\n" "$@" > calls.txt\n')
    executable.chmod(0o755)
    workflow = WORKFLOW.read_text()
    assert "group: concert-master-content" in workflow
    for removed in ("resume_existing", "diagnose_only", "validate_cover_only", "generate-cover", "collection-resume"):
        assert removed not in workflow
    script = textwrap.dedent(workflow.split(WRITE_STEP, 1)[1].split("        run: |\n", 1)[1])
    script = script.replace('workspace="$HOME/actions-runner/concert-workspace"', f"workspace={shlex.quote(str(workspace))}")
    env = dict(os.environ, CONCERT_IDS=json.dumps(ids), GITHUB_REF_NAME="test", GITHUB_REPOSITORY="your-name/concert-master")
    result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
    if expected is None:
        assert result.returncode != 0
        assert not (workspace / "calls.txt").exists()
    else:
        assert result.returncode == 0, result.stderr
        assert (workspace / "calls.txt").read_text().splitlines() == expected


def test_workspace_pull_respects_lock_and_preserves_dirty_archive(tmp_path):
    import fcntl
    upstream = tmp_path / 'upstream'
    upstream.mkdir()
    def git(path, *args):
        return subprocess.run(['git', '-C', str(path), *args], check=True, capture_output=True, text=True)
    git(upstream, 'init', '-b', 'main')
    git(upstream, 'config', 'user.email', 'fixture@example.invalid')
    git(upstream, 'config', 'user.name', 'Fixture')
    (upstream / 'concerts').mkdir()
    (upstream / 'concerts/index.json').write_text('baseline\n')
    (upstream / 'app.txt').write_text('old\n')
    git(upstream, 'add', '.')
    git(upstream, 'commit', '-m', 'baseline')
    workspace = tmp_path / 'workspace'
    subprocess.run(['git', 'clone', str(upstream), str(workspace)], check=True, capture_output=True)
    git(workspace, 'config', 'pull.rebase', 'true')
    (workspace / 'local').mkdir()
    (workspace / 'concerts/index.json').write_text('local uncommitted archive\n')
    (workspace / '.DS_Store').write_text('local ignored-by-git fixture')
    (upstream / 'app.txt').write_text('updated\n')
    git(upstream, 'commit', '-am', 'update app')
    workflow = WORKFLOW.read_text()
    update = workflow.split('      - name: Update the isolated workflow workspace', 1)[1].split('      - name: Hand the selected concerts to the existing article workflow', 1)[0]
    script = textwrap.dedent(update.split('        run: |\n', 1)[1])
    script = script.replace('workspace="$HOME/actions-runner/concert-workspace"', f'workspace={shlex.quote(str(workspace))}')
    script = script.replace('export CM_GIT_REMOTE="git@github.com:${GITHUB_REPOSITORY}.git"', f'export CM_GIT_REMOTE={shlex.quote(str(upstream))}')
    # Existing checkout and local links; no operation touches the real home directory.
    script = script.replace('[ ! -f "$workspace/.git" ]', '[ ! -e "$workspace/.git" ]')
    for name in ('config.toml', '.venv'):
        (workspace / name).touch()
    env = dict(os.environ, GITHUB_REF_NAME='main', GITHUB_REPOSITORY='your-name/concert-master')
    with (workspace / 'local/daily.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        blocked = subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True)
        assert blocked.returncode != 0
        assert (workspace / 'app.txt').read_text() == 'old\n'
    result = subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert (workspace / 'app.txt').read_text() == 'updated\n'
    assert (workspace / 'concerts/index.json').read_text() == 'local uncommitted archive\n'
    assert (workspace / '.DS_Store').read_text() == 'local ignored-by-git fixture'
    # A remote change overlapping the local archive must fail without overwriting it.
    (upstream / 'concerts/index.json').write_text('remote archive\n')
    git(upstream, 'commit', '-am', 'update archive')
    conflict = subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True)
    assert conflict.returncode != 0
    assert (workspace / 'concerts/index.json').read_text() == 'local uncommitted archive\n'
    assert git(workspace, 'status', '--porcelain').stdout
    # Independently, a diverged branch must fail rather than rebase or merge.
    diverged = tmp_path / 'diverged'
    subprocess.run(['git', 'clone', str(upstream), str(diverged)], check=True, capture_output=True)
    git(diverged, 'config', 'pull.rebase', 'true')
    git(diverged, 'config', 'user.email', 'fixture@example.invalid')
    git(diverged, 'config', 'user.name', 'Fixture')
    (diverged / 'local').mkdir()
    for name in ('config.toml', '.venv'):
        (diverged / name).touch()
    (diverged / 'local-only.txt').write_text('local commit\n')
    git(diverged, 'add', 'local-only.txt')
    git(diverged, 'commit', '-m', 'local divergence')
    local_head = git(diverged, 'rev-parse', 'HEAD').stdout.strip()
    (upstream / 'app.txt').write_text('remote divergence\n')
    git(upstream, 'commit', '-am', 'remote divergence')
    diverged_script = script.replace(str(workspace), str(diverged))
    rejected = subprocess.run(['bash', '-c', diverged_script], env=env, capture_output=True, text=True)
    assert rejected.returncode != 0
    assert git(diverged, 'rev-parse', 'HEAD').stdout.strip() == local_head
    assert (diverged / 'local-only.txt').read_text() == 'local commit\n'


def test_workflow_permissions_stay_read_only():
    workflow = WORKFLOW.read_text()
    permissions = workflow.split('permissions:\n', 1)[1].split('\njobs:', 1)[0]
    assert '  contents: read' in permissions and '  actions: read' in permissions
    assert 'write' not in permissions
    assert 'CM_GITHUB_TOKEN' not in workflow
