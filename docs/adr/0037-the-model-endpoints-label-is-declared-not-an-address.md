# 37. In the pre-prod copy a model endpoint's label is declared as not an address; the tool's actions move to v7.1.0

Status: Accepted (amended 2026-12-30 by [ADR 0038](0038-a-release-has-a-version-a-public-release-notes-page-and-a-tag.md): the tool's actions are at `v9.0.0`, and release notes by version, which this ADR left out, are taken up). Amends [ADR 0036](0036-pre-prod-and-release.md) (two columns it listed as holding no running text hold an `@`; three more are declared free text; the tool's actions are at `v7.1.0`).
Date: 2026-12-30

## Context

The merge of ADR 0036's change was the first real pre-prod deploy. It stopped, safely, in
the step that copies the live database: the copy was made (`counts match: yes`), and then
the tool's scan refused it, because `evaluation_calls.endpoint` held a value shaped like an
email address that `preprod/contact-columns.json` did not declare. The tool emptied the
pre-prod database again, and no Worker was deployed.

The value is not an address. `evaluators.model_endpoint` labels a model endpoint as the
model's id, an `@` and the URL its marking calls go to:

    claude-haiku-5-5@https://api.anthropic.com/v1/messages

All three providers the Worker registers have such a URL, so every value of the column
that is not NULL reads to the scan as an address: a letter before the `@`, a letter after
it, and later the dot of the host and two letters. ADR 0036 had the column in its list of
text that cannot hold an address ("an endpoint's URL"). That was wrong, and nothing tested
it: the fixtures of the copy's tests and of the local runs of the tool left the column
empty.

`evaluation_endpoints.endpoint` holds the same label, as the primary key of an endpoint
that has failed. It held no row at that copy; its first row would have stopped the next
one.

Neither kind of entry the tool had was true of these two columns. A contact column would
turn the label into `user-<id>@preprod.invalid`. Free text would redact a label the Worker
counts calls by, and the tool refuses free text on a primary key. So the tool gained a
third kind, `notAddress`, in its version `v7.1.0`.

## Decision

### The two labels are declared as not an address

```json
{ "table": "evaluation_calls", "column": "endpoint", "notAddress": "…", "pattern": "*@https://*/v1/messages" },
{ "table": "evaluation_endpoints", "column": "endpoint", "notAddress": "…", "pattern": "*@https://*/v1/messages" }
```

