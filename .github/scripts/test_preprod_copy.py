"""What a pre-prod copy of the database holds after preprod/after-seed.sql: nobody's address but the owner's.

Run: python3 -B .github/scripts/test_preprod_copy.py

The portfolio-app tool's `seed` makes the copy (docs/adr/0036-pre-prod-and-release.md). It
replaces the contact column preprod/contact-columns.json declares, proves it, runs
preprod/after-seed.sql, redacts the declared free-text columns, and then scans every other
column and fails if one holds an address that is neither the owner's nor a placeholder.

The tool's rewrite gives each row a placeholder made from that row's own id. It cannot do
that to the address that keys this app's rows: `users.email` is the primary key, and
`attempts.user_email` and `quiz_sets.created_by` are foreign keys to it, so the three must
change to the same value together. That is a limit of the tool, and after-seed.sql is the
workaround: it does those three itself. This file tests that SQL, on a database built from
this repo's own migrations with foreign keys enforced, as D1 enforces them.

WHAT STANDS IN FOR THE TOOL HERE: `tool_replaces_the_declared_column` runs the one
statement the tool runs for the declared column before it runs after-seed.sql (its
`rewriteSql`), `addresses_outside_free_text` asks what the tool's scan asks of every
column that is not declared free text or not an address, and `off_their_shape` asks what
it asks of a column declared not an address. The tool itself is not run here. It was
run, whole, on these same files against a local D1 database; the ADR records that run.
What only the first real pre-prod deploy shows is that it does the same on the live data.

Every address is made up: `example.com`, `example.org`, or a placeholder.
"""

import json
import re
import sqlite3
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / 'backend'))

from quiz_app.evaluators import PROVIDERS, model_endpoint  # noqa: E402
from quiz_app.services.evaluator_admin import PRICE_PRESETS  # noqa: E402

MIGRATIONS = REPO / 'backend' / 'migrations'
AFTER_SEED = REPO / 'preprod' / 'after-seed.sql'
DECLARATION = REPO / 'preprod' / 'contact-columns.json'
LIVE_DATABASE = 'quiz-app'

OWNER = 'owner@example.com'
ADA, BOB, CAROL = 'ada@example.com', 'bob@example.com', 'carol@example.org'
OTHERS = (ADA, BOB, CAROL)
PLACEHOLDER = re.compile(r'^(user|taker)-\d+@preprod\.invalid$')
ADDRESS = re.compile(r'[^\s@<>"\'(),;:]+@[^\s@<>"\'(),;:]+\.[^\s@<>"\'(),;:]+')
# The declared free-text columns with a CHECK on their length, and that limit (migrations 0001, 0005, 0009).
LIMITED = {('users', 'display_name'): 60, ('attempt_text_answers', 'body'): 10000, ('attempt_text_marks', 'feedback'): 400}
REDACTED = 'redacted@preprod.invalid'
# A model endpoint's label as the Worker writes it, and the one the fixture's ledger rows carry.
ENDPOINT = model_endpoint('anthropic', {}, 'claude-haiku-5-5')
# The three columns one address keys, parent first.
KEYED = (('users', 'email'), ('attempts', 'user_email'), ('quiz_sets', 'created_by'))


