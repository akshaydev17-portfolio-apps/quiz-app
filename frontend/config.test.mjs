// Both Worker configs as wrangler's own reader resolves them, for the live Workers (the top
// level) and for pre-prod (env.preprod). `portfolio-app check-env` reads the files as
// written; this reads what a deploy would be given. Wrangler copies routes, workers_dev,
// preview_urls and triggers from the top level into an environment that does not state
// them, so a pre-prod environment that forgot its routes would resolve to the live ones.
// Vars and bindings are not copied: one left out of env.preprod is simply missing there.
//
// Run: npm run test:config (wrangler is the one pinned in package.json; nothing is requested
// from Cloudflare). docs/adr/0036-pre-prod-and-release.md. The frontend Worker's switch
// store, which it reads the release notes from: docs/adr/0038.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { unstable_readConfig } from 'wrangler';

const LIVE_HOST = 'akshayprabhakant.com';
const PREPROD_HOST = `preprod.${LIVE_HOST}`;
const LIVE_DATABASE_ID = 'b58fdf0b-bf8e-4613-a136-8089c68aed77';
const SENDER = 'quiz-alerts@akshayprabhakant.com';
const LIMITS = { EVAL_USER_DAILY_LIMIT: '20', EVAL_GLOBAL_DAILY_LIMIT: '300', EVAL_DEFAULT_MONTHLY_CAP_USD: '5' };
const FILES = { frontend: './wrangler.jsonc', backend: '../backend/wrangler.jsonc' };
const PATHS = { frontend: '/quiz*', backend: '/quiz/api/*' };

const resolved = (worker, env) => unstable_readConfig({ config: fileURLToPath(new URL(FILES[worker], import.meta.url)), env });
/** Everything in a resolved config that names a place the Worker answers or a resource it holds. */
const reach = (c) => ({
  name: c.name, routes: c.routes, route: c.route, workers_dev: c.workers_dev, crons: c.triggers?.crons ?? [],
  services: c.services, d1_databases: c.d1_databases, r2_buckets: c.r2_buckets, kv_namespaces: c.kv_namespaces,
  queues: c.queues, durable_objects: c.durable_objects, send_email: c.send_email, vars: c.vars,
});
const zone = (pattern) => ({ pattern, zone_name: LIVE_HOST });
const nothingElse = { route: undefined, r2_buckets: [], kv_namespaces: [], queues: { producers: [], consumers: [] }, durable_objects: { bindings: [] } };
// The API Worker's two bindings of one database: DB, which the code reads, and quiz_app.
const database = (name, id) => ['DB', 'quiz_app'].map((binding) => ({ binding, database_name: name, database_id: id }));
// The id of a key-value store, as Cloudflare gives it. The marker bootstrap writes one over
// (REPLACE_AFTER_kv_create, REPLACE_AFTER_kv_create_preprod) is not one.
const STORE_ID = /^[0-9a-f]{32}$/;
/** The frontend Worker's one key-value binding in an environment: FLAGS, its switch store. */
const store = (env) => resolved('frontend', env).kv_namespaces;

test('the live frontend Worker is what it was before pre-prod existed, and now binds its switch store', () => {
  assert.deepEqual(reach(resolved('frontend')), {
    ...nothingElse, name: 'quiz-app-frontend', routes: [zone(`${LIVE_HOST}/quiz*`)], workers_dev: false, crons: [],
    services: [{ binding: 'SHELL', service: 'site-shell' }], d1_databases: [], send_email: [], vars: {},
    kv_namespaces: store(),
  });
});

test('the frontend Worker binds one key-value store in each environment, FLAGS, and pre-prod\'s is another store than the live one', () => {
  const [live, preprod] = [store(), store('preprod')];
  for (const [name, bound] of [['live', live], ['pre-prod', preprod]]) {
    assert.deepEqual(bound.map((b) => Object.keys(b).sort()), [['binding', 'id']], `${name}: one binding, with no preview store`);
    assert.equal(bound[0].binding, 'FLAGS', name);
    assert.match(bound[0].id, STORE_ID, `${name}: a store's id, not the marker bootstrap writes one over`);
  }
  assert.notEqual(preprod[0].id, live[0].id);
  // The API Worker reads no switch and no release note: it binds no store in either environment.
  assert.deepEqual([resolved('backend').kv_namespaces, resolved('backend', 'preprod').kv_namespaces], [[], []]);
});

