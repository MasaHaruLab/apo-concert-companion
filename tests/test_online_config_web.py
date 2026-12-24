import http.client
import importlib.util
import re
import threading
import unittest
from pathlib import Path
from urllib.parse import urlencode


SPEC = importlib.util.spec_from_file_location('online_config_web', Path(__file__).parents[1] / 'ops/configure-online-actions-web.py')
WEB = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(WEB)


class OnlineConfigWebTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        def fake_configure(token, password):
            self.calls.append((token, password))
            return True, ''
        self.server, self.state = WEB.start_server(0, fake_configure)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_port

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def request(self, method, path, body=None, host=None, origin=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=2)
        headers = {'Host': host or f'127.0.0.1:{self.port}'}
        if origin is not None:
            headers['Origin'] = origin
        if body is not None:
            headers['Content-Type'] = 'application/x-www-form-urlencoded'
            headers['Content-Length'] = str(len(body))
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        data = response.read()
        conn.close()
        return response.status, dict(response.getheaders()), data

    def csrf(self):
        status, _, body = self.request('GET', '/')
        self.assertEqual(status, 200)
        return re.search(rb'name="csrf" value="([^"]+)"', body).group(1).decode()

    def test_loopback_rejects_wrong_host_origin_and_csrf_without_calling_setup(self):
        body = urlencode({'csrf':'wrong', 'github_token':'github_pat_fixture', 'site_password':'x'*24,
                          'site_password_confirm':'x'*24, 'confirmed':'yes'})
        status, _, _ = self.request('POST', '/configure', body, host='localhost:1', origin=f'http://127.0.0.1:{self.port}')
        self.assertEqual(status, 403)
        status, _, _ = self.request('POST', '/configure', body, origin='http://other.example')
        self.assertEqual(status, 403)
        status, _, _ = self.request('POST', '/configure', body, origin=f'http://127.0.0.1:{self.port}')
        self.assertEqual(status, 403)
        self.assertEqual(self.calls, [])

    def test_loopback_accepts_only_correct_form_and_status_never_returns_inputs(self):
        csrf = self.csrf()
        token, password = 'github_pat_fixture', 'x' * 24
        body = urlencode({'csrf':csrf, 'github_token':token, 'site_password':password,
                          'site_password_confirm':password, 'confirmed':'yes'})
        status, headers, response = self.request('POST', '/configure', body, origin=f'http://127.0.0.1:{self.port}')
        self.assertEqual(status, 303)
        self.assertEqual(headers['Location'], '/')
        self.assertEqual(response, b'')
        self.assertEqual(self.calls, [(token, password)])
        status, _, response = self.request('GET', '/status')
        self.assertEqual(status, 200)
        self.assertEqual(response, b'{"stage": "success"}')
        self.assertNotIn(token.encode(), response)
        self.assertNotIn(password.encode(), response)


if __name__ == '__main__':
    unittest.main()
