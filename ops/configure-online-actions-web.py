#!/usr/bin/env python3
"""Loopback-only form for the one-time online-action setup.

It never reads a clipboard, environment credential or token file.  Values exist
only while the submit handler calls the fixed-target setup helper.
"""
import argparse
import importlib.util
import json
import secrets
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs
from pathlib import Path


ROOT = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location('online_action_setup', ROOT / 'configure-online-actions.py')
_setup = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_setup)


@dataclass
class SetupState:
    stage: str = 'ready'


def valid_post(headers, port, submitted_csrf, csrf):
    expected_host = f'127.0.0.1:{port}'
    expected_origin = f'http://{expected_host}'
    return (headers.get('Host') == expected_host and headers.get('Origin') == expected_origin and
            isinstance(submitted_csrf, str) and secrets.compare_digest(submitted_csrf, csrf))


def page(csrf, stage):
    message = {'ready': '', 'saving': '正在保存安全配置…', 'success': '配置已保存。',
               'failed': '配置未保存，请检查后重试。'}.get(stage, '')
    return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>连接网站操作</title><style>
body{{margin:0;background:#14100d;color:#e9e0d3;font:17px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif}}main{{max-width:480px;margin:9vh auto;padding:28px;background:#1b1612;border:1px solid #362e26;border-radius:16px}}h1{{margin:0 0 8px;font-size:28px}}p{{color:#b8ab9b}}label{{display:block;margin:18px 0 7px}}input{{box-sizing:border-box;width:100%;padding:11px;border:1px solid #362e26;border-radius:8px;background:#14100d;color:#e9e0d3;font:inherit}}small,#status{{display:block;color:#b8ab9b;margin-top:6px}}button{{margin-top:24px;padding:10px 18px;border:1px solid #dcb36a;border-radius:999px;background:transparent;color:#dcb36a;font:inherit;font-weight:600;cursor:pointer}}#status{{min-height:1.6em;color:#dcb36a}}</style>
<main><h1>连接网站操作</h1><p>填写后保存到网站的安全配置。</p><form method="post" action="/configure" id="setup-form"><input type="hidden" name="csrf" value="{csrf}">
<label for="github-token">GitHub token</label><input id="github-token" name="github_token" type="password" autocomplete="off" required><small id="token-state">未填写</small>
<label for="site-password">网站操作口令</label><input id="site-password" name="site_password" type="password" autocomplete="new-password" minlength="24" required><small id="password-state">未填写</small><button type="button" id="generate-password">生成网站口令</button><button type="button" id="copy-password">复制口令</button>
<label for="site-password-confirm">确认</label><input id="site-password-confirm" name="site_password_confirm" type="password" autocomplete="new-password" minlength="24" required><small id="confirm-state">未填写</small>
<label><input name="confirmed" type="checkbox" value="yes" required style="width:auto"> 我确认保存这些配置</label><button type="submit">连接</button><div id="status" aria-live="polite">{message}</div></form></main>
<script>const pass=document.getElementById('site-password'),confirmPass=document.getElementById('site-password-confirm');for(const [input,status] of [['github-token','token-state'],['site-password','password-state'],['site-password-confirm','confirm-state']]){{const a=document.getElementById(input),b=document.getElementById(status);a.addEventListener('input',()=>b.textContent=a.value.length?'已填写':'未填写')}}document.getElementById('generate-password').addEventListener('click',()=>{{const alphabet='ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789!@#$%^&*';const bytes=new Uint32Array(32);crypto.getRandomValues(bytes);pass.value=[...bytes].map(n=>alphabet[n%alphabet.length]).join('');confirmPass.value=pass.value;pass.dispatchEvent(new Event('input'));confirmPass.dispatchEvent(new Event('input'))}});document.getElementById('copy-password').addEventListener('click',()=>navigator.clipboard.writeText(pass.value));</script></html>'''.encode()


def make_handler(state, csrf, port, configure_fn=_setup.configure):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code, body, content_type='text/html; charset=utf-8'):
            self.send_response(code)
            self.send_header('Content-Type', content_type)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == '/status':
                return self._send(200, json.dumps({'stage': state.stage}).encode(), 'application/json; charset=utf-8')
            if self.path != '/':
                return self._send(404, b'not found', 'text/plain; charset=utf-8')
            return self._send(200, page(csrf, state.stage))

        def do_POST(self):
            if self.path != '/configure':
                return self._send(404, b'not found', 'text/plain; charset=utf-8')
            if not str(self.headers.get('Content-Type', '')).startswith('application/x-www-form-urlencoded'):
                return self._send(415, b'invalid request', 'text/plain; charset=utf-8')
            try:
                length = int(self.headers.get('Content-Length', '0'))
            except ValueError:
                length = 0
            if not 0 < length <= 4096:
                return self._send(413, b'invalid request', 'text/plain; charset=utf-8')
            fields = parse_qs(self.rfile.read(length).decode('utf-8'), keep_blank_values=True)
            one = lambda key: fields.get(key, [''])[0]
            if not valid_post(self.headers, port, one('csrf'), csrf):
                return self._send(403, b'invalid request', 'text/plain; charset=utf-8')
            token, password, confirm = one('github_token'), one('site_password'), one('site_password_confirm')
            if one('confirmed') != 'yes' or password != confirm:
                state.stage = 'failed'
                self.send_response(303)
                self.send_header('Location', '/')
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                return
            state.stage = 'saving'
            try:
                success, _ = configure_fn(token, password)
            except Exception:
                success = False
            finally:
                token = password = confirm = ''
            state.stage = 'success' if success else 'failed'
            self.send_response(303)
            self.send_header('Location', '/')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()

        def log_message(self, *_):
            pass
    return Handler


def start_server(port=0, configure_fn=_setup.configure):
    state, csrf = SetupState(), secrets.token_urlsafe(32)
    server = ThreadingHTTPServer(('127.0.0.1', port), make_handler(state, csrf, port or 0, configure_fn))
    # The actual port is only known after binding; handlers must compare against it.
    server.RequestHandlerClass = make_handler(state, csrf, server.server_port, configure_fn)
    return server, state


def main():
    parser = argparse.ArgumentParser(description='Loopback-only secure setup form')
    parser.add_argument('--port', type=int, default=0)
    args = parser.parse_args()
    server, _ = start_server(args.port)
    print(f'Open http://127.0.0.1:{server.server_port}/')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
