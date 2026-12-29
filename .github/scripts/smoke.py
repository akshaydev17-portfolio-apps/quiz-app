#!/usr/bin/env python3
"""Smoke-check a deployed Quiz Room at a base URL.

    python3 .github/scripts/smoke.py https://preprod.akshayprabhakant.com --host preprod
    python3 .github/scripts/smoke.py https://akshayprabhakant.com --host live

The two hosts sit behind different sign-in layouts, so the same requests have different
right answers:

--host preprod: the whole hostname is behind one Cloudflare Access app, and the requests
carry the service token "preprod-checks" (CF_ACCESS_CLIENT_ID, CF_ACCESS_CLIENT_SECRET),
which passes it. deploy.yml runs this after every pre-prod deploy.

  1. /quiz answers 200 with the Quiz Room page, composed by site-shell-preprod (the
     x-site-shell header names this app, and the page carries the PRE-PROD ribbon);
  2. the first script the page links under /quiz/_next/ answers 200;
  3. a page under the prefix, /quiz/play, answers 200 with its page, composed;
  4. /quiz/api/me and /quiz/api/attempts answer 401 {"error": "sign-in required"} from the
     API Worker. The service token is a machine, not a person: it carries no email, so the
     API must treat it as nobody (backend/quiz_app/auth.py). A 200 here would mean a
     machine was taken for a signed-in person, and fails the check;
  5. /quiz/api/public/topics, the read-only list the API gives with nobody signed in,
     answers 200 with a JSON object holding a "topics" list: the API Worker read its
     database. Nothing of the answer is printed;
  6. /quizfoo, which the route quiz* also catches, is not answered with a Quiz Room page.

--host live: signed out, with no token (none is ever sent to the live host). GitHub's
runners are answered 403 by the zone's bot protection, so this is for a machine outside
it, after a release.

  1. /quiz answers with the Quiz Room page, composed by the live site-shell (no PRE-PROD
     ribbon), or sends the request to the Access login: which of the two depends on
     whether the signed-out View is switched on in Access (docs/adr/0009), so both pass
     and the line says which it was. When it is the page, the first script it links
     must answer 200;
  2. /quiz/play and /quiz/api/me send a signed-out request to the Access login, a
     redirect to <team>.cloudflareaccess.com;
  3. /quizfoo is not answered with a Quiz Room page.

A new deployment is given --wait seconds (default 180) to start answering: until then the
first page is asked again while it is not the page, and a later request while it is
answered 404. No other answer is asked for twice.

No redirect is followed, and the token's two headers go to the base URL's own host only,
so they cannot leave it. Exits 0 only when every check passed, 1 otherwise. It only sends
GET requests, and never prints a body.
"""
import argparse
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

APP = '/quiz'
TITLE = '<title>The Quiz Room</title>'
SHELL_APP = 'app=quiz'
# What site-shell-preprod adds to every page it composes (site-themes, shell/preprod.ts).
RIBBON = re.compile(r'<style data-site-shell>[^<]*PRE-PROD')
CHUNK = re.compile(r'"(/quiz/_next/static/[^"]+\.js)"')
SIGN_IN_REQUIRED = {'error': 'sign-in required'}
ACCESS_HEADERS = {'CF_ACCESS_CLIENT_ID': 'CF-Access-Client-Id', 'CF_ACCESS_CLIENT_SECRET': 'CF-Access-Client-Secret'}
USER_AGENT = 'quiz-app-smoke/1'
PREPROD_LABEL = 'preprod.'


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is an answer to report, never a request to follow."""

    def redirect_request(self, *args, **kwargs):
        return None


class Response:
    def __init__(self, status, headers, body):
        self.status, self.headers, self.body = status, headers, body

    @property
    def text(self):
        return self.body.decode('utf-8', 'replace')

    def header(self, name):
        return self.headers.get(name) or ''


def access_headers(environ):
    """The service token's two headers, or {} unless both values are set."""
    values = {header: (environ.get(name) or '').strip() for name, header in ACCESS_HEADERS.items()}
    return values if all(values.values()) else {}


