"""Local packaging, immutable publication and workflow admission contracts."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import tarfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
PROFILE = json.loads((ROOT / 'tools/toolchain/profile.json').read_text())
SHELL = os.environ.get('TOOLCHAIN_TEST_SHELL', 'bash')


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.artifacts = self.directory / 'artifacts'
        self.artifacts.mkdir()
        self.existing = self.directory / 'existing'
        self.existing.mkdir()
        self.bin = self.directory / 'bin'
        self.bin.mkdir()
        gh = self.bin / 'gh'
        gh.write_text('''#!/bin/bash
set -eu
if [[ "$1" == api ]]; then printf '%s\\n' "$API_RUN"; exit 0; fi
if [[ "$1 $2" == "release view" ]]; then exit "$EXISTS_STATUS"; fi
if [[ "$1 $2" == "release download" ]]; then
  while [[ $# -gt 0 ]]; do
    if [[ "$1" == --dir ]]; then cp "$EXISTING"/* "$2"; exit 0; fi
    shift
  done
  exit 1
fi
if [[ "$1 $2" == "release create" ]]; then printf '%s\\n' "$@" > "$CREATED"; exit 0; fi
exit 99
''')
        gh.chmod(0o755)
        self.env = dict(os.environ, PATH=str(self.bin) + ':' + os.environ['PATH'],
                        EXISTS_STATUS='1', EXISTING=str(self.existing),
                        CREATED=str(self.directory / 'created'), GITHUB_SHA='a' * 40)
        self.tag = 'gerbil-v0.19-local-contract'
        archive = self.artifacts / (self.tag + '.tar.gz')
        archive.write_bytes(b'contract archive')
        sha = hashlib.sha256(archive.read_bytes()).hexdigest()
        self.receipt = dict(identity='exact-source-compiler-patchset', releaseTag=self.tag,
                            archiveSha256=sha)
        self.write_receipt(self.artifacts)
        (self.artifacts / (self.tag + '.tar.gz.sha256')).write_text(sha + '  ' + archive.name + '\n')

    def write_receipt(self, directory):
        (directory / (self.tag + '.json')).write_text(json.dumps(self.receipt))

    def publish(self):
        return subprocess.run([SHELL, str(ROOT / 'tools/release/publish_toolchain.sh'),
                               str(self.artifacts)], env=self.env, text=True, capture_output=True)

    def test_new_release(self):
        self.env['RELEASE_COMMIT'] = 'b' * 40
        result = self.publish()
        self.assertEqual(result.returncode, 0, result.stderr)
        arguments = (self.directory / 'created').read_text().splitlines()
        self.assertEqual(arguments[arguments.index('--target') + 1], 'b' * 40)

    def prepare_existing(self):
        self.env['EXISTS_STATUS'] = '0'
        self.write_receipt(self.existing)
        checksum = self.tag + '.tar.gz.sha256'
        (self.existing / checksum).write_bytes((self.artifacts / checksum).read_bytes())

    def test_existing_release_is_verified_not_overwritten(self):
        self.prepare_existing()
        result = self.publish()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('IMMUTABLE-RELEASE-REUSED', result.stdout)
        self.assertFalse((self.directory / 'created').exists())

    def test_wrong_existing_identity_is_denied(self):
        self.prepare_existing()
        self.receipt['identity'] = 'wrong'
        self.write_receipt(self.existing)
        self.assertNotEqual(self.publish().returncode, 0)
        self.assertFalse((self.directory / 'created').exists())

    def test_wrong_existing_checksum_is_denied(self):
        self.prepare_existing()
        (self.existing / (self.tag + '.tar.gz.sha256')).write_text('0' * 64 + '  ' + self.tag + '.tar.gz\n')
        self.assertNotEqual(self.publish().returncode, 0)
        self.assertFalse((self.directory / 'created').exists())

    def test_tampered_archive_is_denied_before_network(self):
        (self.artifacts / (self.tag + '.tar.gz')).write_bytes(b'tampered')
        self.assertNotEqual(self.publish().returncode, 0)
        self.assertFalse((self.directory / 'created').exists())

    def test_receipt_checksum_mismatch_is_denied(self):
        self.receipt['archiveSha256'] = '0' * 64
        self.write_receipt(self.artifacts)
        self.assertNotEqual(self.publish().returncode, 0)

    def test_multiple_archives_are_denied(self):
        (self.artifacts / 'extra.tar.gz').write_bytes(b'extra')
        self.assertNotEqual(self.publish().returncode, 0)

    def test_workflow_is_exact_head_dual_platform_distribution(self):
        self.assertFalse((ROOT / '.github/workflows/publish-v19.yml').exists())
        workflow = (ROOT / '.github/workflows/release.yml').read_text()
        sync_workflow = (ROOT / '.github/workflows/sync-upstream.yml').read_text()
        ci = (ROOT / '.github/workflows/ci.yml').read_text()
        # Upstream sync runs on schedule/dispatch and opens a PR; never pushes to main.
        self.assertIn('schedule:', sync_workflow)
        self.assertIn('tools/release/sync_upstream_profile.py', sync_workflow)
        self.assertIn('gh pr create --base main', sync_workflow)
        self.assertNotIn('push origin HEAD:main', sync_workflow)
        self.assertNotIn('push origin main', sync_workflow)
        # Release workflow is strictly CI-gated (no schedule, no direct push to main, no rebuild bypass).
        self.assertNotIn('schedule:', workflow)
        self.assertNotIn('push origin HEAD:main', workflow)
        self.assertNotIn('push origin main', workflow)
        self.assertNotIn('build_source_toolchain.sh', workflow)
        self.assertIn('workflow_run:', workflow)
        self.assertIn("github.event.workflow_run.conclusion == 'success'", workflow)
        self.assertIn("github.event.workflow_run.event == 'push'", workflow)
        self.assertIn('github.event.workflow_run.head_repository.full_name == github.repository', workflow)
        self.assertIn('.head_sha == $sha and .head_branch == "main"', (ROOT / 'tools/release/plan_publish.sh').read_text())
        for platform in ('linux-x86_64', 'darwin-aarch64'):
            self.assertIn(platform, workflow)
        self.assertIn('run-id: ${{ needs.plan.outputs.source_run }}', workflow)
        self.assertIn('name: v19-source-${{ runner.os }}', ci)
        self.assertIn('submodules: true', ci)
        self.assertIn('name: v19-source-${{ matrix.os }}', workflow)
        self.assertIn('RELEASE_COMMIT: ${{ needs.plan.outputs.commit }}', workflow)
        self.assertIn('gh pr create -R "$tap_repo" --base main', workflow)
        self.assertNotIn('./configure', workflow)

    def plan(self, **overrides):
        commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
        admitted = dict(head_sha=commit, head_branch='main', conclusion='success', name='CI', event='push')
        env = dict(self.env, GITHUB_OUTPUT=str(self.directory / 'outputs'),
                   GITHUB_REPOSITORY='tao3k/gerbil-bazel', SOURCE_RUN='123',
                   API_RUN=json.dumps(admitted), UPSTREAM_REF='')
        env.update(overrides)
        return subprocess.run([SHELL, str(ROOT / 'tools/release/plan_publish.sh')],
                              cwd=ROOT, env=env, text=True, capture_output=True)

    def test_plan_defaults_to_both_platforms_with_verified_ci_run(self):
        result = self.plan()
        self.assertEqual(result.returncode, 0, result.stderr)
        values = dict(line.split('=', 1) for line in (self.directory / 'outputs').read_text().splitlines())
        self.assertEqual([row['platform'] for row in json.loads(values['matrix'])['include']],
                         ['linux-x86_64', 'darwin-aarch64'])

    def test_plan_denies_missing_ci_run_or_wrong_platform_or_revision(self):
        self.assertNotEqual(self.plan(SOURCE_RUN='').returncode, 0)
        self.assertNotEqual(self.plan(PLATFORM='unknown').returncode, 0)
        self.assertNotEqual(self.plan(UPSTREAM_REF='wrong').returncode, 0)

    def test_distribution_requires_exact_successful_main_push(self):
        commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
        admitted = dict(head_sha=commit, head_branch='main', conclusion='success', name='CI', event='push')
        env = dict(self.env, GITHUB_OUTPUT=str(self.directory / 'outputs'),
                   GITHUB_REPOSITORY='tao3k/gerbil-bazel', SOURCE_RUN='123', UPSTREAM_REF='')
        for changes in ({}, {'head_sha':'0' * 40}, {'head_branch':'feature'},
                        {'conclusion':'failure'}, {'name':'Other'}, {'event':'pull_request'}):
            env['API_RUN'] = json.dumps(dict(admitted, **changes))
            result = subprocess.run([SHELL, str(ROOT / 'tools/release/plan_publish.sh')],
                                    cwd=ROOT, env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode == 0, not changes, result.stderr)
            if not changes:
                values = dict(line.split('=', 1) for line in (self.directory / 'outputs').read_text().splitlines())
                self.assertEqual([row['runner'] for row in json.loads(values['matrix'])['include']],
                                 ['ubuntu-latest', 'ubuntu-latest'])

    def test_package_both_platforms_and_preserve_manifest(self):
        for system, platform in PROFILE['platforms'].items():
            with self.subTest(system=system):
                prefix = self.directory / system
                (prefix / 'bin').mkdir(parents=True)
                (prefix / 'current/lib').mkdir(parents=True)
                compiler = prefix / 'bin/gxi'
                compiler.write_text('#!/bin/sh\necho "Gerbil v0.19-' + PROFILE['gerbilRevision'][:7] + ' on Gambit local"\n')
                compiler.chmod(0o755)
                (prefix / 'activate').write_text((ROOT / 'tools/release/activate-gerbil.sh').read_text())
                receipt = dict(identity='qualified-' + system, sourceRevision=PROFILE['gerbilRevision'],
                               gambitRevision=PROFILE['gambitRevision'], patchsetHash='1' * 64,
                               platform=platform['capability'], buildProfile=platform['buildProfile'],
                               multipleVms=True, multipleThreadedVms=True,
                               configureArguments=PROFILE['configure'] + platform['configure'])
                (prefix / 'ci-source-toolchain.json').write_text(json.dumps(receipt))
                output = self.directory / ('release-' + system)
                env = dict(self.env, GERBIL_PREFIX=str(prefix), GERBIL_RELEASE_DIRECTORY=str(output))
                result = subprocess.run([SHELL, str(ROOT / 'tools/release/package_toolchain.sh')],
                                        env=env, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                archive, = output.glob('*.tar.gz')
                with tarfile.open(archive) as stream:
                    manifest = json.load(stream.extractfile('gerbil-v0.19-' + platform['capability'] + '/gerbil-toolchain-release.json'))
                self.assertEqual(manifest['upstreamRevision'], PROFILE['gerbilRevision'])
                self.assertEqual(manifest['platform']['os'], platform['capability'].split('-')[0])
                packaged = json.loads(next(output.glob('*.json')).read_text())
                self.assertEqual(packaged['identity'], receipt['identity'])
                self.assertEqual(packaged['archiveSha256'], hashlib.sha256(archive.read_bytes()).hexdigest())
                self.assertFalse(list(output.glob('.capability.*')))
                receipt['multipleThreadedVms'] = False
                (prefix / 'ci-source-toolchain.json').write_text(json.dumps(receipt))
                denied = subprocess.run([SHELL, str(ROOT / 'tools/release/package_toolchain.sh')],
                                        env=env, text=True, capture_output=True)
                self.assertNotEqual(denied.returncode, 0)

    def test_homebrew_submodule_and_formula_sync(self):
        bazelignore = (ROOT / '.bazelignore').read_text().splitlines()
        self.assertIn('homebrew', bazelignore)
        gitmodules = (ROOT / '.gitmodules').read_text()
        self.assertIn('path = homebrew', gitmodules)
        self.assertIn('https://github.com/tao3k/homebrew-gerbil.git', gitmodules)

        formula_src = ROOT / 'homebrew/Formula/gerbil-scheme@0.19.rb'
        self.assertTrue(formula_src.is_file())
        formula = self.directory / 'gerbil-scheme@0.19.rb'
        formula.write_text(formula_src.read_text())

        rev = 'deadbeef' * 5
        patch = '1234567890ab' + '0' * 52
        sha = 'ab' * 32
        tag = (
            f'gerbil-v0.19-{rev}-darwin-aarch64-'
            f'gcc16-arm64-aot-tools-single-host-unlimited-smp-multiple-threaded-vms-'
            f'patch{patch[:12]}-build001122334455'
        )
        receipt_dir = self.directory / 'darwin-release'
        receipt_dir.mkdir()
        receipt_path = receipt_dir / f'{tag}.json'
        receipt = dict(
            platform='darwin-aarch64',
            multipleVms=True,
            multipleThreadedVms=True,
            sourceRevision=rev,
            patchsetHash=patch,
            releaseTag=tag,
            archiveSha256=sha,
        )
        receipt_path.write_text(json.dumps(receipt))

        sync = str(ROOT / 'tools/release/sync_homebrew_formula.py')
        # Check mode flags drift without modifying the formula.
        drift = subprocess.run(
            ['python3', sync, '--release-dir', str(receipt_dir), '--formula', str(formula),
             '--repository', 'tao3k/gerbil-bazel', '--timestamp', '20261228220000', '--check'],
            text=True, capture_output=True,
        )
        self.assertNotEqual(drift.returncode, 0)

        # Updating applies URL, version, sha256, and gxi -v assertion.
        updated = subprocess.run(
            ['python3', sync, '--release-dir', str(receipt_dir), '--formula', str(formula),
             '--repository', 'tao3k/gerbil-bazel', '--timestamp', '20261228220000'],
            text=True, capture_output=True,
        )
        self.assertEqual(updated.returncode, 0, updated.stderr)
        self.assertIn('HOMEBREW-FORMULA-UPDATED', updated.stdout)
        text = formula.read_text()
        self.assertIn(f'url "https://github.com/tao3k/gerbil-bazel/releases/download/{tag}/{tag}.tar.gz"', text)
        self.assertIn(f'version "0.19.20261228220000.{rev[:7]}.patch{patch[:12]}"', text)
        self.assertIn(f'sha256 "{sha}"', text)
        self.assertIn(f'assert_match "{rev[:7]}", shell_output("#{{bin}}/gxi -v 2>&1")', text)

        # Re-running with a later timestamp is idempotent and preserves version.
        idem = subprocess.run(
            ['python3', sync, '--receipt', str(receipt_path), '--formula', str(formula),
             '--repository', 'tao3k/gerbil-bazel', '--timestamp', '20261229999999'],
            text=True, capture_output=True,
        )
        self.assertEqual(idem.returncode, 0, idem.stderr)
        self.assertIn('HOMEBREW-FORMULA-UP-TO-DATE', idem.stdout)
        self.assertIn('version "0.19.20261228220000.', formula.read_text())

        # Check mode succeeds once synced.
        ok_check = subprocess.run(
            ['python3', sync, '--receipt', str(receipt_path), '--formula', str(formula),
             '--repository', 'tao3k/gerbil-bazel', '--check'],
            text=True, capture_output=True,
        )
        self.assertEqual(ok_check.returncode, 0, ok_check.stderr)

        # Reject Linux receipts fail-closed.
        receipt['platform'] = 'linux-x86_64'
        receipt_path.write_text(json.dumps(receipt))
        denied_linux = subprocess.run(
            ['python3', sync, '--receipt', str(receipt_path), '--formula', str(formula)],
            text=True, capture_output=True,
        )
        self.assertNotEqual(denied_linux.returncode, 0)

        # Verify release.yml wires Homebrew formula sync for darwin-aarch64.
        workflow = (ROOT / '.github/workflows/release.yml').read_text()
        self.assertIn('tools/release/sync_homebrew_formula.py', workflow)
        self.assertIn("matrix.platform == 'darwin-aarch64'", workflow)

    def test_upstream_profile_sync_tracks_production_branch_and_gambit_gitlink(self):
        # Build a local upstream repo with a src/gambit submodule gitlink on v0.19-staging-production.
        gambit_repo = self.directory / 'gambit-upstream'
        gerbil_repo = self.directory / 'gerbil-upstream'
        git_env = dict(
            os.environ,
            GIT_AUTHOR_NAME='Test',
            GIT_AUTHOR_EMAIL='test@example.com',
            GIT_COMMITTER_NAME='Test',
            GIT_COMMITTER_EMAIL='test@example.com',
        )
        subprocess.run(['git', 'init', '-q', '-b', 'production', str(gambit_repo)], check=True, env=git_env)
        (gambit_repo / 'README').write_text('gambit\n')
        subprocess.run(['git', '-C', str(gambit_repo), 'add', 'README'], check=True, env=git_env)
        subprocess.run(['git', '-C', str(gambit_repo), 'commit', '-q', '-m', 'init gambit'], check=True, env=git_env)
        gambit_rev = subprocess.check_output(
            ['git', '-C', str(gambit_repo), 'rev-parse', 'HEAD'], text=True
        ).strip()

        subprocess.run(['git', 'init', '-q', '-b', 'v0.19-staging-production', str(gerbil_repo)], check=True, env=git_env)
        (gerbil_repo / 'README').write_text('gerbil\n')
        subprocess.run(['git', '-C', str(gerbil_repo), 'add', 'README'], check=True, env=git_env)
        subprocess.run(
            ['git', '-C', str(gerbil_repo), 'update-index', '--add', '--cacheinfo',
             f'160000,{gambit_rev},src/gambit'],
            check=True, env=git_env,
        )
        subprocess.run(['git', '-C', str(gerbil_repo), 'commit', '-q', '-m', 'pin gambit'], check=True, env=git_env)
        gerbil_rev = subprocess.check_output(
            ['git', '-C', str(gerbil_repo), 'rev-parse', 'HEAD'], text=True
        ).strip()

        profile_path = self.directory / 'profile.json'
        profile_data = dict(PROFILE, upstream=str(gerbil_repo), branch='v0.19-staging-production',
                            gerbilRevision='0' * 40, gambitRevision='1' * 40)
        profile_path.write_text(json.dumps(profile_data, indent=2) + '\n')
        gh_out = self.directory / 'sync_outputs'
        sync = str(ROOT / 'tools/release/sync_upstream_profile.py')

        # Check mode detects drift without editing.
        drift = subprocess.run(
            ['python3', sync, '--profile', str(profile_path), '--check'],
            text=True, capture_output=True,
        )
        self.assertNotEqual(drift.returncode, 0)

        # Sync updates both gerbilRevision and gambitRevision and writes GITHUB_OUTPUT.
        updated = subprocess.run(
            ['python3', sync, '--profile', str(profile_path)],
            env=dict(os.environ, GITHUB_OUTPUT=str(gh_out)),
            text=True, capture_output=True,
        )
        self.assertEqual(updated.returncode, 0, updated.stderr)
        self.assertIn('UPSTREAM-PROFILE-UPDATED', updated.stdout)
        synced = json.loads(profile_path.read_text())
        self.assertEqual(synced['gerbilRevision'], gerbil_rev)
        self.assertEqual(synced['gambitRevision'], gambit_rev)
        out_map = dict(line.split('=', 1) for line in gh_out.read_text().splitlines())
        self.assertEqual(out_map['changed'], 'true')
        self.assertEqual(out_map['gerbil_revision'], gerbil_rev)
        self.assertEqual(out_map['gambit_revision'], gambit_rev)

        # Re-running is a no-op with changed=false.
        gh_out.unlink()
        noop = subprocess.run(
            ['python3', sync, '--profile', str(profile_path)],
            env=dict(os.environ, GITHUB_OUTPUT=str(gh_out)),
            text=True, capture_output=True,
        )
        self.assertEqual(noop.returncode, 0, noop.stderr)
        self.assertIn('UPSTREAM-PROFILE-UP-TO-DATE', noop.stdout)
        out_map = dict(line.split('=', 1) for line in gh_out.read_text().splitlines())
        self.assertEqual(out_map['changed'], 'false')

        # Invalid explicit --gerbil-rev is rejected fail-closed.
        bad = subprocess.run(
            ['python3', sync, '--profile', str(profile_path), '--gerbil-rev', 'not-a-sha'],
            text=True, capture_output=True,
        )
        self.assertNotEqual(bad.returncode, 0)


if __name__ == '__main__':
    unittest.main()