def jsonc(path):
    """A JSON file with comments, parsed."""
    text = path.read_text(encoding='utf-8')
    return json.loads(re.sub(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/', lambda found: found.group(0) if found.group(0).startswith('"') else '', text, flags=re.S))


class Copy:
    """A database at the live schema with made-up rows, as a copy holds them right after the import."""

    def __init__(self, owner_has_a_call=True, owner=OWNER, ids_from=0):
        self.owner = owner
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        for migration in sorted(MIGRATIONS.glob('*.sql')):
            self.db.executescript(migration.read_text(encoding='utf-8'))
        self.db.execute('PRAGMA foreign_keys = ON')
        run = self.db.execute
        for at, (email, name) in enumerate(((owner, 'Owner'), (ADA, 'Ada'), (BOB, BOB), (CAROL, None)), start=1):
            run('INSERT INTO users (rowid, email, display_name, role, created_at) VALUES (?, ?, ?, ?, ?)', (ids_from + at, email, name, 'solver', at))
        run("INSERT INTO topics (id, slug, name, created_at) VALUES (1, 'rag', 'RAG', 1)")
        for sid, author in ((1, owner), (2, ADA), (3, CAROL)):
            run('INSERT INTO quiz_sets (id, topic_id, seq, created_by, created_at, updated_at) VALUES (?, 1, ?, ?, 1, 1)', (ids_from + sid, sid, author))
        for aid, sid, taker, finished in (('att-owner', 1, owner, 20), ('att-owner-2', 2, owner, None), ('att-ada', 1, ADA, 20),
                                          ('att-ada-2', 2, ADA, None), ('att-bob', 2, BOB, 20), ('att-carol', 3, CAROL, 20)):
            run("INSERT INTO attempts (id, set_id, user_email, topic_name, started_at, finished_at, status, subjective_marks) "
                "VALUES (?, ?, ?, 'RAG', 10, ?, ?, 4)", (aid, ids_from + sid, taker, finished, 'submitted' if finished else 'in_progress'))
        run("INSERT INTO attempt_questions (id, attempt_id, position, prompt, points, kind) VALUES (1, 'att-ada', 0, 'Explain', 4, 'subjective')")
        run("INSERT INTO attempt_text_answers (attempt_id, attempt_question_id, body, saved_at) VALUES ('att-ada', 1, ?, 15)", (f'ask {ADA} about it',))
        run("INSERT INTO attempt_text_marks (attempt_id, attempt_question_id, status, max_marks, feedback) VALUES ('att-ada', 1, 'marked', 4, 'Good')")
        run("INSERT INTO marking_alerts (attempt_id, kind, noticed_at, seen_at, raised_at, mail, mail_at, message_id) "
            "VALUES ('att-owner', 'paused', 20, 21, 22, 'accepted', 23, '<0100018f-abc@akshayprabhakant.com>')")
        run("INSERT INTO questions (id, set_id, position, prompt, kind) VALUES (1, ?, 0, 'What does recall@10 measure? See sklearn.metrics.', 'subjective')", (ids_from + 1,))
        run("INSERT INTO evaluator_keys (id, provider, label, sealed_key, hint, created_at, updated_at) VALUES (1, 'p', 'main', 'SEALED', 'abcd', 1, 1)")
        run("INSERT INTO evaluator_entries (id, key_id, model, position, input_price_per_mtok, output_price_per_mtok, created_at, updated_at) "
            "VALUES (1, 1, 'm', 0, 1, 1, 1, 1)")
        calls = [(2, ADA), (3, ADA), (4, BOB)] + ([(1, owner)] if owner_has_a_call else [])
        for cid, who in calls:
            run("INSERT INTO evaluation_calls (id, token, entry_id, key_id, provider, model, attempt_id, user_email, trigger, day, month, "
                "reserved_micros, rubric, created_at, endpoint) VALUES (?, ?, 1, 1, 'p', 'm', NULL, ?, 'check', '2026-12-01', '2026-12', 0, '{}', 1, ?)",
                (ids_from + cid, f't{cid}', who, None if cid == 4 else ENDPOINT))  # a row from before the column keeps NULL
        run("INSERT INTO evaluation_endpoints (endpoint, paused_until, reason, streak, failing_since, updated_at) VALUES (?, 99, 'rate_limited', 1, 5, 6)", (ENDPOINT,))
        self.db.commit()

    def close(self):
        self.db.close()

    def tool_replaces_the_declared_column(self):
        """STAND-IN for the tool's step before after-seed.sql: its statement for the one declared contact column."""
        (entry,) = [e for e in jsonc(DECLARATION)[LIVE_DATABASE] if 'id' in e]
        table, column, key = entry['table'], entry['column'], entry['id']
        placeholder = f"'user-' || \"{key}\" || '@preprod.invalid'"
        self.db.execute(f'UPDATE "{table}" SET "{column}" = {placeholder} WHERE "{column}" IS NOT NULL '
                        f'AND lower(trim("{column}")) <> ? AND "{column}" IS NOT {placeholder}', (self.owner,))
        self.db.commit()

    def after_seed(self):
        """preprod/after-seed.sql as it is, with foreign keys enforced on every statement."""
        self.db.executescript(AFTER_SEED.read_text(encoding='utf-8'))
        self.db.commit()

    def seeded(self):
        self.tool_replaces_the_declared_column()
        self.after_seed()
        return self

    def write(self, table, column, value):
        self.db.execute(f'UPDATE "{table}" SET "{column}" = ?', (value,))
        self.db.commit()

    def tool_redacts(self, table, column):
        """STAND-IN for the tool's redaction after after-seed.sql: whatever has the parts of an address becomes the
        placeholder, and an escape's letter before it stays. The column's CHECK decides whether the result may be stored."""
        self.db.create_function('redacted', 1, lambda text: text and re.sub(r'(?<![\w.%+-])((?<=\\)[a-z])?[\w.%+-]*(?<=[\w.%+-])@[A-Za-z0-9][A-Za-z0-9.-]*', rf'\g<1>{REDACTED}', text))
        self.db.execute(f'UPDATE "{table}" SET "{column}" = redacted("{column}")')
        self.db.commit()

    def column(self, table, column):
        return [row[0] for row in self.db.execute(f'SELECT "{column}" FROM "{table}" ORDER BY rowid')]

    def count(self, table):
        return self.db.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]

    def tables(self):
        return [row[0] for row in self.db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]

    def off_their_shape(self):
        """STAND-IN for what the tool asks of a column declared not an address: every value that is not NULL and is not text,
        does not match the declared pattern in full, or holds another number of @ than the pattern spells. The tool's two
        rules against a mailbox are its own and are not repeated here."""
        found = []
        for entry in jsonc(DECLARATION)[LIVE_DATABASE]:
            if 'notAddress' in entry:
                table, column, pattern = entry['table'], entry['column'], entry['pattern']
                found += [(table, column, value) for (value,) in self.db.execute(
                    f'SELECT "{column}" FROM "{table}" WHERE "{column}" IS NOT NULL AND NOT (typeof("{column}") = \'text\' AND "{column}" GLOB ? '
                    f'AND length("{column}") - length(replace("{column}", \'@\', \'\')) = ?)', (pattern, pattern.count('@')))]
        return found

    def addresses_outside_free_text(self):
        """What the tool's scan asks: every address-shaped value, in any column that is declared neither free text nor not an
        address, with where it is."""
        free_text = {(e['table'], e['column']) for e in jsonc(DECLARATION)[LIVE_DATABASE] if 'freeText' in e or 'notAddress' in e}
        found = []
        for table in self.tables():
            for info in self.db.execute(f'PRAGMA table_xinfo("{table}")').fetchall():
                if (table, info['name']) in free_text:
                    continue
                for (value,) in self.db.execute(f'SELECT "{info["name"]}" FROM "{table}"'):
                    if isinstance(value, str):
                        found += [(table, info['name'], address) for address in ADDRESS.findall(value)]
        return found


class Case(unittest.TestCase):
    def copy(self, **how):
        made = Copy(**how)
        self.addCleanup(made.close)
        return made


class TheFixture(Case):
    def test_before_the_sql_the_copy_holds_every_persons_address_in_all_three_keyed_columns(self):
        copy = self.copy()
        self.assertEqual(set(copy.column('users', 'email')), {OWNER, *OTHERS})
        self.assertEqual(set(copy.column('attempts', 'user_email')), {OWNER, *OTHERS})
        self.assertEqual(set(copy.column('quiz_sets', 'created_by')), {OWNER, ADA, CAROL})
        self.assertEqual(set(copy.column('evaluation_calls', 'user_email')), {OWNER, ADA, BOB})

    def test_the_tools_own_rewrite_cannot_do_the_keyed_columns_which_is_why_the_sql_does(self):
        # The limit this file works around: a placeholder from the row's own id breaks the key.
        copy = self.copy()
        with self.assertRaises(sqlite3.IntegrityError):  # the child first: its new value has no users row
            copy.db.execute("UPDATE attempts SET user_email = 'user-' || id || '@preprod.invalid' WHERE user_email <> ?", (OWNER,))
        with self.assertRaises(sqlite3.IntegrityError):  # the parent first: its attempts still name the old value
            copy.db.execute("UPDATE users SET email = 'user-' || rowid || '@preprod.invalid' WHERE email <> ?", (OWNER,))


class EveryOtherAddressIsGone(Case):
    def test_from_every_table_that_carried_one_parents_and_children_alike(self):
        copy = self.copy().seeded()
        for table, column in (*KEYED, ('evaluation_calls', 'user_email')):
            values = copy.column(table, column)
            self.assertTrue(values, f'{table}.{column}')
            for value in values:
                self.assertTrue(value == OWNER or PLACEHOLDER.match(value), f'{table}.{column} still holds {value}')
        for table, column, address in copy.addresses_outside_free_text():
            self.assertTrue(address == OWNER or address.endswith('@preprod.invalid'), f'{table}.{column} holds {address}')

    def test_what_is_only_shaped_like_an_address_sits_in_declared_free_text_which_the_tool_redacts(self):
        # A message id and `recall@10`: nobody's address, and the scan cannot know that. Undeclared, each fails the copy.
        copy = self.copy().seeded()
        self.assertEqual(copy.addresses_outside_free_text(), [found for found in copy.addresses_outside_free_text()
                                                              if found[2] == OWNER or found[2].endswith('@preprod.invalid')])
        self.assertEqual(copy.column('marking_alerts', 'message_id'), ['<0100018f-abc@akshayprabhakant.com>'])  # the tool's to redact, not this SQL's

    def test_no_text_anywhere_outside_the_declared_free_text_names_another_person(self):
        copy = self.copy().seeded()
        dump = '\n'.join(copy.db.iterdump())
        free_text_only = {('attempt_text_answers', 'body'), ('users', 'display_name')}  # where the fixture wrote one in running text
        declared = {(e['table'], e['column']) for e in jsonc(DECLARATION)[LIVE_DATABASE] if 'freeText' in e}
        self.assertLessEqual(free_text_only, declared)
        for other in OTHERS:
            for line in dump.splitlines():
                if other in line:
                    self.assertTrue(any(f'"{table}"' in line for table, _ in free_text_only), f'{other} is still in: {line[:80]}')

    def test_a_person_gets_one_placeholder_and_their_attempts_and_sets_follow_it(self):
        copy = self.copy().seeded()
        people = set(copy.column('users', 'email')) - {OWNER}
        self.assertEqual(len(people), len(OTHERS))  # one each, none shared
        by_attempt = dict(copy.db.execute('SELECT id, user_email FROM attempts').fetchall())
        self.assertEqual(by_attempt['att-ada'], by_attempt['att-ada-2'])  # one person's two attempts stay one person's
        self.assertEqual(len({by_attempt['att-ada'], by_attempt['att-bob'], by_attempt['att-carol']}), 3)
        by_set = dict(copy.db.execute('SELECT id, created_by FROM quiz_sets').fetchall())
        self.assertEqual(by_set[2], by_attempt['att-ada'])  # the set Ada made and the attempts Ada took: still the same person
        self.assertEqual(by_set[3], by_attempt['att-carol'])
        self.assertLessEqual({*by_attempt.values(), *by_set.values()}, people | {OWNER})

    def test_every_row_is_still_there_and_every_foreign_key_holds(self):
        before, copy = self.copy(), self.copy().seeded()
        for table in before.tables():
            expected = 0 if table in ('evaluator_keys', 'evaluator_entries') else before.count(table)
            self.assertEqual(copy.count(table), expected, table)
        self.assertEqual(copy.db.execute('PRAGMA foreign_key_check').fetchall(), [])
        self.assertEqual(copy.db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')

    def test_a_name_and_the_rest_of_a_persons_row_stay_with_their_placeholder(self):
        copy = self.copy().seeded()
        rows = {row['display_name']: row for row in copy.db.execute('SELECT * FROM users')}
        self.assertEqual((rows['Ada']['role'], rows['Ada']['created_at']), ('solver', 2))
        self.assertTrue(PLACEHOLDER.match(rows['Ada']['email']))


class TheOwnersRowsSurvive(Case):
    def test_the_owners_user_row_attempts_and_set_keep_the_owners_address(self):
        copy = self.copy().seeded()
        self.assertEqual(copy.db.execute('SELECT display_name, created_at FROM users WHERE email = ?', (OWNER,)).fetchall()[0][:], ('Owner', 1))
        self.assertEqual([row[0] for row in copy.db.execute('SELECT id FROM attempts WHERE user_email = ? ORDER BY id', (OWNER,))],
                         ['att-owner', 'att-owner-2'])
        self.assertEqual([row[0] for row in copy.db.execute('SELECT id FROM quiz_sets WHERE created_by = ?', (OWNER,))], [1])
        self.assertEqual(copy.column('evaluation_calls', 'user_email').count(OWNER), 1)

    def test_an_owner_with_no_marking_call_is_replaced_like_anyone_else_so_nothing_is_kept_by_guessing(self):
        # The SQL names no address. It knows the owner's only from the column the tool has
        # already proved; with no row there, it keeps nobody.
        copy = self.copy(owner_has_a_call=False).seeded()
        for table, column in KEYED:
            for value in copy.column(table, column):
                self.assertTrue(PLACEHOLDER.match(value), f'{table}.{column} holds {value}')
        self.assertEqual(copy.addresses_outside_free_text(), [found for found in copy.addresses_outside_free_text() if found[2].endswith('@preprod.invalid')])
        self.assertEqual(copy.db.execute('PRAGMA foreign_key_check').fetchall(), [])


class TheStoredKeys(Case):
    def test_no_evaluator_key_or_entry_is_in_the_copy_and_the_ledger_rows_that_named_them_remain(self):
        before, copy = self.copy(), self.copy().seeded()
        self.assertEqual((copy.count('evaluator_keys'), copy.count('evaluator_entries')), (0, 0))
        self.assertEqual(copy.count('evaluation_calls'), before.count('evaluation_calls'))


class TextAtItsColumnsLimit(Case):
    """The redaction makes text longer, and a CHECK that refuses the longer text would fail the whole copy."""

    def setUp(self):
        self.one = self.copy()

    def redacted(self, table, column, value):
        copy = self.one
        copy.write(table, column, value)  # the schema takes the value as it is: the live database may hold it
        copy.seeded().tool_redacts(table, column)
        (stored,) = set(copy.column(table, column))
        return stored

    def test_an_address_in_a_value_at_the_limit_neither_fails_the_copy_nor_stays_in_part(self):
        for (table, column), limit in LIMITED.items():
            for address in ('ada@example.com', 'a@b.co', 'recall@10 or sklearn.metrics', 'a@b.co ' * 3):
                for length in range(limit - 30, limit + 1):
                    room = length - len(address) - 1
                    for value in (f'{"x" * room} {address}', f'{address} {"x" * room}', f'{"x" * (room // 2)} {address}{"y" * (room - room // 2)}'):
                        with self.subTest(column=column, length=length, address=address):
                            stored = self.redacted(table, column, value.strip())
                            self.assertEqual(stored.replace(REDACTED, '').count('@'), 0, stored[-80:])
                            self.assertNotIn('example', stored)

    def test_text_with_room_for_its_redaction_is_kept(self):
        for (table, column), limit in LIMITED.items():
            value = 'x' * (limit - 22 - 5) + r' \n@b'  # the most one address can grow, to exactly the limit
            stored = self.redacted(table, column, value)
            self.assertEqual((len(stored), stored), (limit, 'x' * (limit - 27) + rf' \n{REDACTED}'), column)

    def test_text_at_the_limit_with_no_address_is_kept(self):
        for (table, column), limit in LIMITED.items():
            self.assertEqual(self.redacted(table, column, 'x' * limit), 'x' * limit, column)


class TheSqlItself(Case):
    def test_it_does_the_same_whoever_the_owner_is_and_whatever_the_row_ids_are(self):
        for owner in (OWNER, 'someone.else@example.net'):
            for ids_from in (0, 7000):
                with self.subTest(owner=owner, ids_from=ids_from):
                    copy = self.copy(owner=owner, ids_from=ids_from).seeded()
                    takers = dict(copy.db.execute('SELECT id, user_email FROM attempts').fetchall())
                    authors = dict(copy.db.execute('SELECT seq, created_by FROM quiz_sets').fetchall())
                    self.assertEqual((takers['att-owner'], takers['att-owner-2'], authors[1]), (owner,) * 3)
                    self.assertEqual((takers['att-ada'], takers['att-carol']), (takers['att-ada-2'], authors[3]))
                    self.assertEqual(takers['att-ada'], authors[2])
                    self.assertEqual(len({takers['att-ada'], takers['att-bob'], takers['att-carol']}), 3)
                    for table, column in KEYED:
                        for value in copy.column(table, column):
                            self.assertTrue(value == owner or PLACEHOLDER.match(value), f'{table}.{column} holds {value}')
                    self.assertEqual((copy.count('evaluator_keys'), copy.count('evaluator_entries')), (0, 0))
                    self.assertEqual(copy.db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_the_database_still_enforces_its_checks_afterwards(self):
        copy = self.copy().seeded()
        self.assertEqual(copy.db.execute('PRAGMA foreign_keys').fetchone()[0], 1)
        self.assertEqual(copy.db.execute('PRAGMA ignore_check_constraints').fetchone()[0], 0)

    def test_running_it_again_changes_nothing(self):
        copy = self.copy().seeded()
        before = '\n'.join(copy.db.iterdump())
        copy.after_seed()
        self.assertEqual('\n'.join(copy.db.iterdump()), before)

    def test_it_fails_whole_rather_than_leave_a_child_behind(self):
        # Without the statement that makes the new users rows, the first child update has
        # nothing to point at: the foreign key refuses it, and the tool then empties the copy.
        copy = self.copy()
        copy.tool_replaces_the_declared_column()
        text = AFTER_SEED.read_text(encoding='utf-8')
        start = text.index('INSERT INTO users')
        without_parents = text[:start] + text[text.index('UPDATE attempts'):]
        with self.assertRaises(sqlite3.IntegrityError):
            copy.db.executescript(without_parents)


class TheDeclaration(Case):
    def schema(self):
        copy = self.copy()
        return {table: {info['name'] for info in copy.db.execute(f'PRAGMA table_xinfo("{table}")')} for table in copy.tables()}

    def test_the_live_database_has_its_entry_and_every_declared_column_exists(self):
        declaration = jsonc(DECLARATION)
        self.assertEqual(list(declaration), [LIVE_DATABASE])
        schema = self.schema()
        for entry in declaration[LIVE_DATABASE]:
            self.assertIn(entry['column'], schema[entry['table']], entry)
            self.assertEqual(len({'id', 'freeText', 'notAddress'} & set(entry)), 1, entry)

    def test_every_column_named_after_an_address_is_the_declared_one_or_one_the_sql_replaces(self):
        # By name only: a column that stores an address under another name is not seen here; the tool's scan is what finds it.
        declared = {(e['table'], e['column']) for e in jsonc(DECLARATION)[LIVE_DATABASE] if 'id' in e}
        self.assertEqual(declared, {('evaluation_calls', 'user_email')})
        named_so = {(table, column) for table, columns in self.schema().items() for column in columns if re.search(r'e?mail|address|created_by', column, re.I)}
        holds_no_address = {('marking_alerts', 'mail'), ('marking_alerts', 'mail_at')}  # what became of an alert's email, and when
        self.assertEqual(named_so - holds_no_address, declared | set(KEYED))

    # Text columns that hold no running text and cannot hold an @: ids and tokens the app made,
    # states and kinds from a fixed list, dates, a provider's name from the code's own list, a
    # slug the API holds to lower-case letters, digits and hyphens.
    NO_RUNNING_TEXT = {
        'attempt_questions': {'attempt_id', 'kind'}, 'attempt_results': {'attempt_id'}, 'attempt_selections': {'attempt_id'},
        'attempt_text_answers': {'attempt_id'},
        'attempt_text_marks': {'attempt_id', 'status', 'provider', 'claim', 'retry_day'},
        'attempts': {'id', 'difficulty', 'style', 'scoring_policy', 'status'},
        'evaluation_calls': {'token', 'provider', 'attempt_id', 'trigger', 'day', 'month'},
        'marking_alerts': {'attempt_id', 'kind', 'claim', 'mail'},
        'questions': {'kind'}, 'quiz_sets': {'difficulty', 'style', 'scoring_policy', 'status', 'visibility'},
        'scheduled_test_alert': {'send_id', 'outcome'}, 'subtopics': {'slug'}, 'topics': {'slug'}, 'users': {'role'},
    }
    # Tables after-seed.sql empties: no row of them is in a copy, whatever their columns hold.
    EMPTIED = {'evaluator_keys', 'evaluator_entries'}

    def test_every_text_column_of_the_schema_is_in_one_of_five_lists(self):
        # A migration that adds a text column fails here until its author says which it is:
        # the copy of a column nobody classified is what leaks, or what fails a seed on live data.
        copy = self.copy()
        entries = jsonc(DECLARATION)[LIVE_DATABASE]
        contact = {(e['table'], e['column']) for e in entries if 'id' in e}
        free_text = {(e['table'], e['column']) for e in entries if 'freeText' in e}
        not_address = {(e['table'], e['column']) for e in entries if 'notAddress' in e}
        no_running_text = {(table, column) for table, columns in self.NO_RUNNING_TEXT.items() for column in columns}
        lists = (contact, set(KEYED), not_address, free_text, no_running_text)
        text_columns = set()
        for table in copy.tables():
            if table in self.EMPTIED:
                continue
            for info in copy.db.execute(f'PRAGMA table_xinfo("{table}")').fetchall():
                if (info['type'] or '').upper() in ('TEXT', ''):
                    text_columns.add((table, info['name']))
        self.assertEqual(text_columns - set().union(*lists), set(), 'a text column in none of the five lists')
        self.assertEqual(set().union(*lists) - text_columns, set(), 'a listed column the schema does not have')
        for one, other in ((a, b) for i, a in enumerate(lists) for b in lists[i + 1:]):
            self.assertEqual(one & other, set(), 'a column in two lists')
        for table in self.EMPTIED:
            self.assertGreater(copy.count(table), 0, table)
        copy.seeded()
        for table in self.EMPTIED:
            self.assertEqual(copy.count(table), 0, table)

    def test_no_free_text_column_is_one_the_tool_cannot_redact(self):
        # The tool refuses a free-text entry on a column under a UNIQUE constraint or a generated one.
        copy = self.copy()
        for table, column in {(e['table'], e['column']) for e in jsonc(DECLARATION)[LIVE_DATABASE] if 'freeText' in e}:
            for index in copy.db.execute(f'PRAGMA index_list("{table}")').fetchall():
                if index['unique']:
                    self.assertNotIn(column, [c['name'] for c in copy.db.execute(f'PRAGMA index_info("{index["name"]}")')], f'{table}.{column}')
            (info,) = [i for i in copy.db.execute(f'PRAGMA table_xinfo("{table}")') if i['name'] == column]
            self.assertEqual(info['hidden'], 0, f'{table}.{column} is generated or hidden')
            self.assertEqual(info['pk'], 0, f'{table}.{column} is a key')

    def test_every_free_text_entry_says_why(self):
        for entry in jsonc(DECLARATION)[LIVE_DATABASE]:
            if 'freeText' in entry:
                self.assertGreater(len(entry['freeText'].split()), 3, entry)


class TheEndpointLabels(Case):
    """The two columns declared not an address hold the label of a model endpoint. The tool changes nothing in them and
    fails the copy on a value that is off the declared shape, so the shape has to fit what the Worker writes."""

    # What an admin may store for each provider the Worker registers (evaluators.PROVIDERS): its settings, as the form takes them.
    SETTINGS = {
        'anthropic': ({},),
        'bedrock': ({'region': 'us-east-1'}, {'region': 'ap-southeast-2'}),
        'azure': ({'endpoint': 'https://My-Resource.services.ai.azure.com/anthropic'},
                  {'endpoint': 'https://my-resource.services.ai.azure.com:443/anthropic/v1/messages/'}),
    }

    def labels(self, models=None):
        self.assertEqual(set(self.SETTINGS), set(PROVIDERS), 'a provider the Worker registers has no settings here')
        for provider, every in self.SETTINGS.items():
            for settings in every:
                for model in models or [preset.model for preset in PRICE_PRESETS if preset.provider == provider]:
                    yield model_endpoint(provider, settings, model)

    def stored(self, labels):
        """The labels in both columns of a copy after after-seed.sql, and those the declared shape refuses."""
        copy = self.copy()
        copy.db.execute('DELETE FROM evaluation_endpoints')
        for at, label in enumerate(labels):
            copy.db.execute('INSERT INTO evaluation_endpoints (endpoint, updated_at) VALUES (?, 1)', (label,))
            copy.db.execute("INSERT INTO evaluation_calls (token, key_id, provider, model, user_email, trigger, day, month, reserved_micros, rubric, created_at, endpoint) "
                            "VALUES (?, 1, 'p', 'm', ?, 'check', '2026-12-01', '2026-12', 0, '{}', 1, ?)", (f'label-{at}', OWNER, label))
        copy.db.commit()
        copy.seeded()
        return copy, {value for _, _, value in copy.off_their_shape()}

    def test_every_label_the_worker_writes_for_its_providers_has_the_declared_shape(self):
        labels = sorted(set(self.labels()))
        self.assertGreater(len(labels), len(self.SETTINGS))
        copy, refused = self.stored(labels)
        self.assertEqual(refused, set())
        # And the copy keeps them as they were: nothing replaces or redacts a label.
        self.assertEqual(sorted(copy.column('evaluation_endpoints', 'endpoint')), labels)
        self.assertEqual(sorted(set(copy.column('evaluation_calls', 'endpoint')) - {None, ENDPOINT}), sorted(set(labels) - {ENDPOINT}))

    def test_a_ledger_row_from_before_the_column_keeps_null_and_is_no_finding(self):
        copy = self.copy().seeded()
        self.assertIn(None, copy.column('evaluation_calls', 'endpoint'))
        self.assertEqual(copy.off_their_shape(), [])

    def test_a_value_of_another_shape_is_refused(self):
        # An address, an address before a label, a URL that holds an @, the label of a provider with no URL, and no text at all.
        others = [ADA, f'{ADA}@https://api.anthropic.com/v1/messages', 'm@https://someone@host.example/v1/messages', 'fake:fake-overlap', '']
        _, refused = self.stored(others)
        self.assertEqual(refused, set(others))

    def test_a_model_id_with_an_at_sign_of_its_own_is_not_admitted(self):
        # The app's rule for a model id allows an @ (services/evaluator_admin._MODEL_ID). Such a label holds two, and the
        # declared pattern spells one: that copy stops, and names the column (docs/adr/0037).
        labels = sorted(set(self.labels(models=['claude-haiku@20261001'])))
        _, refused = self.stored(labels)
        self.assertEqual(refused, set(labels))


if __name__ == '__main__':
    unittest.main()