def _origin(url):
    u = urlparse(url)
    return f'{u.scheme}://{u.netloc}'.lower()


class Client:
    """GETs that follow no redirect and give the gate's headers to the base URL's host only."""

    def __init__(self, base, gate_headers, timeout=60):
        self.base = base.rstrip('/')
        self.origin = _origin(self.base)
        self.gate_headers = gate_headers
        self.timeout = timeout
        self.opener = urllib.request.build_opener(_NoRedirect)

    def get(self, url):
        if url.startswith('/'):
            url = self.base + url
        headers = {'user-agent': USER_AGENT}
        if _origin(url) == self.origin:
            headers.update(self.gate_headers)
        try:
            try:
                r = self.opener.open(urllib.request.Request(url, headers=headers), timeout=self.timeout)
            except urllib.error.HTTPError as e:
                r = e  # an error status is an answer too
            with r:
                return Response(r.status, r.headers, r.read())
        except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
            return Response(0, {}, str(getattr(e, 'reason', e)).encode())


def at_login(res):
    """Whether the answer is Access sending the request to its login."""
    host = urlparse(res.header('location')).hostname or ''
    return 300 <= res.status < 400 and host.endswith('.cloudflareaccess.com')


def is_page(res):
    """Whether the answer is a Quiz Room page, as built."""
    return res.status == 200 and res.header('content-type').startswith('text/html') and TITLE in res.text


def describe(res):
    """An answer in a few words, for a failure line. Never a body: a page or an API answer of pre-prod may hold real rows."""
    if res.status == 0:
        return f'no answer ({res.text})'
    said = f'{res.status}'
    if res.header('location'):
        said += f' to {urlparse(res.header("location")).hostname or res.header("location")}'
    if res.header('content-type'):
        said += f', {res.header("content-type").split(";")[0]}'
    if res.header('cf-mitigated'):
        said += f', cf-mitigated: {res.header("cf-mitigated")}'
    return said


TOKEN_NOT_ADMITTED = 'sent to the Access login: the service token is not set, is wrong, or is not admitted by the gate'


def page_problem(res, host):
    """Why an answer is not the composed Quiz Room page for this host, or None."""
    if at_login(res):
        return TOKEN_NOT_ADMITTED if host == 'preprod' else 'sent to the Access login'
    if not is_page(res):
        return f'not the Quiz Room page ({describe(res)})'
    if SHELL_APP not in res.header('x-site-shell'):
        return f'not composed by site-shell (x-site-shell: {res.header("x-site-shell") or "none"})'
    ribbon = bool(RIBBON.search(res.text))
    if host == 'preprod' and not ribbon:
        return 'composed without the PRE-PROD ribbon, so not by site-shell-preprod'
    if host == 'live' and ribbon:
        return 'carries the PRE-PROD ribbon, so the live page is composed by the pre-prod shell'
    return None


def api_refuses_nobody(res):
    """Why an answer is not the API Worker's own 401 for a request with no identity, or None."""
    if res.status == 200:
        return 'answered 200: the API took a request with no person behind it for a signed-in user'
    if at_login(res):
        return TOKEN_NOT_ADMITTED
    try:
        body = json.loads(res.text)
    except ValueError:
        body = None
    if res.status != 401 or body != SIGN_IN_REQUIRED:
        return f'not the API Worker\'s 401 {json.dumps(SIGN_IN_REQUIRED)} ({describe(res)})'
    return None


def public_list_problem(res):
    """Why an answer is not the API's public list, read from its database, or None."""
    if at_login(res):
        return TOKEN_NOT_ADMITTED
    try:
        body = json.loads(res.text)
    except ValueError:
        body = None
    if res.status != 200 or not isinstance(body, dict) or not isinstance(body.get('topics'), list):
        return f'not a JSON object with a "topics" list ({describe(res)})'
    return None


