"""Offline coverage for explicit temporary LAN HTTPS."""
import http.client
import json
import shutil
import ssl
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from osint_digest.server import portal, portal_tls, settings

class LanAddressTests(unittest.TestCase):
    def test_only_private_interfaces(self):
        for value in ('0.0.0.0', '127.0.0.1', '8.8.8.8', '::1', 'bad'):
            with self.subTest(value=value), self.assertRaises(settings.SettingsError):
                portal_tls.private_address(value)
        self.assertEqual(portal_tls.private_address('192.168.1.10'), '192.168.1.10')

@unittest.skipUnless(shutil.which('openssl'), 'OpenSSL required')
class LanTlsTests(unittest.TestCase):
    def test_certificate_reuse_https_validation_and_save_shutdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings.initialize(root)
            with patch.object(portal_tls, 'private_address', return_value='127.0.0.1'):
                portal_tls.prepare_tls(root, 'auto')
                bundle = root / 'portal-tls' / '127.0.0.1.pem'
                before = bundle.read_bytes()
                server, _ = portal.make_server(root, 0, lan_ip='auto')
            self.assertEqual(before, bundle.read_bytes())
            def run():
                with server:
                    while not server.saved:
                        server.handle_request()
            thread = threading.Thread(target=run, daemon=True)
            thread.start()
            context = ssl.create_default_context(cafile=str(bundle))
            def request(method='GET', body=None, origin=None, path='/api/settings'):
                conn = http.client.HTTPSConnection('127.0.0.1', server.server_port, context=context, timeout=5)
                headers = {'Content-Type': 'application/json', 'Origin': origin or server.portal_origin}
                conn.request(method, path, body=None if body is None else json.dumps(body), headers=headers)
                response = conn.getresponse()
                result = response.status, response.read()
                conn.close()
                return result
            try:
                code, raw = request(path='/')
                self.assertEqual(code, 200)
                self.assertIn(b'WARNING', raw)
                self.assertIn(b'data-lan="true"', raw)
                self.assertEqual(request(origin='https://other.example')[0], 403)
                self.assertEqual(request('POST', {})[0], 400)
                code, raw = request()
                self.assertEqual(code, 200)  # No token required in explicit LAN mode.
                view = json.loads(raw)
                body = {k: view[k] for k in ('revision', 'config')}
                body['config']['services'] = [{'name':'Example','keywords':['example']}]
                body['config']['selected_services'] = ['Example']
                self.assertEqual(request('POST', body)[0], 200)
                thread.join(5)
                self.assertFalse(thread.is_alive())
                self.assertEqual(settings.load_config(root)[0]['selected_services'], ['Example'])
                with self.assertRaises(OSError):
                    request()
            finally:
                server.saved = True
                thread.join(6)
