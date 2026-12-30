// The switch reader of every app's Worker: an OpenFeature provider backed by the app's switch
// store, a Workers KV namespace bound as FLAGS. App code asks OpenFeature whether a switch is
// on; it never reads the store itself, so another provider can take this one's place later
// without a change to the app.
//
// This file has no imports and is copied into an app as it is. It needs nothing from the
// OpenFeature SDK to be loaded: a provider is a plain object with the methods below, and the
// SDK's reasons and error codes are plain strings.
//
// What a switch reads as, every time:
//   on    only when this build's flags.json declares it, the store holds it as on, and every
//         switch it depends on reads as on too
//   off   in every other case: not declared, not stored, stored as off, held off by a
//         dependency, part of a dependency cycle, no store bound, a store that cannot be
//         reached and was never read by this running copy
// The caller's default value never decides. `getBooleanValue("x", true)` is still off when x is
// off: a provider that answered with an error would hand the caller's default back, and a
// default of on would then put a feature live without anyone's word.
//
// When the store cannot be reached, or holds something that is not the state document, the
// answer is the last state this running copy read, and all off if it has read none. So an
// outage can make a newly turned-on feature vanish for a while; it cannot bring back a feature
// this copy has already seen switched off, and it never falls back to a saved copy of the
// states (which could undo an emergency switch-off).
//
// The same object serves the app's release-notes page: `releaseNotes()` gives the lines that
// may be shown, and `releaseNoteBlocks()` gives them as the blocks the page draws, each with
// its heading: "v1.1.0 · 14 January 2027" for a version, and "Before v1.0.0" last.

/** The key holding the one document Workers read: `{ flags: { "<name>": { on: true|false } } }`. */
export const STATE_KEY = "state";
/** The key holding the document a release-notes page serves. */
export const NOTES_KEY = "release-notes";
/** A release's version: `v`, three plain numbers, two dots, and nothing else. */
export const VERSION = /^v(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})$/;
/** The shortest time Workers KV lets a read be cached at the edge, in seconds. */
export const CACHE_TTL_SECONDS = 30;
/** How long one running copy reuses the state it read, so one request makes one read. */
export const MEMO_MS = 5000;

const isObject = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
const own = (object, key) => isObject(object) && Object.prototype.hasOwnProperty.call(object, key);
const isLine = (v) => typeof v === "string" && v !== "";
export const isVersion = (v) => typeof v === "string" && VERSION.test(v);
const versionParts = (version) => VERSION.exec(version).slice(1).map(Number);
/** Below zero when `a` is the lower version, above when it is the higher. Numbers are compared as numbers: v1.10.0 is above v1.9.0. */
export function compareVersions(a, b) {
  const [x, y] = [versionParts(a), versionParts(b)];
  return x[0] - y[0] || x[1] - y[1] || x[2] - y[2];
}

/**
 * Every declared switch, resolved: a Map of name to
 * `{ on, stored, cause, heldBy }`. `stored` is what the store holds; `on` is what is served.
 * `cause` is "on", "off" (not stored, or stored as off), "dependency" (stored as on, and
 * `heldBy` names the switches it depends on that are off) or "cycle" (it depends on itself
 * through others; the merge check refuses such a file, so this is only ever seen when that
 * check was skipped).
 *
 * `declared` is the `flags` object of a flags.json; `stored` the `flags` object of the state.
 */
export function resolveFlags(declared, stored) {
  const resolved = new Map();
  const visiting = new Set();
  const inCycle = new Set();
  const visit = (name) => {
    if (resolved.has(name)) return resolved.get(name).on;
    if (!own(declared, name)) return false;
    if (visiting.has(name)) {
      inCycle.add(name);
      return false;
    }
    visiting.add(name);
    const isStored = own(stored, name) && isObject(stored[name]) && stored[name].on === true;
    const dependsOn = Array.isArray(declared[name]?.depends_on) ? declared[name].depends_on : [];
    const heldBy = dependsOn.filter((dependency) => !visit(dependency));
    visiting.delete(name);
    const cycle = inCycle.has(name) || heldBy.some((dependency) => inCycle.has(dependency));
    if (cycle) inCycle.add(name);
    const on = isStored && heldBy.length === 0;
    resolved.set(name, { on, stored: isStored, heldBy, cause: on ? "on" : cycle ? "cycle" : isStored ? "dependency" : "off" });
    return on;
  };
  for (const name of Object.keys(isObject(declared) ? declared : {})) visit(name);
  return resolved;
}

/** The state document's `flags`, or null when `value` is not a state document. */
export function storedFlags(value) {
  return isObject(value) && isObject(value.flags) ? value.flags : null;
}

/** The names a flags.json lists as retired with the feature kept (`"settled": "on"`), and does not declare as switches. */
export function retiredOn(declared) {
  const retired = isObject(declared) && Array.isArray(declared.retired) ? declared.retired : [];
  return new Set(retired.filter((r) => isObject(r) && r.settled === "on" && typeof r.name === "string" && !own(declared.flags, r.name)).map((r) => r.name));
}