def run(client, host, wait=180, pause=5, log=print):
    """Every check, in order. Returns the number that failed."""
    failed = 0

    def check(label, problem):
        nonlocal failed
        failed += problem is not None
        log(f'{"ok  " if problem is None else "FAIL"}  {label}' + (f': {problem}' if problem else ''))

    # A new deployment takes a moment to answer, and on routes seconds old a request has
    # been answered 404 and then 200 (election-atlas, CI run 52370744122). So until the
    # deadline the first page is asked again while it is not the page, and any later
    # request while it is answered 404. No other answer is asked for twice.
    deadline = time.monotonic() + wait

    def settled(path, unsettled=lambda res: res.status == 404):
        res = client.get(path)
        while unsettled(res) and time.monotonic() < deadline:
            time.sleep(pause)
            res = client.get(path)
        return res

    home = settled(APP, lambda res: page_problem(res, host) is not None and not at_login(res))
    shell = 'site-shell-preprod' if host == 'preprod' else 'the live site-shell'
    behind_sign_in = host == 'live' and at_login(home)
    if behind_sign_in:
        # The signed-out View is not switched on in Access: /quiz asks for sign-in, as every other page does.
        check(f'{APP} sends a signed-out request to the Access login (the signed-out View is off)', None)
    else:
        check(f'{APP} is the Quiz Room page, composed by {shell}', page_problem(home, host))
        chunk = CHUNK.search(home.text) if is_page(home) else None
        if chunk is None:
            check(f'the page links a script under {APP}/_next/', 'no such link in the page')
        else:
            res = settled(chunk.group(1))
            ok = res.status == 200 and 'javascript' in res.header('content-type')
            check(f'{chunk.group(1)} answers', None if ok else describe(res))

    play = settled(f'{APP}/play')
    if host == 'preprod':
        check(f'{APP}/play is its page, composed by {shell}', page_problem(play, host))
        for path in (f'{APP}/api/me', f'{APP}/api/attempts'):
            check(f'{path} answers the service token 401, as nobody', api_refuses_nobody(settled(path)))
        check(f'{APP}/api/public/topics answers with the public list, read from the database',
              public_list_problem(settled(f'{APP}/api/public/topics')))
    else:
        check(f'{APP}/play sends a signed-out request to the Access login', None if at_login(play) else describe(play))
        me = settled(f'{APP}/api/me')
        check(f'{APP}/api/me sends a signed-out request to the Access login', None if at_login(me) else describe(me))

    outside = client.get(f'{APP}foo')
    check(f'{APP}foo is outside the app and is not answered with its page',
          'answered with a Quiz Room page' if is_page(outside) else None)
    log(f'       ({APP}foo answered {describe(outside)})')
    return failed


def main(argv=None, environ=os.environ):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('base', help='https://preprod.akshayprabhakant.com or https://akshayprabhakant.com')
    parser.add_argument('--host', choices=['preprod', 'live'], required=True)
    parser.add_argument('--wait', type=int, default=180, help='seconds a new deployment is given to start answering')
    args = parser.parse_args(argv)
    hostname = urlparse(args.base).hostname or ''
    if (args.host == 'preprod') != hostname.startswith(PREPROD_LABEL):
        print(f'FAIL  {args.base} is not the {args.host} host: the pre-prod hostname starts with "{PREPROD_LABEL}", '
              'and the service token goes to no other')
        return 1
    gate = access_headers(environ) if args.host == 'preprod' else {}
    if args.host == 'preprod' and not gate:
        print('FAIL  CF_ACCESS_CLIENT_ID and CF_ACCESS_CLIENT_SECRET are not both set: without the service token '
              'nothing behind the sign-in gate can be checked. Nothing was checked.')
        return 1
    failed = run(Client(args.base, gate), args.host, wait=args.wait)
    print(f'{failed} check(s) failed' if failed else f'every check passed on {args.base}')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
