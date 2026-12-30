"""The smoke check against a stand-in deployment.

Run: python3 -B .github/scripts/test_smoke.py

The stand-in is a local HTTP server that answers the way the pre-prod host is meant to: it
lets nothing through without the service token's two headers and then serves the pages
composed with the PRE-PROD ribbon, an API that answers 401 to a request with no identity,
the API's public list, and the release-notes page. Each test
breaks one thing and the check must fail on it.

These show what smoke.py does with an answer. That the real host gives these answers,
only a request to it shows.
"""

import contextlib
import io
import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import smoke  # noqa: E402

TOKEN = {'CF_ACCESS_CLIENT_ID': 'the-id.access', 'CF_ACCESS_CLIENT_SECRET': 'the-secret'}
GATE = smoke.access_headers(TOKEN)
LOGIN = 'https://team.cloudflareaccess.com/cdn-cgi/access/login/host'
CHUNK = '/quiz/_next/static/chunks/webpack-0123456789abcdef.js'
RIBBON = '<style data-site-shell>html::before{content:"PRE-PROD"}</style>'
PREPROD_PATHS = ['/quiz', CHUNK, '/quiz/play', '/quiz/api/me', '/quiz/api/attempts', '/quiz/api/public/topics', '/quiz/release-notes', '/quizfoo']
# The release-notes page's place for its notes, as site-shell draws it (site-themes, shell/releaseNotes.ts).
NO_NOTES = '<p class="none" data-release-notes>No release notes yet.</p>'
SOME_NOTES = '<main data-release-notes>\n<section><h2>v1.0.0</h2><ul><li>A line of the notes.</li></ul></section>\n</main>'


def page(ribbon, body='', title='The Quiz Room'):
    return (f'<!DOCTYPE html><html><head><title>{title}</title>{RIBBON if ribbon else ""}</head>'
            f'<body>{body}<script src="{CHUNK}" async=""></script></body></html>')


