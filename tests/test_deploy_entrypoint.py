import json
import os
from pathlib import Path
import subprocess
import sys
from test_core import env


def test_deploy_entrypoint_ignores_shared_environment_root(tmp_path):
    root = Path(__file__).resolve().parents[1]
    environ = dict(os.environ, CM_ROOT=str(tmp_path), PYTHONPATH=str(tmp_path))
    result = subprocess.run([sys.executable, str(root / "ops/deploy-site.py"), "--check"],
                            cwd=tmp_path, env=environ, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["source_bound"] is True
    assert data["concert_count"] == len(list((root / "concerts").glob("[0-9][0-9][0-9][0-9]/*/concert.json")))


def test_incomplete_public_snapshot_cannot_replace_protected_site(tmp_path):
    import pytest
    from concert_master.site import validate_public_snapshot
    (tmp_path / "index.html").write_text("public page")
    with pytest.raises(RuntimeError, match="后台接口"):
        validate_public_snapshot(tmp_path)
    (tmp_path / "api").mkdir()
    (tmp_path / "api/action.mjs").write_text("protected handler")
    validate_public_snapshot(tmp_path)


def test_legacy_payload_is_upgraded_without_changing_current_complete_export(tmp_path):
    import importlib.util
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("snapshot", root / "ops/prepare-public-snapshot.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    out = tmp_path / "public"; assets = tmp_path / "assets"
    (out / "concerts").mkdir(parents=True); (out / "api/concert").mkdir(parents=True); assets.mkdir()
    (out / "concerts/index.json").write_text('{"concerts": []}')
    (out / "api/concert/sample.json").write_text('{"public": true}')
    (assets / "index.html").write_text('<script>const path="active=season";</script>')
    (assets / "action.mjs").write_text('protected handler')
    module.prepare(out, assets)
    assert (out / "concerts/sample.json").is_file()
    assert (out / "api/action.mjs").read_text() == 'protected handler'
    assert 'window.CM_STATIC = true' in (out / "index.html").read_text()
    (out / "index.html").write_text('current export')
    module.prepare(out, assets)
    assert (out / "index.html").read_text() == 'current export'


def test_legacy_publisher_retains_the_latest_successful_public_season(tmp_path):
    import importlib.util
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("snapshot_cache", root / "ops/prepare-public-snapshot.py")
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    out = tmp_path / "export"; assets = tmp_path / "local/publish-assets/fixed"
    cache = tmp_path / "local/published-site"
    (out / "concerts").mkdir(parents=True); (out / "concerts/index.json").write_text('{"concerts": []}')
    assets.mkdir(parents=True); (cache / "concerts").mkdir(parents=True); (cache / "api").mkdir()
    (cache / "concerts/index.json").write_text('{"concerts": [{"id":"2027-new"}]}')
    (cache / "api/action.mjs").write_text('protected latest handler')
    (cache / "index.html").write_text('latest public season')
    module.prepare(out, assets)
    assert json.loads((out / "concerts/index.json").read_text())['concerts'][0]['id'] == '2027-new'
    assert (out / "index.html").read_text() == 'latest public season'


def test_adopted_english_blocks_older_api_exports_and_missing_coverage(tmp_path):
    import importlib.util
    import pytest
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("english_guard", root / "ops/prepare-public-snapshot.py")
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    out = tmp_path / "export"; assets = tmp_path / "local/publish-assets/fixed"
    cache = tmp_path / "local/published-site"
    (out / "concerts").mkdir(parents=True); (out / "api").mkdir()
    (out / "concerts/index.json").write_text('{"concerts": []}')
    (out / "api/action.mjs").write_text('protected older handler')
    (out / "index.html").write_text('old bilingual API export')
    cache.mkdir(parents=True); assets.mkdir(parents=True)
    (cache / "index.html").write_text('<button data-language="en">English</button>')
    with pytest.raises(RuntimeError, match="refusing legacy overwrite"):
        module.prepare(out, assets)
    (out / "index.html").write_text('<button data-language="en">English</button>')
    with pytest.raises(RuntimeError, match="refusing legacy overwrite"):
        module.prepare(out, assets)
    (out / "english-coverage.json").write_text('{"complete": false}')
    with pytest.raises(RuntimeError, match="refusing legacy overwrite"):
        module.prepare(out, assets)
    (out / "english-coverage.json").write_text('{"complete": true}')
    module.prepare(out, assets)


def test_english_assets_require_complete_cache_before_legacy_copy(tmp_path):
    import importlib.util
    import pytest
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("english_cache", root / "ops/prepare-public-snapshot.py")
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    out = tmp_path / "export"; assets = tmp_path / "local/publish-assets/fixed"
    cache = tmp_path / "local/published-site"
    (out / "concerts").mkdir(parents=True); (out / "concerts/index.json").write_text('{"concerts": []}')
    assets.mkdir(parents=True); (assets / "index.html").write_text('<button data-language="en">English</button>')
    (cache / "concerts").mkdir(parents=True); (cache / "api").mkdir()
    (cache / "concerts/index.json").write_text('{"concerts": [{"id":"new"}]}')
    (cache / "api/action.mjs").write_text('protected handler')
    (cache / "index.html").write_text('old cached bilingual page')
    with pytest.raises(RuntimeError, match="refusing legacy overwrite"):
        module.prepare(out, assets)
    assert not (out / "api/action.mjs").exists()
    (cache / "index.html").write_text('<button data-language="en">English</button>')
    (cache / "english-coverage.json").write_text('{"complete": true}')
    module.prepare(out, assets)
    assert json.loads((out / "concerts/index.json").read_text())["concerts"] == [{"id":"new"}]
    assert json.loads((out / "english-coverage.json").read_text())["complete"] is True


def test_english_validation_failure_keeps_adopted_cache_and_never_uploads(env, monkeypatch):
    import pytest
    from concert_master import site
    cfg, _, _ = env
    cache = cfg.local_dir / 'published-site'
    cache.mkdir(parents=True)
    (cache / 'index.html').write_text('adopted English edition')
    cfg.raw['site'] = {'deploy_command': 'must never run'}
    def export(cfg, out):
        (out / 'api').mkdir()
        (out / 'api/action.mjs').write_text('handler')
        (out / 'index.html').write_text('<button data-language="en">English</button>')
        (out / 'english-coverage.json').write_text('{"complete": false}')
    monkeypatch.setattr(site, 'export', export)
    monkeypatch.setattr(site.subprocess, 'run', lambda *a, **k: pytest.fail('incomplete English cannot upload'))
    with pytest.raises(RuntimeError, match='English reading is incomplete'):
        site.deploy(cfg)
    assert (cache / 'index.html').read_text() == 'adopted English edition'


def test_snapshot_with_fewer_concerts_than_published_is_refused(tmp_path):
    import pytest
    import json
    from concert_master import site
    out, cache = tmp_path / 'out', tmp_path / 'published-site'
    for root, count in ((out, 6), (cache, 31)):
        (root / 'concerts').mkdir(parents=True)
        (root / 'concerts/index.json').write_text(json.dumps({'concerts': [{'id': str(i)} for i in range(count)]}))
    with pytest.raises(RuntimeError, match='6 concerts but the published site has 31'):
        site._refuse_shrinking_catalog(out, cache)
    site._refuse_shrinking_catalog(cache, out)


def test_launchd_jobs_run_their_own_checkout_code():
    # The runner's .venv is an editable install of the main checkout; without PYTHONPATH a job
    # installed from the runner workspace would keep running the other checkout's code.
    import plistlib
    root = Path(__file__).resolve().parents[1] / "ops"
    for name in ("season-window",):
        job = plistlib.loads((root / f"com.example.concert-master.{name}.plist.template").read_bytes())
        assert job["EnvironmentVariables"]["PYTHONPATH"] == "__ROOT__/src"
        assert job["ProgramArguments"][0] == "__ROOT__/.venv/bin/cm" and job["WorkingDirectory"] == "__ROOT__"
