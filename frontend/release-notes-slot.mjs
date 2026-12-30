// The one line the release-notes page is built with where its notes go. The page
// (app/release-notes/page.tsx) renders it; worker.js writes this environment's notes over
// it as it serves the page (release-notes.js). One constant, read by both, so the Worker
// always finds the place the page left for it; export.test.mjs holds that the built page
// carries it exactly once.
export const NO_NOTES = '<p class="none" data-release-notes>No release notes yet.</p>';
