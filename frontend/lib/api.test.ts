import assert from 'node:assert/strict';
import { afterEach, test } from 'node:test';
import {
  ApiError,
  AUTH_RETRY_DELAY_MS,
  getMe,
  getPublicSet,
  getPublicTopics,
  getTopics,
  isSessionExpired,
  isSignedOut,
  isStaleRevision,
  saveAnswer,
  updateAdminSet,
} from './api.ts';

const realFetch = globalThis.fetch;
afterEach(() => {
  globalThis.fetch = realFetch;
});

function captureFetch(): RequestInit[] {
  const inits: RequestInit[] = [];
  globalThis.fetch = (async (_url: unknown, init?: RequestInit) => {
    inits.push(init ?? {});
    return new Response(null, { status: 204 });
  }) as typeof fetch;
  return inits;
}

test('saveAnswer passes keepalive through to fetch', async () => {
  const inits = captureFetch();
  await saveAnswer('a1', 3, { option_ids: [7] }, undefined, true);
  assert.equal(inits[0].keepalive, true);
  assert.equal(inits[0].method, 'PUT');
  assert.equal(inits[0].body, JSON.stringify({ option_ids: [7] }));
});

test('a typed answer is sent as text, verbatim', async () => {
  const inits = captureFetch();
  await saveAnswer('a1', 4, { text: '  Each model learns\nits own space. ' });
  assert.equal(inits[0].method, 'PUT');
  assert.equal(inits[0].body, JSON.stringify({ text: '  Each model learns\nits own space. ' }));
});

test('an ordinary save is not keepalive and carries its abort signal', async () => {
  const inits = captureFetch();
  const controller = new AbortController();
  await saveAnswer('a1', 3, { option_ids: [7] }, controller.signal);
  assert.ok(!inits[0].keepalive);
  assert.equal(inits[0].signal, controller.signal);
});

/** Answers each fetch with the next scripted response, recording every call's init. */
function scriptFetch(...responses: (() => Response)[]): RequestInit[] {
  const inits: RequestInit[] = [];
  globalThis.fetch = (async (_url: unknown, init?: RequestInit) => {
    inits.push(init ?? {});
    const next = responses.shift();
    if (!next) throw new Error('unexpected extra fetch');
    return next();
  }) as typeof fetch;
  return inits;
}

const status = (code: number, body?: unknown) => () =>
  new Response(body === undefined ? null : JSON.stringify(body), { status: code });

test('one transient 401 is retried after a pause and the retry wins', async () => {
  const inits = scriptFetch(status(401, { error: 'sign-in required' }), status(200, { topics: [] }));
  const started = Date.now();
  assert.deepEqual(await getTopics(), { topics: [] });
  assert.equal(inits.length, 2);
  assert.ok(Date.now() - started >= AUTH_RETRY_DELAY_MS - 20, 'the retry waits first');
});

test('two 401s in a row are a session expiry, with exactly one retry', async () => {
  const inits = scriptFetch(status(401), status(401));
  await assert.rejects(getMe(), (err) => isSessionExpired(err) && !isSignedOut(err));
  assert.equal(inits.length, 2);
});

test('the retry resends the same method and body', async () => {
  const inits = scriptFetch(status(401), status(204));
  await saveAnswer('a1', 3, { option_ids: [7] });
  assert.equal(inits.length, 2);
  assert.equal(inits[1].method, 'PUT');
  assert.equal(inits[1].body, JSON.stringify({ option_ids: [7] }));
});

const opaque = () => {
  const res = new Response(null, { status: 200 });
  Object.defineProperty(res, 'type', { value: 'opaqueredirect' });
  return res;
};

test('an Access redirect is not retried', async () => {
  const inits = scriptFetch(opaque);
  await assert.rejects(getMe(), (err) => isSessionExpired(err));
  assert.equal(inits.length, 1);
});

test('an Access redirect reads as signed out; a real 401 from the Worker does not', async () => {
  scriptFetch(opaque);
  await assert.rejects(getMe(), (err) => isSignedOut(err) && err instanceof ApiError && err.status === 401);
  scriptFetch(status(401), status(401));
  await assert.rejects(getMe(), (err) => isSessionExpired(err) && !isSignedOut(err));
  scriptFetch(status(500, { error: 'boom' }));
  await assert.rejects(getMe(), (err) => !isSignedOut(err));
});

test('the public reads hit /public/topics and /public/sets/{id}', async () => {
  const urls: string[] = [];
  globalThis.fetch = (async (url: unknown) => {
    urls.push(String(url));
    return new Response(JSON.stringify({ topics: [] }), { status: 200 });
  }) as typeof fetch;
  await getPublicTopics();
  await getPublicSet(7);
  assert.deepEqual(urls, ['/quiz/api/public/topics', '/quiz/api/public/sets/7']);
});

test('other failures are not retried', async () => {
  const inits = scriptFetch(status(500, { error: 'boom' }));
  await assert.rejects(getTopics(), (err) => err instanceof ApiError && err.status === 500);
  assert.equal(inits.length, 1);
});

const json = (status: number, body: unknown) => () =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });

test('a save sends the revision it read in the body', async () => {
  const inits = scriptFetch(json(200, { id: 4, name: 'Set 1', revision: 8 }));
  const saved = await updateAdminSet(4, { title: 'T', questions: [], revision: 7 });
  assert.equal(inits[0].method, 'PUT');
  assert.equal(JSON.parse(String(inits[0].body)).revision, 7);
  assert.equal(saved.revision, 8);
});

test('a save refused for a stale revision is told apart from every other failure', async () => {
  scriptFetch(json(409, { error: 'this set has changed since revision 7 of it was read', code: 'stale_revision' }));
  const stale = await updateAdminSet(4, { revision: 7 }).catch((e) => e);
  assert.ok(stale instanceof ApiError);
  assert.equal(stale.code, 'stale_revision');
  assert.ok(isStaleRevision(stale));

  // The other 409 the edit route gives (the set's number is taken, ADR 0016) carries no code.
  scriptFetch(json(409, { error: 'another set already has this set\'s number' }));
  const taken = await updateAdminSet(4, { revision: 7 }).catch((e) => e);
  assert.equal(taken.status, 409);
  assert.ok(!isStaleRevision(taken));

  scriptFetch(json(422, { error: 'revision must be a positive whole number', code: 'stale_revision' }));
  assert.ok(!isStaleRevision(await updateAdminSet(4, {}).catch((e) => e)));
  assert.ok(!isStaleRevision(new Error('offline')));
});