class StandIn:
    """The pre-prod host. `faults` names the things broken in it; `seen` is every request it got."""

    def __init__(self, faults=()):
        self.faults, self.seen = set(faults), []
        stand_in = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                stand_in.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
                status, headers, body = stand_in.answer(self.path, self.headers)
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header('content-length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.base = f'http://127.0.0.1:{self.server.server_port}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def has(self, fault):
        return fault in self.faults

    def html(self, body='', title='The Quiz Room'):
        composed = {} if self.has('not_composed') else {'x-site-shell': 'b1d2; app=quiz'}
        return 200, {'content-type': 'text/html; charset=utf-8', **composed}, page(not self.has('wrong_shell'), body, title).encode()

    def answer(self, path, headers):
        login = 302, {'location': LOGIN}, b''
        not_found = 404, {'content-type': 'text/html'}, b'<html>404</html>'
        passed = all(headers.get(name) == value for name, value in GATE.items())
        if not passed or self.has('token_refused'):
            return login
        if self.has('cloudflare_403'):
            return 403, {'content-type': 'text/html', 'cf-mitigated': 'challenge'}, b'<html>Just a moment...</html>'
        if path == '/quiz':
            if self.has('page_500'):
                return 500, {'content-type': 'text/plain'}, b'error'
            if self.has('redirect_elsewhere'):
                return 302, {'location': self.faults_target + '/quiz'}, b''
            return self.html()
        if path == CHUNK:
            if self.has('chunk_404'):
                return not_found
            return 200, {'content-type': 'application/javascript; charset=utf-8'}, b'console.log(1)'
        if path.startswith('/quiz/api/public/'):
            if self.has('public_500'):
                return 500, {'content-type': 'application/json'}, b'{"error": "internal: a row of the copy"}'
            if self.has('public_not_the_list'):
                return 200, {'content-type': 'application/json'}, b'{"sets": []}'
            return 200, {'content-type': 'application/json', 'cache-control': 'public, max-age=60'}, b'{"topics": [{"id": 1, "name": "A real topic"}]}'
        if path.startswith('/quiz/api/'):
            if self.has('api_200'):
                return 200, {'content-type': 'application/json'}, b'{"email": "token@machine"}'
            if self.has('api_404'):
                return not_found
            return 401, {'content-type': 'application/json'}, json.dumps({'error': 'sign-in required'}).encode()
        if path == '/quiz/play':
            if self.has('play_404'):
                return not_found
            return self.html()
        if path == '/quiz/release-notes':
            if self.has('notes_404'):
                return not_found
            title = 'Release notes: Quiz Room'
            if self.has('notes_bare'):  # the Worker's own list, when site-shell cannot draw the page
                return 200, {'content-type': 'text/html; charset=utf-8'}, page(False, NO_NOTES, title).encode()
            if self.has('notes_no_place'):
                return self.html(title=title)
            if self.has('notes_twice'):
                return self.html(SOME_NOTES + NO_NOTES, title)
            return self.html(SOME_NOTES if self.has('notes_recorded') else NO_NOTES, title)
        if path == '/quizfoo' and self.has('outside_served'):
            return self.html()
        return not_found


class Case(unittest.TestCase):
    def stand_in(self, faults=()):
        deployment = StandIn(faults)
        self.addCleanup(deployment.close)
        return deployment

    def check(self, faults=(), gate=GATE):
        """(failed count, the lines printed, the stand-in) for one run against a stand-in."""
        deployment = self.stand_in(faults)
        lines = []
        failed = smoke.run(smoke.Client(deployment.base, gate, timeout=10), wait=0, pause=0, log=lines.append)
        return failed, lines, deployment

    def assertFails(self, fault, *fragments, gate=GATE):
        failed, lines, _ = self.check([fault], gate=gate)
        self.assertGreater(failed, 0, f'{fault}: expected the check to fail\n' + '\n'.join(lines))
        for fragment in fragments:
            self.assertTrue(any(line.startswith('FAIL') and fragment in line for line in lines), f'{fragment!r} not in a FAIL line of:\n' + '\n'.join(lines))


class Passes(Case):
    def test_a_sound_pre_prod_deployment(self):
        failed, lines, deployment = self.check()
        self.assertEqual(failed, 0, '\n'.join(lines))
        self.assertEqual([path for path, _ in deployment.seen], PREPROD_PATHS)
        self.assertIn('       (/quiz/release-notes shows no notes: nothing is recorded in pre-prod\'s store, or it could not be read)', lines)

    def test_a_deployment_whose_store_holds_notes_and_says_which_without_a_line_of_them(self):
        failed, lines, _ = self.check(['notes_recorded'])
        self.assertEqual(failed, 0, '\n'.join(lines))
        self.assertIn('       (/quiz/release-notes shows the notes of pre-prod\'s store)', lines)
        for line in lines:
            self.assertNotIn('A line of the notes.', line)
            self.assertNotIn('v1.0.0', line)


class Fails(Case):
    def test_without_the_token_everything_ends_at_the_login(self):
        self.assertFails('nothing', 'sent to the Access login: the service token is not set', gate={})

    def test_a_token_the_gate_does_not_admit(self):
        self.assertFails('token_refused', '/quiz is the Quiz Room page', 'sent to the Access login')

    def test_cloudflare_refusing_the_client_before_the_worker(self):
        self.assertFails('cloudflare_403', 'not the Quiz Room page (403, text/html, cf-mitigated: challenge)',
                         "not the API Worker's 401", 'not a JSON object with a "topics" list')

    def test_the_page_not_answering(self):
        self.assertFails('page_500', '/quiz is the Quiz Room page', 'no such link in the page')

    def test_a_page_site_shell_did_not_compose(self):
        self.assertFails('not_composed', 'not composed by site-shell (x-site-shell: none)')

    def test_a_page_composed_by_the_live_shell(self):
        self.assertFails('wrong_shell', 'without the PRE-PROD ribbon, so not by site-shell-preprod')

    def test_the_pages_script_missing(self):
        self.assertFails('chunk_404', f'{CHUNK} answers: 404')

    def test_a_page_under_the_prefix_not_served(self):
        self.assertFails('play_404', '/quiz/play is its page')

    def test_the_api_taking_the_machine_token_for_a_person(self):
        self.assertFails('api_200', '/quiz/api/me answers the service token 401, as nobody: answered 200',
                         '/quiz/api/attempts answers the service token 401, as nobody: answered 200')

    def test_the_api_route_not_reaching_the_api_worker(self):
        self.assertFails('api_404', "not the API Worker's 401")

    def test_the_api_not_reading_its_database(self):
        self.assertFails('public_500', '/quiz/api/public/topics answers with the public list', '(500, application/json)')

    def test_a_public_answer_that_is_not_the_list(self):
        self.assertFails('public_not_the_list', 'not a JSON object with a "topics" list (200, application/json)')

    def test_the_release_notes_page_not_served(self):
        self.assertFails('notes_404', '/quiz/release-notes is its page', 'not the Quiz Room page (404, text/html)')

    def test_the_bare_list_in_place_of_the_release_notes_page(self):
        self.assertFails('notes_bare', '/quiz/release-notes is its page', 'not composed by site-shell')

    def test_a_release_notes_page_with_no_place_for_the_notes(self):
        self.assertFails('notes_no_place', '0 places for the release notes in the page, not one')

    def test_a_release_notes_page_holding_the_notes_and_the_line_it_was_built_with(self):
        self.assertFails('notes_twice', '2 places for the release notes in the page, not one')

    def test_a_path_outside_the_app_served_as_the_app(self):
        self.assertFails('outside_served', '/quizfoo is outside the app', 'answered with a Quiz Room page')


class ANewDeployment(Case):
    """Routes seconds old have answered 404 and then 200; the check asks again, for a bounded time."""

    def settling(self, slow_path, answers_404):
        deployment = self.stand_in()
        answer, left = deployment.answer, {'n': answers_404}

        def at_first_404(path, headers):
            if path == slow_path and left['n'] > 0:
                left['n'] -= 1
                return 404, {'content-type': 'text/html'}, b'<html>404</html>'
            return answer(path, headers)

        deployment.answer = at_first_404
        lines = []
        return smoke.run(smoke.Client(deployment.base, GATE, timeout=10), wait=5, pause=0.01, log=lines.append), lines, deployment

    def test_a_request_answered_404_at_first_is_asked_again(self):
        for path in ('/quiz', CHUNK, '/quiz/play', '/quiz/api/me', '/quiz/api/public/topics', '/quiz/release-notes'):
            failed, lines, deployment = self.settling(path, 3)
            self.assertEqual(failed, 0, f'{path}\n' + '\n'.join(lines))
            self.assertEqual([seen for seen, _ in deployment.seen].count(path), 4, path)

    def test_one_still_404_at_the_deadline_fails(self):
        failed, lines, _ = self.settling('/quiz/api/me', 10**9)
        self.assertEqual(failed, 1, '\n'.join(lines))

    def test_no_other_answer_is_asked_for_twice(self):
        deployment = self.stand_in(['api_200', 'public_500'])
        smoke.run(smoke.Client(deployment.base, GATE, timeout=10), wait=5, pause=0.01, log=lambda line: None)
        paths = [path for path, _ in deployment.seen]
        self.assertEqual(len(paths), len(set(paths)), paths)

    def test_the_path_outside_the_app_is_asked_once_since_404_is_its_right_answer(self):
        failed, _, deployment = self.settling('/nowhere', 0)
        self.assertEqual(failed, 0)
        self.assertEqual([path for path, _ in deployment.seen].count('/quizfoo'), 1)


class TheToken(Case):
    def test_it_goes_with_every_request_to_the_base_urls_host(self):
        _, _, deployment = self.check()
        for path, headers in deployment.seen:
            self.assertEqual(headers.get('cf-access-client-id'), 'the-id.access', path)
            self.assertEqual(headers.get('cf-access-client-secret'), 'the-secret', path)

    def test_it_is_not_sent_to_another_host(self):
        deployment, elsewhere = self.stand_in(), self.stand_in()
        client = smoke.Client(deployment.base, GATE, timeout=10)
        client.get(elsewhere.base + '/quiz')
        self.assertEqual(len(elsewhere.seen), 1)
        self.assertNotIn('cf-access-client-id', elsewhere.seen[0][1])
        self.assertNotIn('cf-access-client-secret', elsewhere.seen[0][1])

    def test_a_redirect_to_another_host_is_reported_not_followed(self):
        elsewhere = self.stand_in()
        deployment = self.stand_in(['redirect_elsewhere'])
        deployment.faults_target = elsewhere.base
        lines = []
        failed = smoke.run(smoke.Client(deployment.base, GATE, timeout=10), wait=0, pause=0, log=lines.append)
        self.assertGreater(failed, 0)
        self.assertEqual(elsewhere.seen, [], 'the redirect was followed')
        self.assertTrue(any('not the Quiz Room page (302 to 127.0.0.1' in line for line in lines), lines)

    def main(self, argv, environ):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = smoke.main(argv, environ)
        return code, out.getvalue()

    def test_it_refuses_a_host_that_is_not_the_pre_prod_one(self):
        code, said = self.main(['https://akshayprabhakant.com'], TOKEN)
        self.assertEqual(code, 1)
        self.assertIn('is not the pre-prod host', said)

    def test_without_the_token_it_checks_nothing_and_fails(self):
        for environ in ({}, {'CF_ACCESS_CLIENT_ID': 'the-id.access'}, {'CF_ACCESS_CLIENT_ID': ' ', 'CF_ACCESS_CLIENT_SECRET': 'x'}):
            code, said = self.main(['https://preprod.akshayprabhakant.com'], environ)
            self.assertEqual(code, 1, environ)
            self.assertIn('Nothing was checked', said)

    def test_no_line_ever_prints_a_body(self):
        for faults in ([], ['api_200'], ['public_500']):
            _, lines, _ = self.check(faults)
            for secret in ('token@machine', 'A real topic', 'a row of the copy'):
                self.assertFalse(any(secret in line for line in lines), lines)


if __name__ == '__main__':
    unittest.main()
