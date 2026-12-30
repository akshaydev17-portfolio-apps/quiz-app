"""What the three workflows may and may not do to each database and to the live Workers.

Run, from backend/ (PyYAML is in its dev group):
    uv run python -B -m unittest discover -s ../.github/scripts -p 'test_*.py' -v

Each workflow file is parsed as YAML into its triggers, jobs and steps. The tests then do
two things:

  * run the deploy's Guard step and the step that closes a release as bash, with a runner's
    environment variables, and assert what each exits with, says and starts;
  * assert on the parsed model: which trigger starts what, which GitHub environment a job
    runs in, the inputs of every action of the portfolio-app tool, the deploy commands, and
    the order of a deploy's steps.

They hold the rules that keep a merge from writing the live database or deploying the live
Workers, a pre-prod step off the live database, a release from reaching either around the
release gate, and pre-prod from sending email; and the rules of a versioned release: it
names its version, the version reaches the gate before anything is built, migrated or
deployed, the tag is made by one job that runs only after the deploy succeeded and is the
only job whose token may write, and no workflow writes a switch store. They show what the
files say and what the Guard does; what a real run does on GitHub and Cloudflare, only a
real run shows (docs/adr/0036-pre-prod-and-release.md,
docs/adr/0038-a-release-has-a-version-a-public-release-notes-page-and-a-tag.md).
"""

import itertools
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import access_check  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO / '.github' / 'workflows'
ALL = ('ci.yml', 'deploy.yml', 'release.yml')
DEPLOY = './.github/workflows/deploy.yml'
TOOL = 'akshaydev17-portfolio-apps/my-skills-package/actions/'
ON_MERGE = "github.event_name == 'push' && github.ref == 'refs/heads/main'"
PREPROD_ONLY = "inputs.environment == 'preprod'"
PRODUCTION_ONLY = "inputs.environment == 'production'"
WRANGLER_ENV = "${{ inputs.environment == 'preprod' && '--env preprod' || '' }}"
# The lowest version of the tool any line may name: from it on, the release gate and the tag
# step read the release records through the store's log, not from their keys alone.
TOOL_FLOOR = (9, 0, 0)
A_VERSION = 'v1.0.0'
A_SHA = 'a379796bf8a5fb7bcc877c2ee05ee8fc8bfa5a5e'
ANOTHER_SHA = '036f760c2f1d4e5b6a7988776655443322110fed'
TOKEN_SECRETS = ('CF_ACCESS_CLIENT_ID', 'CF_ACCESS_CLIENT_SECRET')
DEPLOY_TOKEN = {'cloudflare-api-token': '${{ secrets.CLOUDFLARE_API_TOKEN }}', 'cloudflare-account-id': '${{ secrets.CLOUDFLARE_ACCOUNT_ID }}'}
OWN_ACCESS_CHECK = 'python3 .github/scripts/access_check.py'
# The owner's address: the one a pre-prod copy keeps. A secret of the `preprod` environment,
# handed to the tool through this input of its two actions that may copy the live database.
OWNER_SECRET = 'PREPROD_OWNER_EMAIL'
OWNER_INPUT = {'preprod-owner-email': '${{ secrets.PREPROD_OWNER_EMAIL }}'}
# What check-env is told pre-prod may do: run the every-minute job, and name one address
# in its send_email binding, at a domain that cannot exist.
PREPROD_MAY = {'allow-cron': '* * * * *', 'allowed-destination': 'nobody@preprod.invalid'}
SEED_NAME = 'Replace the pre-prod database with a copy of the live one (preprod, on request)'
MIGRATE_NAMES = {'preprod': 'Apply pending migrations to the pre-prod database (preprod)',
                 'production': 'Apply pending migrations to the live database (production)'}


def workflow(name):
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding='utf-8'))