/**
 * The public release notes: `{ entries: [{ version, date, note }], before, updated }` from the
 * stored document. A plain change's line is always shown. A feature's line is shown only while
 * its switch reads as on (`flags` is what `resolveFlags` returned), or when this build removed
 * the switch and kept the feature (`kept` is what `retiredOn` returned). Nothing in the
 * stored document can stand in for either. The name of a switch is never part of what is
 * returned.
 *
 * The document names the environment's first version in `before.version`. While it names none,
 * the environment has no version: every line is `{ date, note }`, with the day it was recorded,
 * and there is no `before`. Once it names one, no line is shown under a day of its own:
 *   - a line of a release that has a version carries it, and its `date` is the day that version
 *     was released, the same for every line of the version;
 *   - every other line is in `before`, `{ version, notes }`: the lines recorded for it first, in
 *     their order, then the lines that have no version, newest first, each text once. `before`
 *     is absent when there is no such line.
 */
export function publicReleaseNotes(doc, flags, kept = new Set()) {
  if (!isObject(doc) || !Array.isArray(doc.entries)) return { entries: [], updated: null };
  const first = isObject(doc.before) && isVersion(doc.before.version) ? doc.before.version : null;
  const entries = [];
  const unversioned = [];
  for (const entry of doc.entries) {
    if (!isObject(entry) || !isLine(entry.note) || typeof entry.date !== "string") continue;
    if (entry.kind === "feature") {
      if (!kept.has(entry.flag) && flags.get(entry.flag)?.on !== true) continue;
    } else if (entry.kind !== "change") continue;
    if (!first) entries.push({ date: entry.date, note: entry.note });
    else if (isVersion(entry.version) && typeof entry.released === "string") entries.push({ version: entry.version, date: entry.released, note: entry.note });
    else unversioned.push(entry.note);
  }
  const recorded = first && Array.isArray(doc.before.notes) ? doc.before.notes.filter(isLine) : [];
  const notes = [...new Set([...recorded, ...unversioned])];
  return { entries, ...(notes.length > 0 ? { before: { version: first, notes } } : {}), updated: typeof doc.updated === "string" ? doc.updated : null };
}

const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

/** A day written YYYY-MM-DD as "30 December 2026"; any other text as it is. */
export function longDate(day) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day);
  const month = m && MONTHS[Number(m[2]) - 1];
  return month && Number(m[3]) >= 1 && Number(m[3]) <= 31 ? `${Number(m[3])} ${month} ${m[1]}` : String(day);
}

/**
 * The blocks of a release-notes page, in the order it shows them, from what `releaseNotes()`
 * returned (or `publicReleaseNotes`). Every app draws its page from these, so the grouping and
 * the headings are the same everywhere:
 *
 *   { kind: "version", heading: "v1.1.0 · 14 January 2027", version: "v1.1.0", date: "2027-01-14", notes: [...] }
 *   { kind: "before",  heading: "Before v1.0.0",             version: "v1.0.0", date: null,         notes: [...] }
 *
 * One block for each version, the highest version first, then one block for everything that has
 * no version, headed with the first version. An environment that has no version yet has one
 * block for each day instead, newest first, and never both kinds:
 *
 *   { kind: "date",    heading: "29 December 2026",          version: null,     date: "2026-12-29", notes: [...] }
 *
 * `heading` is plain text, not markup: the page escapes it like any other text. The dot in a
 * version's heading is a middle dot (U+00B7) with a space on each side.
 */
export function releaseNoteBlocks(notes) {
  const entries = isObject(notes) && Array.isArray(notes.entries) ? notes.entries : [];
  const byHeading = new Map();
  for (const entry of entries) {
    if (!isObject(entry) || !isLine(entry.note) || typeof entry.date !== "string") continue;
    const version = isVersion(entry.version) ? entry.version : null;
    const key = version ?? entry.date;
    if (!byHeading.has(key)) {
      const date = longDate(entry.date);
      byHeading.set(key, { kind: version ? "version" : "date", heading: version ? `${version} \u00b7 ${date}` : date, version, date: entry.date, notes: [] });
    }
    byHeading.get(key).notes.push(entry.note);
  }
  const blocks = [...byHeading.values()].sort((a, b) => (a.version && b.version ? compareVersions(b.version, a.version) : b.date.localeCompare(a.date)));
  const before = isObject(notes) && isObject(notes.before) && isVersion(notes.before.version) && Array.isArray(notes.before.notes) ? notes.before.notes.filter(isLine) : [];
  if (before.length > 0) blocks.push({ kind: "before", heading: `Before ${notes.before.version}`, version: notes.before.version, date: null, notes: before });
  return blocks;
}

