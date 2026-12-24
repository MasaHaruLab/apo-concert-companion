"""Repair legacy export layout before its existing hosting command runs.

Runs only against an already exported public directory. No credential loading,
job dispatch, or model calls. Current complete exports pass through unchanged.
"""
import argparse
import json
from pathlib import Path
import shutil


def _has_english(directory: Path) -> bool:
    page = directory / "index.html"
    return page.is_file() and 'data-language="en"' in page.read_text()


def _validate_english(directory: Path, required: bool):
    if not required:
        return
    try:
        coverage = json.loads((directory / "english-coverage.json").read_text())
    except (FileNotFoundError, ValueError):
        coverage = {}
    if not _has_english(directory) or coverage.get("complete") is not True:
        raise RuntimeError("English snapshot is incomplete; refusing legacy overwrite")


def prepare(out: Path, assets: Path):
    index = out / "concerts/index.json"
    if not index.is_file() or not isinstance(json.loads(index.read_text()).get("concerts"), list):
        raise RuntimeError("发布目录缺少有效公开场次索引")
    published = assets.parent.parent / "published-site"
    # Having the protected API alone does not mean an export contains the latest
    # English edition. Once adopted, neither older API exports nor stale fallback
    # assets may silently replace it.
    english_required = any(_has_english(path) for path in (out, assets, published))
    if (out / "api/action.mjs").is_file():
        _validate_english(out, english_required)
        return
    if (published / "api/action.mjs").is_file() and (published / "concerts/index.json").is_file():
        # A legacy daily export must not replace a newer published season with old archive data.
        _validate_english(published, english_required)
        shutil.copytree(published, out, dirs_exist_ok=True)
        return
    html = (assets / "index.html").read_text()
    if "chatgpt.com" in html or "active=season" not in html:
        raise RuntimeError("安全发布素材不完整，拒绝覆盖网站")
    handler = assets / "action.mjs"
    if not handler.is_file():
        raise RuntimeError("安全发布素材缺少后台接口")
    legacy = out / "api/concert"
    for file in legacy.glob("*.json"):
        shutil.copy2(file, out / "concerts" / file.name)
    (out / "index.html").write_text(html.replace("<script", "<script>window.CM_STATIC = true;</script>\n<script", 1))
    (out / "api").mkdir(exist_ok=True)
    shutil.copy2(handler, out / "api/action.mjs")
    (out / "vercel.json").write_text(json.dumps({"functions": {"api/action.mjs": {"includeFiles": "concerts/index.json"}}}))
    _validate_english(out, english_required)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--assets-dir", required=True, type=Path)
    args = parser.parse_args()
    prepare(Path.cwd(), args.assets_dir)