def jsonc(path):
    """A JSON file with comments, parsed."""
    text = (REPO / path).read_text(encoding='utf-8')
    return json.loads(re.sub(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/', lambda found: found.group(0) if found.group(0).startswith('"') else '', text, flags=re.S))


def triggers(name):
    """The events that start the workflow, each with its settings. YAML 1.1 reads a bare `on` as true."""
    doc = workflow(name)
    on = doc['on'] if 'on' in doc else doc[True]
    return on if isinstance(on, dict) else {event: None for event in ([on] if isinstance(on, str) else on)}


def jobs(name):
    return workflow(name)['jobs']


def deploy_steps():
    return jobs('deploy.yml')['deploy']['steps']


def every_job_and_step(name):
    """Each job of a workflow, then each of its steps: everything that can hold `uses`, `run` or a setting."""
    for job in jobs(name).values():
        yield job
        yield from job.get('steps', [])


def strings(node):
    """Every string value under a parsed node, at any depth."""
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from strings(value)


def running(command):
    """The deploy steps whose whole script is `command`."""
    return [step for step in deploy_steps() if step.get('run', '').strip() == command]


def commands(step):
    """Each command of a step's script as the list of its arguments, without the comments."""
    for line in step.get('run', '').replace('\\\n', ' ').splitlines():
        words = shlex.shlex(line, posix=True, punctuation_chars=True)
        words.whitespace_split = True
        for is_operator, command in itertools.groupby(words, key=lambda word: word[:1] in tuple('();<>|&')):
            if not is_operator:
                yield list(command)


def names(step, word):
    """Whether `word` is an argument of a command the step runs."""
    return any(word in command for command in commands(step))


def tool_action(step):
    """The portfolio-app action a step uses (`check-env`), or None."""
    uses = step.get('uses', '')
    return uses[len(TOOL):].split('@')[0] if uses.startswith(TOOL) else None


def tool_steps(action):
    return [step for step in deploy_steps() if tool_action(step) == action]


def index_of(predicate):
    found = [i for i, step in enumerate(deploy_steps()) if predicate(step)]
    assert len(found) == 1, f'expected one such step, found {len(found)}'
    return found[0]


def named(fragment):
    return lambda step: fragment in step.get('name', '')


def run_script(step, env):
    """Runs a step's script as a runner would, with `env` as its whole environment."""
    # No standard input: handed a socket there, bash takes itself for a remote shell and
    # reads the user's ~/.bashrc first, whose output would be taken for the step's.
    return subprocess.run([shutil.which('bash'), '-e', '-o', 'pipefail', '-c', step['run']], env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=30)


def guard(**env):
    """Runs the deploy's Guard step as a runner would. Returns (exit code, what it printed)."""
    step = deploy_steps()[0]
    assert step['name'] == 'Guard'
    base = {
        'PATH': os.environ['PATH'], 'ENVIRONMENT': 'preprod', 'GITHUB_REF': 'refs/heads/main', 'EVENT': 'push',
        'SHA': A_SHA, 'GITHUB_SHA': A_SHA, 'GITHUB_REPOSITORY': 'akshaydev17-portfolio-apps/quiz-app',
        'CLOUDFLARE_API_TOKEN': 'token', 'CLOUDFLARE_ACCOUNT_ID': 'account',
        'CF_ACCESS_CLIENT_ID': 'id', 'CF_ACCESS_CLIENT_SECRET': 'secret', 'VERSION': '',
    }
    done = run_script(step, {**base, **env})
    return done.returncode, done.stdout + done.stderr


class TheFiles(unittest.TestCase):
    def test_every_workflow_file_is_one_these_tests_read(self):
        self.assertEqual(sorted(p.name for p in WORKFLOWS.iterdir()), sorted(ALL))

    def test_every_script_has_its_tests_beside_it(self):
        self.assertEqual(sorted(p.name for p in (REPO / '.github' / 'scripts').glob('*.py')),
                         ['access_check.py', 'smoke.py', 'test_access_check.py', 'test_preprod_copy.py', 'test_smoke.py', 'test_workflows.py'])


class TheTool(unittest.TestCase):
    def test_its_actions_are_taken_at_one_exact_version_on_every_line(self):
        used, versions = [], set()
        for name in ALL:
            for item in every_job_and_step(name):
                uses = item.get('uses', '')
                if 'my-skills-package' not in uses:
                    continue
                match = re.fullmatch(rf'{re.escape(TOOL)}([a-z-]+)@(.+)', uses)
                self.assertIsNotNone(match, f'{name}: {uses}')
                self.assertRegex(match.group(2), r'\Av\d+\.\d+\.\d+\Z', f'{name}: {uses}')
                versions.add(match.group(2))
                used.append((name, match.group(1)))
        self.assertEqual(used, [('ci.yml', 'check-env'), ('ci.yml', 'flags-check')] + [('deploy.yml', action) for action in (
            'release-gate', 'check-env', 'check-access', 'check-workers', 'seed', 'migrate', 'migrate', 'verify-deploy')]
            + [('release.yml', 'release-tag')])
        self.assertEqual(len(versions), 1, versions)
        (version,) = versions
        self.assertGreaterEqual(tuple(int(part) for part in version[1:].split('.')), TOOL_FLOOR, version)

    def test_no_line_of_a_workflow_names_an_older_version_of_it_even_in_a_comment(self):
        for name in ALL:
            for line in (WORKFLOWS / name).read_text(encoding='utf-8').splitlines():
                for found in re.finditer(r'my-skills-package/actions/[a-z-]+@v(\d+)\.(\d+)\.(\d+)', line):
                    self.assertGreaterEqual(tuple(int(part) for part in found.groups()), TOOL_FLOOR, f'{name}: {line.strip()}')

    def test_no_workflow_writes_a_switch_store(self):
        # The release notes and the switch states are written by hand, with the tool's `flags`
        # commands (README, "Releases"). No job runs one, uses an action of the tool that writes
        # a store's log (flags-record-check, rollback), or runs a wrangler kv command.
        for name in ALL:
            for item in every_job_and_step(name):
                self.assertNotIn(tool_action(item), ('flags-record-check', 'rollback', 'flags'), f'{name}: {item.get("name")}')
                for command in commands(item):
                    self.assertNotIn('kv', command, f'{name}: {item.get("name")}')
                    self.assertNotIn('flags', command, f'{name}: {item.get("name")}')

    def test_the_switches_are_checked_in_every_run_of_the_tests_from_the_checkout_with_no_token(self):
        (check,) = [step for step in jobs('ci.yml')['test']['steps'] if tool_action(step) == 'flags-check']
        self.assertNotIn('if', check)
        self.assertNotIn('with', check)  # the checkout, and nothing else: it reads tracked files only
        self.assertNotIn('env', check)
        self.assertEqual(jsonc('flags.json'), {'version': 1, 'flags': {}, 'retired': []})

    def test_no_step_filters_or_wraps_what_the_tool_prints(self):
        # The tool prints no figure about the data itself, so its seed and migrate run as actions.
        for name in ALL:
            for item in every_job_and_step(name):
                for command in commands(item):  # no step runs the tool itself, piped or wrapped: only its actions do
                    self.assertFalse(any(re.search(r'portfolio-app(\.mjs)?$', word) for word in command), f'{name}: {item.get("name")}')

    def test_dependabot_proposes_its_new_versions_alone_and_at_once(self):
        config = yaml.safe_load((REPO / '.github' / 'dependabot.yml').read_text(encoding='utf-8'))
        self.assertEqual(config, {'version': 2, 'updates': [{
            'package-ecosystem': 'github-actions', 'directory': '/', 'schedule': {'interval': 'daily'},
            'cooldown': {'default-days': 3, 'exclude': ['akshaydev17-portfolio-apps/my-skills-package']},
            'groups': {'other-actions': {'patterns': ['*'], 'exclude-patterns': ['akshaydev17-portfolio-apps/my-skills-package*']}},
        }]})

    def test_every_token_it_is_handed_is_the_environments_deploy_token(self):
        for step in deploy_steps():
            if tool_action(step) in (None, 'check-env'):  # check-env needs none
                continue
            for key, value in DEPLOY_TOKEN.items():
                self.assertEqual(step['with'][key], value, step['name'])
        self.assertEqual(jobs('deploy.yml')['deploy']['env']['CLOUDFLARE_API_TOKEN'], '${{ secrets.CLOUDFLARE_API_TOKEN }}')
        self.assertEqual(jobs('deploy.yml')['deploy']['env']['CLOUDFLARE_ACCOUNT_ID'], '${{ secrets.CLOUDFLARE_ACCOUNT_ID }}')
        (tag,) = [step for step in jobs('release.yml')['tag']['steps'] if tool_action(step) == 'release-tag']
        for key, value in DEPLOY_TOKEN.items():
            self.assertEqual(tag['with'][key], value)

    def test_check_env_reads_both_worker_configs_and_the_environments_branch_rule(self):
        in_ci = [s for s in jobs('ci.yml')['test']['steps'] if tool_action(s) == 'check-env']
        self.assertEqual((len(in_ci), len(tool_steps('check-env'))), (1, 1))
        for step in in_ci + tool_steps('check-env'):
            self.assertNotIn('wrangler', step['with'])  # default: every tracked wrangler.jsonc
            self.assertNotIn('files-only', step['with'])
            self.assertNotIn('path', step['with'])


class WhoStartsWhat(unittest.TestCase):
    def test_a_merge_deploys_its_own_commit_to_pre_prod_after_the_tests(self):
        self.assertEqual(set(triggers('ci.yml')), {'push', 'pull_request', 'workflow_dispatch'})
        self.assertEqual(triggers('ci.yml')['push'], {'branches': ['main']})
        job = jobs('ci.yml')['deploy-preprod']
        self.assertEqual(job['needs'], 'test')
        self.assertEqual(job['if'], ON_MERGE)
        self.assertEqual(job['uses'], DEPLOY)
        self.assertEqual(job['with'], {'environment': 'preprod', 'sha': '${{ github.sha }}'})

    def test_ci_has_two_jobs_and_the_tests_hold_no_secret_and_run_in_no_environment(self):
        self.assertEqual(set(jobs('ci.yml')), {'test', 'deploy-preprod'})
        self.assertNotIn('environment', jobs('ci.yml')['test'])
        self.assertNotIn('secrets', jobs('ci.yml')['test'])
        for value in strings(jobs('ci.yml')['test']):
            self.assertIsNone(re.search(r'\bsecrets\.', value), value)
        self.assertEqual(jobs('ci.yml')['deploy-preprod']['secrets'], 'inherit')  # the deploy's, from its environment

    def test_every_deploy_command_ci_runs_itself_is_a_dry_run(self):
        deploys = [command for step in jobs('ci.yml')['test']['steps'] for command in commands(step) if 'deploy' in command]
        self.assertEqual(len(deploys), 4)
        for command in deploys:
            self.assertIn('--dry-run', command)
        self.assertEqual([command[command.index('--env') + 1] for command in deploys if '--env' in command], ['preprod', 'preprod'])

    def test_the_release_is_started_by_hand_with_a_commit_and_a_version_and_deploys_exactly_that_commit(self):
        self.assertEqual(set(triggers('release.yml')), {'workflow_dispatch'})
        inputs = triggers('release.yml')['workflow_dispatch']['inputs']
        self.assertEqual(set(inputs), {'sha', 'version'})
        self.assertEqual(inputs['sha'], {'description': 'The full 40-character sha of the commit to release: the one pre-prod is running',
                                         'required': True, 'type': 'string'})
        # GitHub refuses a run with no version; the Guard refuses an empty one (TheGuard).
        self.assertEqual((inputs['version']['required'], inputs['version']['type']), (True, 'string'))
        self.assertNotIn('default', inputs['version'])
        self.assertEqual(list(jobs('release.yml')), ['production', 'tag'])
        job = jobs('release.yml')['production']
        self.assertEqual(job['uses'], DEPLOY)
        self.assertEqual(job['with'], {'environment': 'production', 'sha': '${{ inputs.sha }}', 'version': '${{ inputs.version }}'})
        self.assertNotIn('if', job)

    def test_every_call_of_the_deploy_is_by_ci_for_pre_prod_or_by_the_release(self):
        calls = [(name, job['with']['environment']) for name in ALL for job in jobs(name).values() if job.get('uses') == DEPLOY]
        self.assertEqual(calls, [('ci.yml', 'preprod'), ('release.yml', 'production')])
        # The only job that deploys is the deploy's one job, which takes its environment from
        # the input the Guard checks. One other job names an environment: the release's tag
        # job, `production`, for the deploy token it reads Cloudflare with (TheTag). No job
        # but the deploy's can name `preprod`, whose deployment records the gate reads.
        environments = {name: [job['environment'] for job in jobs(name).values() if 'environment' in job] for name in ALL}
        self.assertEqual(environments, {'ci.yml': [], 'deploy.yml': ['${{ inputs.environment }}'], 'release.yml': ['production']})

    def test_a_manual_run_of_the_deploy_offers_pre_prod_only(self):
        self.assertEqual(set(triggers('deploy.yml')), {'workflow_dispatch', 'workflow_call'})
        offered = triggers('deploy.yml')['workflow_dispatch']['inputs']
        self.assertEqual(offered['environment']['type'], 'choice')
        self.assertEqual(offered['environment']['options'], ['preprod'])
        self.assertEqual(set(offered), {'environment', 'refresh'})
        self.assertIs(offered['refresh']['default'], False)

    def test_nothing_starts_by_itself_on_a_clock(self):
        for name in ALL:
            self.assertNotIn('schedule', triggers(name), name)

    def test_each_environment_has_its_own_queue_and_a_deploy_is_never_cancelled_halfway(self):
        self.assertEqual(jobs('deploy.yml')['deploy']['concurrency'], {'group': 'deploy-${{ inputs.environment }}', 'cancel-in-progress': False})
        self.assertEqual(workflow('ci.yml')['concurrency'], {'group': '${{ github.workflow }}-${{ github.event_name }}-${{ github.ref }}',
                                                              'cancel-in-progress': "${{ github.event_name == 'pull_request' }}"})

    def test_every_job_that_reaches_the_gate_may_read_the_deployment_records(self):
        reads = {'contents': 'read', 'deployments': 'read'}
        self.assertEqual(jobs('deploy.yml')['deploy']['permissions'], reads)
        self.assertEqual(jobs('ci.yml')['deploy-preprod']['permissions'], reads)
        self.assertEqual(jobs('release.yml')['production']['permissions'], reads)
        for name in ALL:
            self.assertEqual(workflow(name)['permissions'], {'contents': 'read'})

    def test_the_tag_job_is_the_only_job_whose_token_may_write_and_it_may_write_contents_only(self):
        may = {(name, job_name): job['permissions'] for name in ALL for job_name, job in jobs(name).items() if 'permissions' in job}
        writers = {key: value for key, value in may.items() if 'write' in value.values()}
        self.assertEqual(writers, {('release.yml', 'tag'): {'contents': 'write'}})
        # A job with no `permissions` of its own takes the workflow's, which is read-only (above).
        self.assertEqual([(name, job_name) for name in ALL for job_name, job in jobs(name).items() if 'permissions' not in job], [('ci.yml', 'test')])


class TheGuard(unittest.TestCase):
    def assertRefused(self, said, **env):
        code, out = guard(**env)
        self.assertEqual(code, 1, out)
        self.assertIn('::error title=Not deployed::', out)
        self.assertIn(said, out)

    def test_it_is_the_first_step_and_sees_the_event_that_started_the_run(self):
        step = deploy_steps()[0]
        self.assertEqual(step['env']['EVENT'], '${{ github.event_name }}')
        self.assertEqual(step['env']['VERSION'], '${{ inputs.version }}')
        for name in TOKEN_SECRETS:
            self.assertEqual(step['env'][name], f"${{{{ inputs.environment == 'preprod' && secrets.{name} || '' }}}}")

    def test_a_merge_may_deploy_its_own_commit_to_pre_prod(self):
        self.assertEqual(guard(), (0, ''))
        self.assertEqual(guard(EVENT='workflow_dispatch'), (0, ''))

    def test_a_merge_can_never_reach_the_live_workers_or_the_live_database(self):
        for event in ('push', 'pull_request', 'schedule', 'workflow_call', ''):
            self.assertRefused('change only in a release a person starts by hand', ENVIRONMENT='production', EVENT=event)

    def test_a_release_started_by_hand_with_a_version_may_go_on_to_the_gate(self):
        release = {'ENVIRONMENT': 'production', 'EVENT': 'workflow_dispatch', 'VERSION': A_VERSION}
        self.assertEqual(guard(**release, CF_ACCESS_CLIENT_ID='', CF_ACCESS_CLIENT_SECRET=''), (0, ''))
        # An older commit of main: the gate, not the Guard, decides whether pre-prod runs it.
        self.assertEqual(guard(**release, SHA=ANOTHER_SHA)[0], 0)
        # Whether the text is a version, and the one pre-prod recorded, is the gate's to say too.
        self.assertEqual(guard(**{**release, 'VERSION': '1.0'})[0], 0)

    def test_a_release_with_no_version_is_refused_before_the_gate(self):
        # Asked with none, the gate passes for as long as live's record holds no version: the
        # case at the first versioned release. So the refusal is here, in the step before it.
        self.assertRefused('A release names its version, as vX.Y.Z', ENVIRONMENT='production', EVENT='workflow_dispatch')
        self.assertRefused('None was given.', ENVIRONMENT='production', EVENT='workflow_dispatch', VERSION='')
        self.assertLess(index_of(named('Guard')), index_of(lambda s: tool_action(s) == 'release-gate'))

    def test_a_pre_prod_deploy_has_no_version_and_needs_none(self):
        self.assertEqual(guard(VERSION=''), (0, ''))
        self.assertEqual(jobs('ci.yml')['deploy-preprod']['with'], {'environment': 'preprod', 'sha': '${{ github.sha }}'})
        self.assertEqual(triggers('deploy.yml')['workflow_call']['inputs']['version'], {
            'description': "For production: the release's version, as vX.Y.Z, the one pre-prod's release record holds this commit under",
            'type': 'string', 'required': False, 'default': ''})
        self.assertNotIn('version', triggers('deploy.yml')['workflow_dispatch']['inputs'])  # a manual run offers pre-prod only

    def test_no_other_environment(self):
        for environment in ('', 'staging', 'Production', 'preprod production'):
            self.assertRefused('environment must be preprod or production', ENVIRONMENT=environment, EVENT='workflow_dispatch')

    def test_main_only(self):
        for ref in ('refs/heads/feature', 'refs/pull/7/merge', 'refs/tags/v1'):
            self.assertRefused('Deploys run from main only', GITHUB_REF=ref)
            self.assertRefused('Deploys run from main only', GITHUB_REF=ref, ENVIRONMENT='production', EVENT='workflow_dispatch')

    def test_a_full_sha_and_for_pre_prod_only_the_runs_own_commit(self):
        for sha in ('', 'main', A_SHA[:7], A_SHA.upper(), A_SHA + '0'):
            self.assertRefused('is not a full 40-character commit sha', SHA=sha)
        self.assertRefused('Pre-prod takes only the commit this run was started on', SHA=ANOTHER_SHA)

    def test_both_deploy_secrets(self):
        for missing in ('CLOUDFLARE_API_TOKEN', 'CLOUDFLARE_ACCOUNT_ID'):
            self.assertRefused('must both be set in the preprod environment', **{missing: ''})
            self.assertRefused('must both be set in the production environment', ENVIRONMENT='production', EVENT='workflow_dispatch',
                               VERSION=A_VERSION, **{missing: ''})

    def test_pre_prod_needs_the_service_token_or_its_pages_could_not_be_checked(self):
        for missing in TOKEN_SECRETS:
            self.assertRefused('without the service token this run could not check the pages it deploys', **{missing: ''})


class TheDatabases(unittest.TestCase):
    """quiz-app is the live database; quiz-app-preprod is its twin."""

    def writers(self):
        return [step for step in deploy_steps() if tool_action(step) in ('seed', 'migrate')]

    def test_the_twin_is_another_database_than_the_live_one(self):
        config = jsonc('backend/wrangler.jsonc')
        live, twin = config['d1_databases'], config['env']['preprod']['d1_databases']
        self.assertEqual({d['database_name'] for d in live}, {'quiz-app'})
        self.assertEqual({d['database_name'] for d in twin}, {'quiz-app-preprod'})
        self.assertEqual([d['binding'] for d in twin], [d['binding'] for d in live])
        (live_id,), (twin_id,) = {d['database_id'] for d in live}, {d['database_id'] for d in twin}
        for database_id in (live_id, twin_id):  # a real id, not the marker the deploy refuses
            self.assertRegex(database_id, r'^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$')
        self.assertNotEqual(live_id, twin_id)

    def test_no_step_runs_a_d1_command_of_its_own(self):
        for name in ALL:
            for job in jobs(name).values():
                for step in job.get('steps', []):
                    self.assertFalse(names(step, 'd1'), f'{name}: {step.get("name")}')

    def test_the_steps_that_write_a_database_are_the_tools_seed_and_migrate(self):
        self.assertEqual([step['name'] for step in self.writers()], [SEED_NAME, MIGRATE_NAMES['preprod'], MIGRATE_NAMES['production']])
        for name in ('ci.yml', 'release.yml'):
            for item in every_job_and_step(name):
                self.assertNotIn(tool_action(item), ('seed', 'migrate'), name)

    def test_the_copy_of_the_live_database_is_made_on_request_only_and_only_into_pre_prod(self):
        (seed,) = tool_steps('seed')  # the action takes no environment: it writes only the twin
        self.assertEqual(seed['if'], f'{PREPROD_ONLY} && inputs.refresh')
        self.assertNotIn('env', seed['with'])
        self.assertEqual(set(triggers('deploy.yml')['workflow_call']['inputs']), {'environment', 'sha', 'version'})  # so no called deploy can ask for it

    def test_each_migrate_step_has_its_environment_written_out(self):
        preprod, production = tool_steps('migrate')
        self.assertEqual((preprod['if'], preprod['with']['env']), (PREPROD_ONLY, 'preprod'))
        self.assertEqual((production['if'], production['with']['env']), (f"{PRODUCTION_ONLY} && github.event_name == 'workflow_dispatch'", 'production'))
        for step in self.writers():  # and no step is handed its database by an input or a variable
            self.assertNotIn('$', step['with'].get('env', ''), step['name'])
            self.assertNotIn('wrangler', step['with'])
            self.assertNotIn('clone', step['with'])

    def test_the_live_database_is_written_by_one_step_and_only_in_a_release(self):
        live_writers = [step for step in self.writers() if PREPROD_ONLY not in step['if']]
        self.assertEqual([step['name'] for step in live_writers], [MIGRATE_NAMES['production']])
        self.assertEqual(live_writers[0]['with'], {'env': 'production', **DEPLOY_TOKEN})
        # ... which the Guard lets no merge reach (TheGuard), and which comes after the release gate:
        self.assertLess(index_of(lambda s: tool_action(s) == 'release-gate'), index_of(named('live database (production)')))

    def test_the_workers_must_be_reported_before_anything_is_copied_or_migrated(self):
        (guard_step,) = tool_steps('check-workers')
        self.assertNotIn('if', guard_step)  # in every deploy, of either environment
        self.assertEqual(guard_step['with'], {'env': '${{ env.ENVIRONMENT }}', **DEPLOY_TOKEN})
        at = deploy_steps().index(guard_step)
        for step in self.writers():
            self.assertLess(at, deploy_steps().index(step), step['name'])
        self.assertLess(at, index_of(named('Deploy the API Worker')))

    def test_migrations_and_the_copy_come_before_the_workers_that_need_them(self):
        order = [index_of(named(n)) for n in ('copy of the live one', 'pre-prod database (preprod)', 'live database (production)', 'Deploy the API Worker')]
        self.assertEqual(order, sorted(order))

    def test_the_two_checks_the_old_deploy_made_of_the_database_are_still_made_before_it_is_touched(self):
        ids, token = index_of(named('D1 database ids are set')), index_of(named('token can reach D1'))
        first_writer = min(deploy_steps().index(step) for step in self.writers())
        self.assertLess(ids, first_writer)
        self.assertLess(token, first_writer)
        for at in (ids, token):
            self.assertNotIn('if', deploy_steps()[at])


class TheCopy(unittest.TestCase):
    """A pre-prod copy of the live database holds nobody's stored email address but the owner's (test_preprod_copy.py)."""

    def test_the_owners_address_is_handed_to_the_two_steps_that_may_copy_and_to_nothing_else(self):
        holders = []
        for name in ALL:
            self.assertNotIn(OWNER_SECRET, str(workflow(name).get('env', {})), name)
            for job_name, job in jobs(name).items():
                self.assertNotIn(OWNER_SECRET, str({key: value for key, value in job.items() if key != 'steps'}), f'{name}: {job_name}')
                holders += [(name, step) for step in job.get('steps', []) if any(OWNER_SECRET in text for text in strings(step))]
        self.assertEqual([(name, step['name']) for name, step in holders], [('deploy.yml', SEED_NAME), ('deploy.yml', MIGRATE_NAMES['preprod'])])
        for _, step in holders:
            # As the action's own input, which reaches the tool as an environment variable; never on a command line.
            self.assertEqual({key: value for key, value in step['with'].items() if OWNER_SECRET in value}, OWNER_INPUT)
            self.assertNotIn('run', step)
            self.assertNotIn('env', step)
            self.assertIn(PREPROD_ONLY, step['if'])

    def test_the_live_migration_is_not_given_it(self):
        _, production = tool_steps('migrate')
        self.assertNotIn('preprod-owner-email', production['with'])

    def test_check_env_reads_the_declaration_in_every_run_of_the_tests_and_before_every_deploy(self):
        (in_ci,) = [step for step in jobs('ci.yml')['test']['steps'] if tool_action(step) == 'check-env']
        self.assertEqual(in_ci['with'].get('clone', '.'), '.')
        before = index_of(lambda step: tool_action(step) == 'check-env')
        self.assertNotIn('if', deploy_steps()[before])
        for step in tool_steps('seed') + tool_steps('migrate'):
            self.assertLess(before, deploy_steps().index(step))

    def test_the_files_the_tool_reads_for_a_copy_are_where_it_looks_for_them(self):
        for name in ('contact-columns.json', 'after-seed.sql', 'secrets.json'):
            self.assertTrue((REPO / 'preprod' / name).is_file(), name)
        self.assertEqual(jsonc('preprod/secrets.json'), {'backend/wrangler.jsonc': {'KEY_ENCRYPTION_KEY': 'generate', 'ADMIN_EMAILS': 'allowed-emails'}})


class NoMailFromPreProd(unittest.TestCase):
    """What the workflows and the config say; what the Worker does with it is backend/test/test_preprod_mail.py."""

    def test_check_env_is_told_the_one_cron_and_the_one_undeliverable_address_and_nothing_wider(self):
        for step in [s for s in jobs('ci.yml')['test']['steps'] if tool_action(s) == 'check-env'] + tool_steps('check-env'):
            self.assertEqual({key: step['with'][key] for key in PREPROD_MAY}, PREPROD_MAY, step['name'])
        self.assertTrue(PREPROD_MAY['allowed-destination'].endswith('@preprod.invalid'))

    def test_the_config_says_what_check_env_is_told(self):
        preprod = jsonc('backend/wrangler.jsonc')['env']['preprod']
        self.assertEqual(preprod['triggers']['crons'], [PREPROD_MAY['allow-cron']])
        (binding,) = preprod['send_email']
        self.assertEqual(binding['allowed_destination_addresses'], [PREPROD_MAY['allowed-destination']])
        self.assertNotIn('destination_address', binding)
        self.assertEqual(preprod['vars']['OUTBOUND_MAIL'], 'off')
        self.assertNotIn('send_email', jsonc('frontend/wrangler.jsonc')['env']['preprod'])

    def test_no_workflow_sets_or_overrides_a_var_or_a_secret_of_a_worker(self):
        # A deploy with --var or --define, or a `wrangler secret`, could turn mail on around the committed config.
        for name in ALL:
            for item in every_job_and_step(name):
                for word in ('--var', '--define', 'secret', 'OUTBOUND_MAIL'):
                    self.assertFalse(names(item, word), f'{name}: {item.get("name")}: {word}')
                self.assertNotIn('OUTBOUND_MAIL', str(item.get('env', {})) + str(item.get('with', {})), name)

    def test_no_workflow_step_sends_a_message_anywhere(self):
        # The one program that makes a request of its own is curl, to Cloudflare's API, to ask whether the token reaches D1.
        callers = [(name, item['name']) for name in ALL for item in every_job_and_step(name)
                   if any(command[0] in ('curl', 'wget', 'mail', 'sendmail') for command in commands(item) if command)]
        self.assertEqual(callers, [('deploy.yml', 'Check the token can reach D1')])
        (step,) = [s for s in deploy_steps() if s.get('name') == 'Check the token can reach D1']
        self.assertEqual(re.findall(r'https?://[^\s"\']+', step['run']), ['https://api.cloudflare.com/client/v4/accounts/$CLOUDFLARE_ACCOUNT_ID/d1/database?per_page=1'])


class TheTag(unittest.TestCase):
    """release.yml's second job: the tag vX.Y.Z at the released commit, after a deploy that succeeded."""

    def job(self):
        return jobs('release.yml')['tag']

    def test_it_runs_only_after_the_deploy_job_succeeded(self):
        self.assertEqual(self.job()['needs'], 'production')
        # No `if`: a job that needs another runs only when that one succeeded. An `if` with
        # always() or failure() would tag a release that did not happen.
        self.assertNotIn('if', self.job())
        for step in self.job()['steps']:
            self.assertNotIn('if', step)
            self.assertNotIn('continue-on-error', step)
        self.assertNotIn('continue-on-error', self.job())

    def test_it_is_three_steps_and_runs_no_file_of_the_commit(self):
        checkout, node, tag = self.job()['steps']
        self.assertEqual(checkout['uses'].split('@')[0], 'actions/checkout')
        # the released commit, with main and the tags the step compares it with
        self.assertEqual(checkout['with'], {'ref': '${{ inputs.sha }}', 'fetch-depth': 0})
        self.assertEqual(node['uses'].split('@')[0], 'actions/setup-node')
        self.assertEqual(tool_action(tag), 'release-tag')
        self.assertEqual(tag['with'], {'sha': '${{ inputs.sha }}', 'version': '${{ inputs.version }}', **DEPLOY_TOKEN})
        for step in self.job()['steps']:
            self.assertNotIn('run', step)

    def test_it_reads_cloudflare_with_the_live_environments_deploy_token(self):
        self.assertEqual(self.job()['environment'], 'production')
        self.assertEqual(self.job()['runs-on'], 'ubuntu-latest')
        self.assertNotIn('env', self.job())

    def test_no_other_step_of_any_workflow_can_push(self):
        for name in ALL:
            for job_name, job in jobs(name).items():
                for step in job.get('steps', []):
                    for command in commands(step):
                        self.assertFalse(command[:1] == ['git'] and ('push' in command or 'tag' in command), f'{name}: {step.get("name")}')
                    if (name, job_name) != ('release.yml', 'tag'):
                        self.assertNotEqual(tool_action(step), 'release-tag', f'{name}: {job_name}')


class TheDeploy(unittest.TestCase):
    def test_the_gate_sits_in_the_job_that_deploys_before_any_step_that_runs_a_file_of_the_commit(self):
        gate = index_of(lambda s: tool_action(s) == 'release-gate')
        before = deploy_steps()[:gate]
        self.assertEqual([s.get('name') or s['uses'].split('@')[0] for s in before], ['Guard', 'actions/checkout'])
        self.assertEqual(deploy_steps()[gate]['if'], PRODUCTION_ONLY)
        self.assertEqual(deploy_steps()[gate]['with'], {'sha': '${{ env.SHA }}', 'version': '${{ inputs.version }}', **DEPLOY_TOKEN})
        self.assertEqual(before[1]['with'], {'ref': '${{ env.SHA }}'})

    def test_the_version_reaches_a_program_only_as_an_input_or_an_environment_variable(self):
        # Never as text in a script: what a person typed into the release form is not shell.
        holders = []
        for name in ALL:
            for job_name, job in jobs(name).items():
                for step in job.get('steps', []):
                    self.assertNotIn('inputs.version', step.get('run', ''), f'{name}: {step.get("name")}')
                    holders += [(name, step.get('name')) for where in ('with', 'env') if 'inputs.version' in str(step.get(where, {}))]
        self.assertEqual(holders, [('deploy.yml', 'Guard'), ('deploy.yml', 'Release gate (production)'),
                                   ('release.yml', 'Tag the released commit with its version')])

    def test_it_checks_builds_migrates_deploys_confirms_and_then_smoke_checks_in_that_order(self):
        order = [index_of(p) for p in (
            named('Guard'), lambda s: s.get('uses', '').startswith('actions/checkout'), lambda s: tool_action(s) == 'release-gate',
            lambda s: tool_action(s) == 'check-env', named('sign-in app (preprod)'), named("by this repo's own rules"),
            named('D1 database ids are set'), named('token can reach D1'),
            named('static export build'), named('Backend — install and bundle'), lambda s: tool_action(s) == 'check-workers',
            named('copy of the live one'), named('pre-prod database (preprod)'),
            named('live database (production)'), named('Deploy the API Worker'), named('Deploy the frontend Worker'),
            lambda s: tool_action(s) == 'verify-deploy', named('Smoke-check'), named('did not check'))]
        self.assertEqual(order, sorted(order))
        self.assertEqual(len(deploy_steps()), len(order) + 2)  # and the two that set up Node and uv

    def test_both_workers_are_deployed_to_the_environment_asked_for_tagged_with_the_commit(self):
        api, frontend = deploy_steps()[index_of(named('Deploy the API Worker'))], deploy_steps()[index_of(named('Deploy the frontend Worker'))]
        self.assertEqual((api['working-directory'], frontend['working-directory']), ('backend', 'frontend'))
        for step, command in ((api, 'uv run pywrangler deploy'), (frontend, 'npx wrangler deploy')):
            self.assertEqual(step['env'], {'WRANGLER_ENV': WRANGLER_ENV})
            lines = [line for line in step['run'].splitlines() if not line.lstrip().startswith('#')]
            self.assertEqual(lines, [f'{command} $WRANGLER_ENV --tag "$SHA" --message "$SHA"'])
            self.assertNotIn('if', step)
        deploys = [s['name'] for s in deploy_steps() for command in commands(s) if 'deploy' in command and '--dry-run' not in command]
        self.assertEqual(deploys, ['Deploy the API Worker', 'Deploy the frontend Worker'])

    def test_cloudflare_is_asked_which_commit_both_workers_run_in_every_deploy(self):
        (verify,) = tool_steps('verify-deploy')
        self.assertNotIn('if', verify)
        self.assertEqual((verify['with']['env'], verify['with']['sha']), ('${{ env.ENVIRONMENT }}', '${{ env.SHA }}'))
        self.assertNotIn('wrangler', verify['with'])  # default: every tracked wrangler.jsonc, so both Workers
        self.assertNotIn('wrangler', tool_steps('release-gate')[0]['with'])

    def test_the_sign_in_layout_is_checked_before_anything_is_built_or_changed(self):
        (preprod,) = tool_steps('check-access')
        self.assertEqual(preprod['if'], PREPROD_ONLY)
        self.assertEqual(preprod['with'], {'env': 'preprod', 'domain': '${{ env.DOMAIN }}', **DEPLOY_TOKEN})
        (own,) = running(OWN_ACCESS_CHECK)
        # Both come before anything is built, copied, migrated or deployed.
        first_change = index_of(named('static export build'))
        for step in (preprod, own):
            self.assertLess(deploy_steps().index(step), first_change)

    def test_a_release_is_refused_by_this_repos_own_rules_on_the_live_host(self):
        (own,) = running(OWN_ACCESS_CHECK)
        self.assertEqual(own['if'], PRODUCTION_ONLY)
        self.assertNotIn('continue-on-error', own)
        self.assertNotIn('env', own)  # the deploy token reaches it from the job's environment, as it always has
        self.assertEqual(jobs('deploy.yml')['deploy']['env']['DOMAIN'], access_check.HOST)

    def test_every_deploy_of_either_environment_passes_a_sign_in_check(self):
        # One of the two conditions holds whatever the environment is: the Guard admits no third.
        conditions = {step['if'] for step in tool_steps('check-access') + running(OWN_ACCESS_CHECK)}
        self.assertEqual(conditions, {PREPROD_ONLY, PRODUCTION_ONLY})

    def test_the_smoke_check_runs_on_the_pre_prod_host_only_with_the_token_and_ends_the_pre_prod_job(self):
        at = index_of(named('Smoke-check'))
        step = deploy_steps()[at]
        self.assertEqual(step['if'], PREPROD_ONLY)
        self.assertEqual(step['run'], 'python3 .github/scripts/smoke.py "https://preprod.$DOMAIN"')
        for name in TOKEN_SECRETS:
            self.assertEqual(step['env'][name], f"${{{{ inputs.environment == 'preprod' && secrets.{name} || '' }}}}")
        for later in deploy_steps()[at + 1:]:
            self.assertEqual(later['if'], PRODUCTION_ONLY, later['name'])
        for item in every_job_and_step('deploy.yml'):
            self.assertNotIn('continue-on-error', item, item.get('name'))

    def test_the_service_token_is_handed_to_the_guard_and_the_smoke_check_and_to_nothing_else(self):
        holders = [step['name'] for step in deploy_steps() if any(name in str(step.get('env', {})) + str(step.get('with', {})) for name in TOKEN_SECRETS)]
        self.assertEqual(holders, ['Guard', 'Smoke-check the deployment on the pre-prod host (preprod)'])
        self.assertNotIn('CF_ACCESS', str(jobs('deploy.yml')['deploy']['env']))

    def test_a_release_requests_nothing_from_the_live_host_and_says_so(self):
        step = deploy_steps()[index_of(named('did not check'))]
        self.assertEqual(step['if'], PRODUCTION_ONLY)
        with tempfile.TemporaryDirectory() as scratch:
            # The step's whole PATH: any other program is not found, which fails the step.
            bin_, calls, summary = Path(scratch, 'bin'), Path(scratch, 'calls'), Path(scratch, 'summary')
            bin_.mkdir()
            calls.touch()
            for program in ('curl', 'wget', 'python3'):
                (bin_ / program).write_text(f'#!/bin/sh\necho "{program} $*" >> "{calls}"\n', encoding='utf-8')
                (bin_ / program).chmod(0o755)
            done = run_script(step, {'PATH': str(bin_), 'SHA': A_SHA, 'DOMAIN': access_check.HOST, 'GITHUB_STEP_SUMMARY': str(summary)})
            self.assertEqual((done.returncode, done.stdout + done.stderr), (0, ''))
            self.assertEqual(calls.read_text(encoding='utf-8'), '')
            said = summary.read_text(encoding='utf-8')
        self.assertIn(f'are running `{A_SHA}`', said)
        self.assertIn(f'Not checked by this run: any page or API answer on https://{access_check.HOST}/quiz.', said)
        self.assertIn('docs/deploy.md, section F', said)


if __name__ == '__main__':
    unittest.main()