The tool changes nothing in such a column, and excuses nothing: in the pass that scans the
other columns it holds every value to a rule, and one value that breaks it fails the copy
and empties the pre-prod database. NULL passes. Any other value must be text, match the
pattern in full (a `GLOB`), hold exactly as many `@` as the pattern spells, have the
pattern's scheme directly after its last `@`, and hold no `@` with a dot after it before
that one (the tool's README at `v7.1.0`, "The shape: a column that holds an `@` and no
address").

The pattern fits every label the Worker can write for its providers, by the code:

- Anthropic: `<model>@https://api.anthropic.com/v1/messages`
- Bedrock: `<model>@https://bedrock-mantle.<region>.api.aws/anthropic/v1/messages`
- Azure Foundry: `<model>@` and what `foundry_messages_url` makes of the endpoint an admin
  typed, which always begins `https://` and always ends `/v1/messages`.

A row of the ledger from before the column existed keeps NULL (migration 0013), which
passes. The label of a provider with no URL, `provider:model`, would not pass; only the
stand-in provider of the tests and the local server has none, and the Worker never
registers it.

### What the pattern does not admit

- **A model id with an `@` of its own.** The app's rule for a model id allows one
  (`services/evaluator_admin._MODEL_ID` takes letters, digits and `. _ : / @ -`). Its label
  then holds two `@`, and one pattern admits one number of them. Such a value is **not
  covered**: the copy that meets it stops, naming the column, and pre-prod stays as it was.
  None of the model ids the code offers for the three providers holds an `@`, and I know of
  no model id of those providers that does (the second is my inference from their naming,
  not something this repo's code shows). The live database cannot be read from here, so
  whether a row with such a model exists is not known; the first copy says.
  Making it impossible means refusing an `@` in a model id, which changes what an admin may
  type on the live site, so it is not part of this change.
- **An Azure endpoint typed with an `@` in its URL** (`https://someone@host/…`).
  `foundry_messages_url` does not refuse it. The copy stops on it, by the tool's rule
  against anything that reads as a mailbox.

Both stop the copy safely and say which column. Neither can let an address through.

### Three more columns are declared free text

Reading every writer of every text column for an `@` found three more that can hold one:

| column | written by | declared |
|---|---|---|
| `evaluation_calls.model` | the model id an admin typed, copied onto each call | free text |
| `attempt_text_marks.model` | the same id, kept on a mark | free text |
| `evaluation_calls.request_id` | the model provider's response header, or its reply's id: text from outside | free text |

Nothing matches on any of them (spend and caps go by the entry's id), none has a CHECK on
its length, and the tool writes only a value its scan would find, so a model id like
`claude-haiku-5-5` is left as it is. One that is shaped like an address reads
`redacted@preprod.invalid` on pre-prod.

Every other text column that is not declared cannot hold an `@`, by the code: ids, tokens
and claims are `uuid4().hex` or `secrets.token_hex`; days and months are made from the
clock; a provider's name comes from the code's own list; states and kinds are held to a
list by a CHECK in the schema, and an attempt's difficulty, style and scoring policy are
copied from a set's; a slug is held to `^[a-z0-9]+(?:-[a-z0-9]+)*$` by the API; the one
stored send id is eight hex characters. `test_preprod_copy.py` now holds every text column
to one of five lists, the two labels being the fifth.

### The tool's actions move from v6.0.0 to v7.1.0

Every `uses:` line of the tool names `@v7.1.0`. That is the whole of the upgrade here:

- The inputs of the seven actions this repo uses are the same in both versions (the
  `inputs:` of each `action.yml` were compared).
- `v7.0.0` was a major version for release notes by version. By its upgrade notes its new
  refusals "start only when an environment records its first version", and "an app that
  only changes its `uses:` lines behaves exactly as on `v6.0.0`". This app records no
  release with the tool, has no feature switches, no provider file and no release-notes
  page, so there is nothing to copy over and no step to add. Showing release notes by
  version (the `release-tag` step, a `version` input on `release.yml`) is not taken up
  here.
- `notAddress` asks nothing else of an app: no input, no secret, no bootstrap run. On
  `v6.0.0` the entry is refused as a misspelt contact column, so the entry and the version
  go in together.

### What pre-prod does with the labels it now keeps

The label is not where a call's URL comes from. The Worker computes the URL from the
stored key's provider and settings each time, and makes the label from that. Every stored
key is deleted from a copy (ADR 0036), so **pre-prod calls a model provider only with a key
someone adds on pre-prod**, never with a setting it copied. What the copied labels can do
on pre-prod, once such a key is added for the same model and URL:

- a copied row of `evaluation_endpoints` is live's pause of that endpoint. Pre-prod would
  respect it until it runs out or an admin's check there passes;
- a copied ledger row that was in flight on live during the export counts toward
  pre-prod's cap of calls in flight for the 60 seconds after it was made.

Both are short, and neither sends anything anywhere.

## Consequences

- The merge of this change is the next real pre-prod deploy, and again the first copy of
  the live data that can complete.
- A new text column that holds an `@` must be declared in the same pull request as its
  migration; the five-lists test fails until every text column is in one.
- A marking call made for a model id that holds an `@` stops the pre-prod copy until this
  ADR's limit is dealt with, in the app's rule or in the tool.

## Alternatives rejected

- **Empty the two columns in `preprod/after-seed.sql`.** It needs no new kind of entry,
  and it throws away a label and a pause that are true of the copy; the decision made
  above this repo was to declare the columns for what they are.
- **Free text for `evaluation_calls.endpoint`.** The redaction would rewrite a label the
  cap groups calls by, and the same cannot be done to the primary key beside it.
- **Change the label so it holds no `@`.** The scan reads the copy of live's rows before
  any pending migration runs, and a release to live needs a green pre-prod first, so it
  could not unblock the copy.
- **A pattern with two `@`.** It would admit a model id with an `@` and refuse every label
  that exists.

## Evidence

- **The tool's real `migrate --env preprod` and `seed` at `v7.1.0`** (wrangler 4.152.0),
  on this branch's files against a local D1 database of made-up rows, its Cloudflare calls
  answered by the tool's own test stand-in:
  - with labels of the real form in both columns, an address-shaped model id and request
    id: exit 0, `evaluation_calls.endpoint: declared shape verified: yes`, the same for
    `evaluation_endpoints.endpoint`, every other column scanned clean; the labels are
    unchanged in the copy, and the model id and request id are redacted;
  - with one label of a model id that holds an `@`: exit 1, `declared shape verified: no`,
    the column named, the pre-prod database emptied;
  - the ordinary fixture and the values at a column's length limit, as in ADR 0036: exit 0.
- **The same run of the tool at `v6.0.0` on `main` as it was merged**, with those labels:
  exit 1, naming all five columns in one message. That is the failure of the real run, and
  it shows the scan names every such column at once. The real run named one, so at that
  copy no other column of the live data held a value shaped like an address.
- **The tool's `check-env` at `v7.1.0`** on this branch, with the GitHub environments read:
  exit 0, and for each of the two columns "stays as copied … A seed fails unless every
  value matches `*@https://*/v1/messages`".
- **`.github/scripts/test_preprod_copy.py`**: every label the Worker's own
  `model_endpoint` writes, for each provider it registers, each model id the code offers
  and several ways of typing a setting, has the declared shape and is unchanged after
  `after-seed.sql`; a NULL is no finding; an address, an address before a label, a URL
  with an `@`, a label with no URL and an empty text are refused; a model id with an `@`
  is refused. The test stands in for the tool's rule with a `GLOB` and a count of `@`, and
  says so; the tool's two rules against a mailbox are the tool's own and are not repeated.

## What only the next real pre-prod deploy can show

It will show whether the live data passes: that every label on live has the declared shape
(one `@`), and that the redaction, this repo's SQL and the scan pass on the rest. It can
still stop:

- on a label of a model id that holds an `@`, or of an Azure endpoint typed with one;
- on a row written by an earlier version of the code or by hand, in a column listed as
  unable to hold an `@`. The stopped run found none at that copy;
- after the copy, on everything ADR 0036 lists as unproven and that no run has reached
  yet: the migrations on the copy, Cloudflare accepting a `send_email` destination that
  cannot exist, the Workers replacing their placeholders, the service token passing the
  sign-in and being nobody to the API.