/**
 * The provider. `declared` is the app's flags.json, imported into the Worker's bundle (the
 * whole file or its `flags` object). `store` is the KV namespace, `env.FLAGS`; without one
 * every switch is off. The other options are for tests.
 *
 *   import { OpenFeature } from "@openfeature/server-sdk";
 *   import declared from "../flags.json";
 *   import { createFlagsProvider } from "./flags-provider.mjs";
 *
 *   let client;
 *   const flags = (env) => {
 *     if (!client) {
 *       OpenFeature.setProvider(createFlagsProvider({ declared, store: env.FLAGS }));
 *       client = OpenFeature.getClient();
 *     }
 *     return client;
 *   };
 *   // in fetch(request, env): if (await flags(env).getBooleanValue("mp-attendance", false)) { … }
 */
export function createFlagsProvider({ declared, store, cacheTtl = CACHE_TTL_SECONDS, memoMs = MEMO_MS, now = Date.now, log = console } = {}) {
  const declaredFlags = isObject(declared) && isObject(declared.flags) ? declared.flags : isObject(declared) ? declared : {};
  // The last state read from the store by this running copy. A plain value, so it may be
  // used by a later request. A read in flight is never shared: a request must not wait on
  // another request's I/O in a Worker.
  let last = null; // { at, flags }
  let warned = false;
  const warn = (message) => {
    if (warned) return;
    warned = true;
    log?.error?.(`flags: ${message}`);
  };

  /** `{ flags: Map, source }`; `source` is "store", "memo", "last-read" or "none". */
  async function snapshot() {
    if (last && memoMs > 0 && now() - last.at < memoMs) return { flags: resolveFlags(declaredFlags, last.flags), source: "memo" };
    if (!store || typeof store.get !== "function") {
      warn("no store is bound as FLAGS; every switch reads as off");
      return { flags: resolveFlags(declaredFlags, {}), source: "none" };
    }
    let flags;
    try {
      const value = await store.get(STATE_KEY, { type: "json", cacheTtl });
      // Nothing stored yet is a sound answer: every switch off.
      flags = value === null || value === undefined ? {} : storedFlags(value);
      if (flags === null) throw new Error(`the value under "${STATE_KEY}" is not a state document`);
    } catch (err) {
      warn(`the store could not be read (${String(err?.message ?? err)}); using ${last ? "the last state read" : "all off"}`);
      return last ? { flags: resolveFlags(declaredFlags, last.flags), source: "last-read" } : { flags: resolveFlags(declaredFlags, {}), source: "none" };
    }
    warned = false;
    last = { at: now(), flags };
    return { flags: resolveFlags(declaredFlags, flags), source: "store" };
  }

  const REASON = { store: "STATIC", memo: "CACHED", "last-read": "STALE", none: "DEFAULT" };

  async function resolveBooleanEvaluation(flagKey) {
    const { flags, source } = await snapshot();
    const flag = flags.get(flagKey);
    const metadata = { source, cause: flag ? flag.cause : "not-declared" };
    if (flag && flag.heldBy.length > 0) metadata.heldBy = flag.heldBy.join(",");
    const on = flag?.on === true;
    return { value: on, variant: on ? "on" : "off", reason: REASON[source], flagMetadata: metadata };
  }

  /** A switch is on or off and nothing else: any other type is the caller's default, with OpenFeature's error for it. */
  const wrongType = (type) => async (flagKey, defaultValue) => ({
    value: defaultValue, reason: "ERROR", errorCode: "TYPE_MISMATCH", errorMessage: `"${flagKey}" is a switch (on or off); it has no ${type} value`,
  });

  /**
   * What the app's release-notes page shows: `{ entries: [{ version, date, note }], before, updated }`,
   * newest first (publicReleaseNotes has the fields). The document under "release-notes" is
   * written by the tool and holds released features and approved notes only. It is filtered
   * once more here, the way a switch is: a feature's line is served only while its switch
   * reads as on in this running copy, or when this build's flags.json lists the name as
   * retired with "settled": "on" (pass the whole file as `declared` for that). So a line
   * cannot outlive a switch-off made outside the tool. The names of switches are not part of
   * what is returned. A store that cannot be read gives no entries.
   */
  async function releaseNotes() {
    let doc = null;
    try {
      doc = store && typeof store.get === "function" ? await store.get(NOTES_KEY, { type: "json", cacheTtl: Math.max(cacheTtl, 60) }) : null;
    } catch (err) {
      warn(`the release notes could not be read (${String(err?.message ?? err)})`);
    }
    if (!isObject(doc)) return { entries: [], updated: null };
    const { flags } = await snapshot();
    return publicReleaseNotes(doc, flags, retiredOn(declared));
  }

  return {
    metadata: { name: "portfolio-app-flags" },
    runsOn: "server",
    hooks: [],
    resolveBooleanEvaluation,
    resolveStringEvaluation: wrongType("string"),
    resolveNumberEvaluation: wrongType("number"),
    resolveObjectEvaluation: wrongType("object"),
    releaseNotes,
    /**
     * The same notes as the blocks a page draws, in order, each with its heading: what the
     * exported `releaseNoteBlocks` makes of `releaseNotes()`. A page that also shows when the
     * notes were last changed calls those two itself, for `updated`.
     */
    releaseNoteBlocks: async () => releaseNoteBlocks(await releaseNotes()),
  };
}
