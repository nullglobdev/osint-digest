import json
from copy import deepcopy
import http.client
import io
from contextlib import redirect_stdout
from unittest.mock import patch
from pathlib import Path
import tempfile
import threading
import unittest

from osint_digest.core import services
from osint_digest.server import portal, settings
from tests import test_scopes as scope_tests

CATALOG = [{'name': 'Acme Cloud', 'keywords': ['Acme Cloud', 'acme.example']},
           {'name': 'Campus LMS', 'keywords': ['Canvas']}]


class ServiceValidationTests(unittest.TestCase):
    def test_literal_boundaries_unicode_and_or(self):
        value = services.selection({'services': CATALOG, 'selected_services': ['Acme Cloud', 'Campus LMS']})
        self.assertTrue(services.matches(services.classify('ACME CLOUD incident', value), value))
        self.assertTrue(services.matches(services.classify('Canvas incident', value), value))
        self.assertTrue(services.matches(services.classify('\uff21\uff23\uff2d\uff25 CLOUD incident', value), value))
        self.assertFalse(services.matches(services.classify('canvaswork acmeXexample', value), value))
        value['selected_services'] = []
        self.assertTrue(services.matches({}, value))

    def test_reject_invalid_catalog_and_selections(self):
        for changes in ({'services': None}, {'services': [{'name': '', 'keywords': ['a']}]},
                        {'services': CATALOG * 2}, {'services': [{'name': 'A', 'keywords': []}]},
                        {'selected_services': ['unknown']}, {'selected_services': ['Acme Cloud'] * 2},
                        {'selected_services': [None]}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                services.selection({'services': CATALOG, **changes})

    def test_signatures_follow_selected_keyword_edits(self):
        value = {'services': deepcopy(CATALOG), 'selected_services': ['Acme Cloud']}
        before = services.signature(value)
        value['services'][1]['keywords'] = ['Other']
        self.assertEqual(before, services.signature(value))
        value['services'][0]['keywords'] = ['Other']
        self.assertNotEqual(before, services.signature(value))


class ServiceCollectionTests(unittest.TestCase):
    get = scope_tests.ScopeCollectionTests.get
    run_check = scope_tests.ScopeCollectionTests.run_check
    # Reuse the existing fully mocked publisher/AI/delivery fixture.
    def setUp(self):
        scope_tests.ScopeCollectionTests.setUp(self)
        self.args.services = deepcopy(CATALOG)
        self.args.selected_services = ['Acme Cloud']
        self.bodies = [('unrelated', 'An APT used phishing at a university.'),
                       ('match', 'An APT used phishing at a university with Acme Cloud.'),
                       ('second', 'An APT used phishing at a university with Canvas.')]

    def test_service_filters_before_ai_and_reconsiders_selection_changes(self):
        self.assertEqual(self.run_check(), 0)
        self.assertEqual(self.send.call_args.args[0]['title'], 'match')
        self.ai.assert_called_once()
        self.args.selected_services = ['Campus LMS']
        self.assertEqual(self.run_check(), 0)
        self.assertEqual(self.send.call_args.args[0]['title'], 'second')
        self.args.selected_services = []
        self.assertEqual(self.run_check(), 0)
        self.assertEqual(self.send.call_args.args[0]['title'], 'unrelated')
        self.assertEqual(self.send.call_count, 3)
        self.assertEqual(self.run_check(), 0)
        self.assertEqual(self.send.call_count, 3)

    def test_service_preview_is_scoped_and_does_not_send(self):
        self.args.dry_run = True
        self.assertEqual(self.run_check(), 0)
        reports = list((self.root / 'preview').glob('*.json'))
        self.assertEqual(len(reports), 1)
        report = json.loads(reports[0].read_text())
        self.assertEqual(report['title'], 'match')
        self.assertEqual(report['selected_services'], ['Acme Cloud'])
        self.send.assert_not_called()
        self.assertFalse((self.root / 'state/state.json').exists())

    def test_server_config_scopes_both_destinations(self):
        from osint_digest.server import app
        settings.initialize(self.root)
        config, revision = settings.load_config(self.root)
        config.update(services=deepcopy(CATALOG), selected_services=['Campus LMS'],
                      per_source_limit=1, sources=[self.source], webhooks=[
            {'name': str(i), 'url': f'https://discord.com/api/webhooks/{i}/offline', 'enabled': True}
            for i in (123, 456)])
        settings.save_config(self.root, config, revision)
        self.assertEqual(app.run_action(self.root, 'new'), 0)
        self.assertEqual([call.args[0]['title'] for call in self.send.call_args_list], ['second', 'second'])
        self.ai.assert_called_once()

    def test_cached_analysis_cannot_bypass_custom_keyword_changes(self):
        from osint_digest.core import collector as bot
        entry = {'title': 'match', 'source': 'Publisher', 'url': 'https://publisher.example/1'}
        filters = vars(self.args)
        report = bot.scoped_report(self.source, entry, 'education', filters=filters)
        self.ai.reset_mock()
        filters['services'][0]['keywords'] = ['Nonexistent service']
        self.assertIsNone(bot.scoped_report(self.source, entry, 'education', report, filters))
        self.ai.assert_not_called()

class PortalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        settings.initialize(self.root)
        config, revision = settings.load_config(self.root)
        config['profiles'] = {'openai': {'api_key': 'synthetic-secret', 'model': 'test'}}
        settings.save_config(self.root, config, revision)
        self.server, self.token = portal.make_server(self.root, 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close)

    def close(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def request(self, method='GET', body=None, headers=None, path='/api/settings'):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        actual = {'Authorization': 'Bearer ' + self.token, 'Content-Type': 'application/json'}
        actual.update(headers or {})
        connection.request(method, path, body=None if body is None else json.dumps(body), headers=actual)
        response = connection.getresponse()
        raw = response.read()
        result = (response.status, raw, dict(response.getheaders()))
        connection.close()
        return result

    def snapshot(self):
        code, raw, _ = self.request()
        self.assertEqual(code, 200)
        return json.loads(raw)

    def test_auth_origin_host_and_no_secrets(self):
        for headers, expected in (({'Authorization': ''}, 401), ({'Origin': 'https://evil.example'}, 403),
                                  ({'Host': 'evil.example'}, 403)):
            self.assertEqual(self.request(headers=headers)[0], expected)
        code, raw, headers = self.request()
        self.assertNotIn(b'synthetic-secret', raw)
        self.assertNotIn(b'api_key', raw)
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertIn("frame-ancestors 'none'", headers['Content-Security-Policy'])
        self.assertEqual(self.server.server_address[0], '127.0.0.1')
        self.assertEqual(self.request(path='/scan')[0], 404)

    def test_save_reload_stale_repeat_and_preserve_credentials(self):
        data = self.snapshot()
        body = {k: data[k] for k in ('revision', 'config')}
        body['config'].update(services=deepcopy(CATALOG), selected_services=['Acme Cloud'], interval_minutes=90)
        self.assertEqual(self.request('POST', body)[0], 200)
        self.assertEqual(self.request('POST', body)[0], 409)
        loaded = self.snapshot()
        self.assertEqual(loaded['config']['selected_services'], ['Acme Cloud'])
        self.assertEqual(loaded['config']['interval_minutes'], 90)
        self.assertEqual(settings.load_config(self.root)[0]['profiles']['openai']['api_key'], 'synthetic-secret')
        loaded['config']['selected_services'] = []
        self.assertEqual(self.request('POST', {k: loaded[k] for k in ('revision', 'config')})[0], 200)
        self.assertEqual(self.snapshot()['config']['selected_services'], [])

    def test_invalid_requests_leave_file_untouched(self):
        original = (self.root / 'server.json').read_bytes()
        for changes in ({'interval_minutes': 0}, {'enabled': True}, {'selected_services': ['Missing']},
                        {'provider': 'openai'}, {'services': [{'name': 'Bad', 'keywords': []}]}, {'sources': [{'name': 'Bad', 'feed': 'http://invalid.local', 'hosts': []}]}):
            data = self.snapshot()
            data['config'].update(changes)
            self.assertEqual(self.request('POST', {k: data[k] for k in ('revision', 'config')})[0], 400)
            self.assertEqual((self.root / 'server.json').read_bytes(), original)

    def test_cancel_is_a_reload_without_writes_and_old_config_loads(self):
        original = (self.root / 'server.json').read_bytes()
        data = self.snapshot()
        data['config']['interval_minutes'] = 180
        self.assertEqual(self.snapshot()['config']['interval_minutes'], 60)
        self.assertEqual((self.root / 'server.json').read_bytes(), original)
        config = json.loads(original)
        config.pop('services'); config.pop('selected_services')
        settings.atomic_json(self.root / 'server.json', config)
        before = (self.root / 'server.json').read_bytes()
        self.assertEqual(self.snapshot()['config']['selected_services'], [])
        self.assertEqual((self.root / 'server.json').read_bytes(), before)


class ExpandedPortalTests(PortalTests):
    def edit(self):
        view = self.snapshot()
        connection = view['connection']
        body = {k: view[k] for k in ('revision', 'config')}
        body['connection'] = {
            'provider': connection['provider'], 'ollama_url': connection['ollama_url'],
            'profiles': {p: {'model': v['model'], 'allow_paid': v['allow_paid'],
                             'key_action': 'keep', 'key_value': ''} for p, v in connection['profiles'].items()},
            'webhooks': [{**w, 'url_action': 'keep', 'url_value': ''} for w in connection['webhooks']],
        }
        return body

    def test_keep_replace_remove_keys_and_never_return_values(self):
        body = self.edit()
        body['config']['interval_minutes'] = 120
        self.assertEqual(self.request('POST', body)[0], 200)
        self.assertEqual(settings.load_config(self.root)[0]['profiles']['openai']['api_key'], 'synthetic-secret')
        body = self.edit()
        body['connection']['profiles']['openai'].update(key_action='replace', key_value='replacement-secret')
        code, raw, _ = self.request('POST', body)
        self.assertEqual(code, 200)
        self.assertNotIn(b'replacement-secret', raw)
        self.assertNotIn(b'synthetic-secret', raw)
        self.assertTrue(json.loads(raw)['connection']['profiles']['openai']['key_saved'])
        body = self.edit()
        body['connection']['profiles']['openai'].update(key_action='remove')
        self.assertEqual(self.request('POST', body)[0], 200)
        self.assertEqual(settings.load_config(self.root)[0]['profiles']['openai']['api_key'], '')

    def test_webhook_add_keep_replace_and_remove_without_echo(self):
        body = self.edit()
        body['connection']['webhooks'] = [{'id': None, 'name': 'Synthetic', 'enabled': True,
            'url_action': 'replace', 'url_value': 'https://discord.com/api/webhooks/123/private-token'}]
        code, raw, _ = self.request('POST', body)
        self.assertEqual(code, 200)
        self.assertNotIn(b'private-token', raw)
        body = self.edit()
        body['connection']['webhooks'][0]['name'] = 'Renamed'
        self.assertEqual(self.request('POST', body)[0], 200)
        self.assertEqual(settings.load_config(self.root)[0]['webhooks'][0]['url'], 'https://discord.com/api/webhooks/123/private-token')
        body = self.edit()
        body['connection']['webhooks'][0].update(url_action='replace', url_value='https://discord.com/api/webhooks/123/rotated-token')
        self.assertEqual(self.request('POST', body)[0], 200)
        body = self.edit()
        body['connection']['webhooks'] = []
        self.assertEqual(self.request('POST', body)[0], 200)
        self.assertEqual(settings.load_config(self.root)[0]['webhooks'], [])

    def test_invalid_secret_changes_and_stale_edits_preserve_file(self):
        original = (self.root / 'server.json').read_bytes()
        for action,value in [('replace',''),('keep','uncommitted-secret'),('remove','uncommitted-secret')]:
            body = self.edit()
            body['connection']['profiles']['openai'].update(key_action=action,key_value=value)
            code,raw,_ = self.request('POST', body)
            self.assertEqual(code,400)
            self.assertNotIn(b'uncommitted-secret',raw)
            self.assertEqual((self.root / 'server.json').read_bytes(),original)
        body = self.edit()
        body['connection']['profiles']['openai'].update(key_action='replace',key_value='never-written')
        body['revision']='stale'
        self.assertEqual(self.request('POST',body)[0],409)
        self.assertEqual((self.root / 'server.json').read_bytes(),original)

    def test_sources_can_be_added_edited_removed_and_private_hosts_rejected(self):
        body=self.edit()
        body['config']['sources']=[{'name':'Example','feed':'https://publisher.example/rss','hosts':[],'enabled':True}]
        self.assertEqual(self.request('POST',body)[0],200)
        source=settings.load_config(self.root)[0]['sources'][0]
        self.assertEqual(source['hosts'],['publisher.example'])
        body=self.edit();body['config']['sources'][0]['feed']='https://publisher.example/feed'
        self.assertEqual(self.request('POST',body)[0],200)
        original=(self.root/'server.json').read_bytes()
        body=self.edit();body['config']['sources'][0]['feed']='https://127.0.0.1/feed'
        self.assertEqual(self.request('POST',body)[0],400)
        self.assertEqual((self.root/'server.json').read_bytes(),original)
        body=self.edit();body['config']['sources']=[]
        self.assertEqual(self.request('POST',body)[0],200)


class HttpsOriginTests(unittest.TestCase):
    def test_external_origin_requires_exact_https_origin(self):
        for origin in ('http://example.test', 'https://example.test/path', 'https://user@example.test',
                       'https://example.test?x=1', 'https://example.test#x', 'https://example.test:bad'):
            with self.subTest(origin=origin), self.assertRaises(settings.SettingsError):
                portal.make_server(Path('.'),0,external_origin=origin)

    def test_proxy_origin_still_uses_loopback_and_requires_session_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);settings.initialize(root)
            server,token=portal.make_server(root,0,external_origin='https://osint.example.test')
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            try:
                self.assertEqual(server.server_address[0],'127.0.0.1')
                for headers,expected in [({'Host':'osint.example.test','Origin':'https://osint.example.test','Authorization':'Bearer '+token},200),
                                         ({'Host':'osint.example.test','Origin':'http://osint.example.test','Authorization':'Bearer '+token},403),
                                         ({'Host':'osint.example.test','Origin':'https://osint.example.test'},401),
                                         ({'Host':'other.example.test','Authorization':'Bearer '+token},403)]:
                    conn=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=3)
                    conn.request('GET','/api/settings',headers=headers)
                    response=conn.getresponse();response.read();conn.close()
                    self.assertEqual(response.status,expected)
            finally:
                server.shutdown();thread.join();server.server_close()


class PortalLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        settings.initialize(self.root)

    def test_success_closes_listener_but_invalid_and_stale_saves_do_not(self):
        server, token = portal.make_server(self.root, 0, close_after_save=True)
        stop = threading.Event()
        with patch.object(portal, 'make_server', return_value=(server, token)), redirect_stdout(io.StringIO()):
            thread = threading.Thread(target=portal.serve_portal,
                                      args=(self.root, 0, stop), kwargs={'close_after_save': True})
            thread.start()
            def post(data):
                conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)
                conn.request('POST', '/api/settings', json.dumps(data),
                             {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
                response = conn.getresponse()
                result = response.status, json.loads(response.read())
                conn.close()
                return result
            try:
                data = portal.snapshot(self.root)
                body = {k: data[k] for k in ('revision', 'config')}
                body['config']['interval_minutes'] = 0
                self.assertEqual(post(body)[0], 400)
                self.assertFalse(server.saved)
                body['config']['interval_minutes'] = 90
                body['revision'] = 'stale'
                self.assertEqual(post(body)[0], 409)
                self.assertFalse(server.saved)
                body['revision'] = data['revision']
                code, response = post(body)
                self.assertEqual(code, 200)
                self.assertTrue(response['closing'])
                thread.join(3)
                self.assertFalse(thread.is_alive())
                self.assertEqual(settings.load_config(self.root)[0]['interval_minutes'], 90)
                with self.assertRaises(OSError):
                    post(body)
            finally:
                stop.set()
                thread.join(6)
                server.server_close()

    def test_idle_timeout_closes_without_writing(self):
        original = (self.root / 'server.json').read_bytes()
        server, token = portal.make_server(self.root, 0)
        server.last_activity = 0
        with patch.object(portal, 'make_server', return_value=(server, token)), \
                patch.object(portal.time, 'monotonic', return_value=31), redirect_stdout(io.StringIO()):
            self.assertEqual(portal.serve_portal(self.root, 0, threading.Event(), idle_timeout=30), 0)
        self.assertEqual(server.fileno(), -1)
        self.assertEqual((self.root / 'server.json').read_bytes(), original)

    def test_invalid_timeout_is_rejected_before_listening(self):
        for value in (0, 29, 3601, True):
            with self.subTest(value=value), patch.object(portal, 'make_server') as create:
                with self.assertRaises(settings.SettingsError):
                    portal.serve_portal(self.root, 0, threading.Event(), idle_timeout=value)
                create.assert_not_called()


if __name__ == '__main__':
    unittest.main()
