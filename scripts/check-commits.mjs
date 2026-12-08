#!/usr/bin/env node
/**
 * Enforce Conventional Commits, the shared scope list, and lowercase functional
 * branch names without a codex/ prefix.
 *
 * Modes:
 *   --message-file <path>  Validate the first line of a commit message file.
 *   --branch <name>        Validate a feature branch name.
 *   --range <git range>    Validate non-merge commit subjects in a range.
 *
 * Merge commits are exempt because GitHub and explicit merges write them
 * without a conventional type.
 */
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';

const TYPES = new Set([
  'feat', 'fix', 'docs', 'style', 'refactor', 'perf', 'test', 'build', 'ci', 'chore', 'revert',
]);
const SCOPES = new Set([
  'android', 'api', 'appearance', 'auth', 'backends', 'ci', 'commits', 'db', 'deploy', 'desktop', 'docs',
  'evaluation', 'experiments', 'miniapp', 'mobile', 'native', 'notifications', 'pipeline', 'plans',
  'release', 'report', 'schemas', 'scripts', 'security', 'site', 'tokens', 'test', 'uploader',
  'viewer', 'web', 'workbench', 'worker',
]);
const SUBJECT = /^(?<type>[a-z]+)(?:\((?<scope>[a-z0-9-]+)\))?!?: (?<description>.+)$/;
const BRANCH = /^(?!codex(?:\/|$))[a-z0-9][a-z0-9._-]*(?:\/[a-z0-9][a-z0-9._-]*)*$/;
const TYPE_LIST = [...TYPES].join(', ');
const SCOPE_LIST = [...SCOPES].sort().join(', ');

function option(name) {
  const index = process.argv.indexOf(name);
  return index > 0 ? process.argv[index + 1] : undefined;
}

function fail(lines) {
  for (const line of lines) console.error(line);
  process.exit(1);
}

function validateSubject(subject, source) {
  if (subject.startsWith('Merge ')) return;
  const match = SUBJECT.exec(subject);
  if (!match) {
    fail([
      `${source}: commit subject must match "<type>(<scope>)?: <subject>"`,
      `types: ${TYPE_LIST}`,
      `got: ${subject}`,
    ]);
  }
  if (!TYPES.has(match.groups.type)) {
    fail([`${source}: unknown commit type "${match.groups.type}"`, `types: ${TYPE_LIST}`, `got: ${subject}`]);
  }
  if (match.groups.scope && !SCOPES.has(match.groups.scope)) {
    fail([
      `${source}: unknown commit scope "${match.groups.scope}"`,
      `scopes: ${SCOPE_LIST}`,
      `got: ${subject}`,
    ]);
  }
}

const messageFile = option('--message-file');
const branch = option('--branch');
const range = option('--range');

if (messageFile) {
  const subject = readFileSync(messageFile, 'utf8').split(/\r?\n/, 1)[0].trim();
  if (!subject) fail([`${messageFile}: commit message is empty`]);
  validateSubject(subject, messageFile);
  console.log(`Commit subject looks conventional: ${subject}`);
} else if (branch) {
  if (!BRANCH.test(branch)) {
    fail([
      `branch "${branch}" must be a lowercase functional name without a codex/ prefix`,
      'example: ui-fix-display',
      'example: worker-parallel',
      'example: docs/acceptance',
    ]);
  }
  console.log(`Branch name looks valid: ${branch}`);
} else if (range) {
  let log;
  try {
    log = execFileSync('git', ['log', '--no-merges', '--format=%s', range], { encoding: 'utf8' });
  } catch (error) {
    fail([`Could not read commit range "${range}": ${error.message}`]);
  }
  const subjects = log.split(/\r?\n/).filter((subject) => subject.trim());
  if (!subjects.length) fail([`Commit range "${range}" contains no commits`]);
  for (const subject of subjects) validateSubject(subject, range);
  console.log(`Commit subjects look conventional: ${range}`);
} else {
  fail([
    'Usage: node scripts/check-commits.mjs --message-file <path>',
    '       node scripts/check-commits.mjs --branch <name>',
    '       node scripts/check-commits.mjs --range <git range>',
  ]);
}
