#!/usr/bin/env python3
"""Interactive one-time setup. Secrets use getpass and subprocess stdin only.

Run yourself in a terminal; never put a credential in a command, file or chat.
"""
import getpass
import hashlib
import os
import secrets
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import requests
from concert_master.config import load_config
from concert_master.site import export, out_dir


def normalize_github_token(value):
    """Remove paste transport wrappers, preserving all credential characters."""
    edge_noise = '\ufeff\u200b\u200e\u200f\u2066\u2067\u2068\u2069'
    value = value.strip().strip(edge_noise).strip()
    if value.startswith('\x1b[200~'):
        value = value[len('\x1b[200~'):]
    if value.endswith('\x1b[201~'):
        value = value[:-len('\x1b[201~')]
    return value.strip().strip(edge_noise).strip()


def validate_github_token(token, request_get=requests.get, repo=None):
    """Validate only the fixed repository's Actions access; never expose the response."""
    repo = repo or load_config().section('github').get('repo')
    try:
        check = request_get(f'https://api.github.com/repos/{repo}/actions/workflows',
                            headers={'Authorization': f'Bearer {token}', 'Accept': 'application/vnd.github+json'}, timeout=20)
    except requests.RequestException:
        return False, '无法连接 GitHub，未保存任何凭据。'
    if check.status_code != 200:
        return False, '凭据未通过本仓库 Actions 读取验证。'
    return True, ''


def encrypted_values(token, password):
    salt = secrets.token_hex(16)
    digest = hashlib.scrypt(password.encode(), salt=salt.encode(), n=16384, r=8, p=1, dklen=32).hex()
    return {'CM_GITHUB_ACTION_TOKEN': token, 'CM_OWNER_HASH': f'{salt}:{digest}',
            'CM_SESSION_SECRET': secrets.token_hex(32)}


def save_values(cfg, values, run=subprocess.run):
    """Use only Vercel's stdin channel; values never appear in argv, files or output."""
    environ = dict(os.environ)
    for arg in shlex.split(cfg.section('site').get('deploy_command') or ''):
        key, _, value = arg.partition('=')
        if key in ('VERCEL_ORG_ID', 'VERCEL_PROJECT_ID'):
            environ[key] = value
    cli = shutil.which('vercel') or 'vercel'
    out = out_dir(cfg)
    export(cfg, out)
    for key, value in values.items():
        for _ in range(3):
            result = run([str(cli), 'env', 'add', key, 'production', '--sensitive', '--yes', '--force'],
                         input=value + '\n', capture_output=True, text=True, cwd=out, env=environ, timeout=60)
            if result.returncode == 0:
                break
        else:
            return False, '安全配置未保存成功，请重试。'
    return True, ''


def configure(token, password, cfg=None, request_get=requests.get, run=subprocess.run):
    """Fixed-target setup used by both the terminal and loopback form entrypoints."""
    token = normalize_github_token(token)
    if not token.startswith('github_pat_'):
        return False, '令牌格式不正确，未保存任何凭据。'
    if len(password) < 24:
        return False, '网站操作口令至少需要 24 个字符。'
    valid, message = validate_github_token(token, request_get)
    if not valid:
        return False, message
    values = encrypted_values(token, password)
    try:
        return save_values(cfg or load_config(), values, run)
    finally:
        del token, password, values


def main():
    cfg = load_config()
    print('请创建 fine-grained token：仅你自己的这个仓库，Actions read/write，30 天有效。')
    print('请粘贴刚生成的凭据值（以 github_pat_ 开头），不是 token 名称；输入时没有字符显示是正常的。')
    token = ''
    for _ in range(3):
        token = normalize_github_token(getpass.getpass('GitHub 凭据（隐藏输入，粘贴后按回车）：'))
        if token.startswith('github_pat_'):
            break
        print('格式未匹配，尚未保存。请重新复制 Fine-grained token 的完整凭据值；按 Ctrl+C 可取消。')
    else:
        raise SystemExit('三次输入未匹配，未保存任何凭据。请从 GitHub 的 Fine-grained tokens 页面重新复制。')
    password = getpass.getpass('设置只有你知道的网页访问口令（至少 24 个字符）：')
    if len(password) < 24 or password != getpass.getpass('再次输入访问口令：'):
        raise SystemExit('口令长度不足或两次不一致，未保存任何凭据。')
    success, message = configure(token, password, cfg=cfg)
    if not success:
        raise SystemExit(message)
    print('三项后台变量已加密保存；未输出凭据。请重新部署并在网页输入访问口令。')


if __name__ == '__main__':
    main()
