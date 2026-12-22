# 13. The MCP server signs in through `cloudflared`, with a person at the browser

Status: Accepted
Date: 2026-12-22

## Context

The quiz MCP server (ADR 0012) runs on the admin's computer and calls
`/quiz/api/admin/*`, which sits behind the Quiz Room Cloudflare Access application
(ADR 0003). The upload skill crosses Access by driving a browser and having the agent
read the one-time code from the uploader's Gmail, through a bundled Gmail MCP and a
Google OAuth client shipped in the plugin (ADR 0008). The owner asked that the server's
login be "handled just like how the graph notes mcp server handles the login".

The graph-notes server signs in with `cloudflared`: `cloudflared access login <app>`
opens the browser once, the person types the emailed code there, and `cloudflared`
keeps the session; `cloudflared access token -app=<app>` then prints it with no browser
for as long as it lasts. The server sends it as the `cf-access-token` request header.

One difference had to be checked. The graph backend verifies the Access assertion
header itself. The quiz backend never reads a header: it asks the Workers runtime for
the identity through `ctx.access` (ADR 0002), and Cloudflare documents that as filled
"when Cloudflare Access authenticates a request that directly invokes your Worker",
which says nothing about a request authenticated by that header.

Evidence, all against the live site:

- Signed out, `/quiz/signin`, `/quiz/api/me` and `/quiz/api/admin/sets` each answer with
  a redirect to the same Access application's login, so the sign-in page and the API
  share one session. `/graph/signin` redirects to a different application: a graph
  sign-in is not a quiz sign-in.
- Cloudflare's own metadata for `/quiz/api/me` names `cloudflared` as the one
  authentication method for a client that is not a browser.
- A request with Python's default user agent is refused with 403; the same request
  with a named user agent is let through.
- **The header path was probed live by the owner on 2026-12-21**, signed in with
  `cloudflared` for the quiz app: `GET /quiz/api/me` with the `cf-access-token` header
  returned 200. So `ctx.access` is filled for a header-authenticated request.

## Decision

- **The server signs in exactly as graph-notes does.** The session is the `cloudflared`
  token for `https://akshayprabhakant.com/quiz/signin`, the one page of the app the
  Access login always guards (`/quiz` itself answers signed-out visitors with the public
  list, ADR 0009, and so gives `cloudflared` no login to find the application from).
  As graph-notes does, the server also adds `/opt/homebrew/bin` and `/usr/local/bin` to
  the end of its `PATH`, to find `cloudflared` when a desktop harness starts it.
- **The app is the one live app**, `https://akshayprabhakant.com/quiz`, by default.
  `QUIZ_APP_URL` overrides it only as a seam for the tests and the offline rehearsal of
  the live run.
- **Every request carries it as `cf-access-token`, with a named user agent**
  (`quiz-tools-mcp/0.1`). No cookie is sent: the header works, so the fallback of
  sending the same token as `CF_Authorization` is not built.
- **Signed out is a 3xx or a 401.** Access answers a request without a session with a
  redirect, which is never followed; the Worker answers 401 when it is given no
  identity. Either leads to one renewal (the refused token removed from `cloudflared`'s
  store, one fresh sign-in) and one retry, then to an error that says how to sign in.
- **Sign-in is attended.** With no saved session the server starts
  `cloudflared access login` and waits up to five minutes for the person. Its messages
  say that the first sign-in for the quiz app needs one browser login,
  `cloudflared access login https://akshayprabhakant.com/quiz/signin`.
- **The session is a secret held in memory only.** It is read from `cloudflared`'s
  captured output and handed to the HTTP client. It never appears in a tool result, an
  error, a log line, a command line or a file the server writes; `cloudflared login`
  prints it, so that output is discarded unread. Only `cloudflared` keeps it on disk.
- **Nothing changes on the Cloudflare side or in the backend.** No new Access
  application, policy, route or secret. Who may sign in is still the Access policy, and
  who is an admin is still `ADMIN_EMAILS`: a signed-in person who is not an admin gets
  403 from every admin route, and the tools say so.

This keeps the principle of ADR 0008 and changes its mechanism for the server. Access
still mails a code to the person's own address and the person presents it, so a session
belongs to a human, not to a machine; what changes is who reads the code. ADR 0008 stays
in force for the upload skill until that skill is retired. It was retired at quiz-tools
0.7.0 ([ADR 0014](0014-the-old-skills-the-gmail-server-and-the-oauth-client-are-removed-at-0-7-0.md)), which supersedes ADR 0008: this is now the only sign-in.

## Consequences

- A browser opens and a person types a code, about once per Access session. A headless
  or scheduled run cannot sign in by itself. The owner accepted this.
- The server needs `cloudflared` on the machine, and says how to install it when it is
  missing.
- The Gmail MCP, the shipped Google OAuth client, Playwright and the cached cookie at
  `~/.quiz/session.json` are not needed by the server. They exist only to let an agent
  read the code, and go when the upload skill does. They went at 0.7.0
  ([ADR 0014](0014-the-old-skills-the-gmail-server-and-the-oauth-client-are-removed-at-0-7-0.md)); what they left in a home folder stays until deleted by hand.
- The backend Worker must stay without static assets: Cloudflare documents that a
  Worker with Static Assets does not receive `ctx.access`.
- Not verified: the Quiz Room application's session length, which decides how often the
  browser opens (`docs/deploy.md` says 24 hours or longer); and whether the five-minute
  wait for the person fits inside a harness's time limit for one tool call. graph-notes
  uses the same wait.

## Alternatives considered

- **Managed OAuth with a remote MCP endpoint on the Worker.** Cloudflare Access can act
  as an OAuth authorization server for an application. Not taken: it is in Beta; it
  needs the Quiz Room application changed (Managed OAuth turned on, loopback clients
  allowed, grant and token lifetimes set) and changes what signed-out non-browser
  clients receive on it; its discovery document is served at the host root, outside
  `/quiz`, which a sub-app must not claim; the Worker would need an MCP-over-HTTP
  endpoint that does not exist; its price was not established; and it is not the
  graph-notes login the owner asked for.
- **An app-issued token** (`docs/todo-oauth.md`, option 4): a token the app mints for a
  signed-in account. Not taken: a tokens table, a mint and revoke screen and a second
  identity provider, to reach what `cloudflared` reaches with no backend change.
- **Keeping the Gmail read inside the server**, for a login with nobody at the keyboard.
  Rejected: it keeps the shipped OAuth client, the unpinned third-party Gmail MCP and
  the browser automation, and it is what the owner asked to leave behind.
- **A shared Access service token.** Still rejected, as in ADR 0008: it authenticates
  the machine, so an upload loses its author.
- **A cookie fallback**, sending the token as `CF_Authorization` as the upload script
  does. Not built: it was the plan only if the header path returned 401, and it
  returned 200.
