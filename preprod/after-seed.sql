-- Run by the portfolio-app tool on quiz-app-preprod after every copy of the live database,
-- and on nothing else. docs/adr/0036 has the reasons.
--
-- It runs after the tool has replaced and proved the declared contact column
-- (preprod/contact-columns.json) and before the tool scans every other column for an email
-- address. A value the scan finds that is neither the owner's address nor at
-- preprod.invalid fails the copy, and the tool empties the database again. So nothing here
-- is trusted: what it leaves is checked.
--
-- The numbers in section 3 are the schema's own length limits and the length the tool's
-- placeholder adds: none is a figure about the data.
--
-- Each statement leaves every foreign key satisfied, so the file is right whether D1 runs it
-- as one transaction or statement by statement.

-- 1. No evaluator key in the copy.
--
-- A key is stored sealed under the live Worker's KEY_ENCRYPTION_KEY. The pre-prod Worker has
-- a key of its own and cannot open it, so a copied key could never make a model call. The
-- rows go all the same: a sealed credential of the live app has no place in pre-prod. The
-- entries that name a key go with them. An evaluator for pre-prod is entered on pre-prod's
-- own admin page.
DELETE FROM evaluator_entries;
DELETE FROM evaluator_keys;

-- 2. Nobody's address but the owner's in users.email, attempts.user_email and
--    quiz_sets.created_by.
--
-- The address is the users table's primary key and the other two columns are foreign keys to
-- it, so the three change together: a new users row under a placeholder, the rows that named
-- the old address moved to it, then the old row deleted.
--
-- This file is public and fixed, so it cannot name the owner's address. It does not have to.
-- By now the tool has rewritten evaluation_calls.user_email and proved it: every value there
-- is its own row's placeholder or the owner's address. So an address in that column that is
-- not at preprod.invalid is the owner's, and a users row with that address is kept. If the
-- owner has no row in evaluation_calls, nobody is kept: the owner's own rows get a
-- placeholder too, and the owner signed in on pre-prod starts with an empty account.
--
-- A placeholder is taker-<n>@preprod.invalid, n being the row's rowid in the copy: unique, so
-- the primary key holds, and it says nothing about the person. Not user-<n>, which is what
-- the tool writes into evaluation_calls from that table's own ids: the two numberings are
-- unrelated, and one name for both would tie a call to the wrong person.

INSERT INTO users (email, display_name, role, created_at)
SELECT 'taker-' || rowid || '@preprod.invalid', display_name, role, created_at
FROM users
WHERE email NOT LIKE '%@preprod.invalid'
  AND lower(trim(email)) NOT IN (
    SELECT lower(trim(user_email)) FROM evaluation_calls WHERE user_email NOT LIKE '%@preprod.invalid');

UPDATE attempts
SET user_email = (SELECT 'taker-' || u.rowid || '@preprod.invalid' FROM users u WHERE u.email = attempts.user_email)
WHERE user_email NOT LIKE '%@preprod.invalid'
  AND lower(trim(user_email)) NOT IN (
    SELECT lower(trim(user_email)) FROM evaluation_calls WHERE user_email NOT LIKE '%@preprod.invalid');

UPDATE quiz_sets
SET created_by = (SELECT 'taker-' || u.rowid || '@preprod.invalid' FROM users u WHERE u.email = quiz_sets.created_by)
WHERE created_by NOT LIKE '%@preprod.invalid'
  AND lower(trim(created_by)) NOT IN (
    SELECT lower(trim(user_email)) FROM evaluation_calls WHERE user_email NOT LIKE '%@preprod.invalid');

DELETE FROM users
WHERE email NOT LIKE '%@preprod.invalid'
  AND lower(trim(email)) NOT IN (
    SELECT lower(trim(user_email)) FROM evaluation_calls WHERE user_email NOT LIKE '%@preprod.invalid');

-- 3. No text the tool's redaction would make too long for its column.
--
-- After this file the tool puts redacted@preprod.invalid, 24 characters, in the place of
-- whatever is shaped like an address inside a free-text column. The shortest thing it
-- replaces is a@b, and it may keep one character of an escape before it, so a value grows by
-- at most 22 characters for each @ in it. Three of those columns have a CHECK on their length,
-- and a value that would outgrow it fails the whole copy.
--
-- Such a value becomes the placeholder whole, which is what the tool itself writes when it
-- cannot redact a part. It is not cut to fit: a cut could end inside an address and leave a
-- piece of it that the scan no longer knows for one. A value with no @ is never touched.

UPDATE users SET display_name = 'redacted@preprod.invalid'
WHERE length(trim(display_name)) + 22 * (length(display_name) - length(replace(display_name, '@', ''))) > 60;

UPDATE attempt_text_answers SET body = 'redacted@preprod.invalid'
WHERE length(body) + 22 * (length(body) - length(replace(body, '@', ''))) > 10000;

UPDATE attempt_text_marks SET feedback = 'redacted@preprod.invalid'
WHERE length(feedback) + 22 * (length(feedback) - length(replace(feedback, '@', ''))) > 400;
