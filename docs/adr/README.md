# Architecture Decision Records

Numbered by adoption. Each follows the traditional schema:
**Status · Context · Decision · Consequences** (some add *Alternatives rejected*
or *Open questions*).

| # | Title | Date | Status |
|---|---|---|---|
| 0001 | Topology — Worker + D1 + static-assets Worker under `/quiz` | 2026-10-24 | Accepted |
| 0002 | Identity resolves behind a port (`IdentityProvider`) | 2026-10-24 | Accepted |
| 0003 | Cloudflare Access email-OTP gate; `ADMIN_EMAILS` derives the admin role | 2026-10-24 | Accepted |
| 0004 | Time is server-authoritative | 2026-10-24 | Accepted |
| 0005 | An attempt owns an immutable paper | 2026-10-24 | Accepted |
| 0006 | Pause is atomic — optimistic continuous, confirmed at the boundary | 2026-10-24 | Accepted |
| 0007 | Delete unlinks and never closes an attempt | 2026-10-24 | Accepted |
| 0008 | The plugin ships a public Google OAuth client | 2026-10-25 | Accepted |
| 0009 | The signed-out View is a fixed Access Bypass list; the Worker still owns refusal | 2026-11-12 | Accepted |
| 0010 | Subjective answers are marked by an AI evaluator, out of 4 and never below 0 | 2026-11-13 | Accepted |
| 0011 | Evaluator keys are entered on the admin page and sealed; money shown is real or the app's own tracking | 2026-11-14 | Accepted |
| 0015 | A set edit commits whole or not at all, and a write that read an older revision is refused | 2026-12-22 | Accepted (amended 2026-12-22: the revision guard) |
| 0016 | A set that changes group takes the next number there; the sets it leaves are not renumbered | 2026-12-22 | Accepted |