test('the live API Worker is what it was before pre-prod existed, and now says that it sends email', () => {
  assert.deepEqual(reach(resolved('backend')), {
    ...nothingElse, name: 'quiz-app-backend', routes: [zone(`${LIVE_HOST}/quiz/api/*`)], workers_dev: false, crons: ['* * * * *'],
    services: [], d1_databases: database('quiz-app', LIVE_DATABASE_ID),
    // No destination list: an alert goes to the taker of its quiz, whoever that is.
    send_email: [{ name: 'EMAIL', allowed_sender_addresses: [SENDER] }],
    // OUTBOUND_MAIL is the one value added with pre-prod: the Worker sends only where it reads "on".
    vars: { ...LIMITS, OUTBOUND_MAIL: 'on' },
  });
});

test('the pre-prod frontend Worker answers only on the pre-prod host and binds the pre-prod shell', () => {
  const c = resolved('frontend', 'preprod');
  assert.deepEqual(reach(c), {
    ...nothingElse, name: 'quiz-app-frontend-preprod', routes: [zone(`${PREPROD_HOST}/quiz*`)], workers_dev: false, crons: [],
    services: [{ binding: 'SHELL', service: 'site-shell-preprod' }], d1_databases: [], send_email: [], vars: {},
    kv_namespaces: store('preprod'),
  });
  assert.equal(c.preview_urls, false);
});

test('the pre-prod API Worker answers only on the pre-prod host, holds only the pre-prod database and sends no email', () => {
  const c = resolved('backend', 'preprod');
  const [db] = c.d1_databases;
  assert.deepEqual(reach(c), {
    ...nothingElse, name: 'quiz-app-backend-preprod', routes: [zone(`${PREPROD_HOST}/quiz/api/*`)], workers_dev: false,
    // The every-minute job runs in pre-prod too: it is what marks a written answer after the
    // first half minute. It can send no email there (the two lines below).
    crons: ['* * * * *'],
    services: [], d1_databases: database('quiz-app-preprod', db.database_id),
    send_email: [{ name: 'EMAIL', allowed_sender_addresses: [SENDER], allowed_destination_addresses: ['nobody@preprod.invalid'] }],
    vars: { ...LIMITS, OUTBOUND_MAIL: 'off' },
  });
  assert.equal(c.preview_urls, false);
  assert.match(db.database_id, /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/);
  assert.notEqual(db.database_id, LIVE_DATABASE_ID);
});

test('pre-prod may send email to no address that exists, whatever else changes', () => {
  const c = resolved('backend', 'preprod');
  assert.equal(c.vars.OUTBOUND_MAIL, 'off');
  for (const binding of c.send_email) {
    assert.equal(binding.destination_address, undefined);
    assert.ok(binding.allowed_destination_addresses?.length > 0, 'a binding with no destination list may send to anyone');
    // .invalid is reserved (RFC 2606): no such domain can exist, so no such mailbox can.
    for (const address of binding.allowed_destination_addresses) assert.match(address, /@preprod\.invalid$/);
  }
});

test('each Worker has, on either host, exactly the app’s own path and no site-wide one', () => {
  for (const worker of Object.keys(FILES)) {
    for (const [env, host] of [[undefined, LIVE_HOST], ['preprod', PREPROD_HOST]]) {
      assert.deepEqual(resolved(worker, env).routes.map((r) => r.pattern), [host + PATHS[worker]], `${worker} ${env ?? 'live'}`);
    }
  }
});

test('a pre-prod Worker shares no name, route, database, store or service with a live one', () => {
  const strings = (v) => (typeof v === 'string' ? [v] : v && typeof v === 'object' ? Object.values(v).flatMap(strings) : []);
  const place = (c) => { const { vars, ...rest } = reach(c); return rest; }; // vars are settings, not places
  const live = new Set(Object.keys(FILES).flatMap((w) => strings(place(resolved(w)))));
  // The zone both hosts are in; binding names, which the same code reads on both; and the
  // address mail is sent from, which pre-prod's binding restates and never uses.
  for (const shared of [LIVE_HOST, 'DB', 'quiz_app', 'SHELL', 'EMAIL', 'FLAGS', SENDER, '* * * * *']) live.delete(shared);
  for (const worker of Object.keys(FILES)) {
    for (const value of strings(place(resolved(worker, 'preprod')))) assert.ok(!live.has(value), `${worker}: pre-prod resolves to the live value ${value}`);
  }
});
