#!/usr/bin/env python3
"""Deploy this checkout, independent of a shared venv's editable installation."""
import argparse
import json
from pathlib import Path
import shlex
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from concert_master import site
from concert_master.archive import Archive
from concert_master.config import load_config


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="仅核对源码与公开档案数量，不发布")
    args = parser.parse_args()
    if Path(site.__file__).resolve() != ROOT / "src/concert_master/site.py":
        raise SystemExit("拒绝部署：源码不属于当前项目。")
    cfg = load_config(root=ROOT)
    if args.check:
        print(json.dumps({"source_bound": True, "concert_count": len(Archive(cfg).concerts())}))
        return
    assignments = dict(arg.split("=", 1) for arg in shlex.split(cfg.section("site").get("deploy_command") or "")
                       if arg.startswith("VERCEL_PROJECT_ID="))
    expected = cfg.section("site").get("vercel_project_id")
    if not expected or assignments.get("VERCEL_PROJECT_ID") != expected:
        raise SystemExit("拒绝部署：目标不是 [site].vercel_project_id 指定的网站。")
    print(site.deploy(cfg))


if __name__ == "__main__":
    main()
