"""Fail-closed source CI wiring and compiler selection contracts."""
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'tools/ci/build_source_toolchain.sh'
CI = (ROOT / '.github/workflows/ci.yml').read_text()
PUBLISH = (ROOT / '.github/workflows/release.yml').read_text()
SOURCE = SCRIPT.read_text()
PROFILE = json.loads((ROOT / 'tools/toolchain/profile.json').read_text())


class SourceToolchainTests(unittest.TestCase):
    def test_release_uses_shared_source_builder(self):
        self.assertNotIn('git -C src/gambit apply', PUBLISH)
        self.assertNotIn('./configure', PUBLISH)
        for mode in ('prepare', 'build', 'verify'):
            self.assertIn('bash tools/ci/build_source_toolchain.sh ' + mode, PUBLISH)
        self.assertIn('sha256_file "$profile"', SOURCE)

    def test_smp_upstream_is_patch_free_and_bash32_safe(self):
        self.assertEqual(PROFILE['upstream'], 'https://github.com/tao3k/gerbil.git')
        self.assertEqual(PROFILE['branch'], 'v0.19-staging-production')
        self.assertIn('gerbil_patches=()', SOURCE)
        self.assertIn('gambit_patches=()', SOURCE)
        self.assertIn('${gerbil_patches[@]+"${gerbil_patches[@]}"}', SOURCE)
        self.assertIn('${gambit_patches[@]+"${gambit_patches[@]}"}', SOURCE)

    def test_revision_matches_audited_profile(self):
        self.assertIn('tools/toolchain/profile.json', CI)
        self.assertIn('tools/toolchain/profile.json', (ROOT / 'tools/release/plan_publish.sh').read_text())
        self.assertRegex(PROFILE['gerbilRevision'], r'^[0-9a-f]{40}$')
        self.assertRegex(PROFILE['gambitRevision'], r'^[0-9a-f]{40}$')
        module_text = (ROOT / 'MODULE.bazel').read_text()
        self.assertTrue(
            'Gerbil v0.19' in module_text or ('Gerbil ' + PROFILE['gerbilRevision'][:7]) in module_text
        )

    def test_main_ci_builds_source_not_release_or_bottle(self):
        bazel_job = CI.split('  lock-linux-seed:', 1)[0]
        self.assertNotIn('/releases/download/', bazel_job)
        self.assertNotIn('Install the tao3k Gerbil bottle', bazel_job)
        self.assertEqual(bazel_job.count('gerbil_provider: source-host'), 2)
        self.assertNotIn('${{ runner.temp }}', bazel_job)
        self.assertIn('GERBIL_PREFIX=$RUNNER_TEMP/gerbil-ci-install', bazel_job)
        for mode in ('prepare', 'build', 'verify'):
            self.assertIn('bash tools/ci/build_source_toolchain.sh ' + mode, bazel_job)

    def test_cache_cannot_restore_another_revision_or_patchset(self):
        self.assertIn('${{ github.sha }}-${{ steps.source.outputs.cache_identity }}', CI)
        self.assertNotIn('restore-keys:', CI)
        self.assertIn('$GERBIL_SOURCE_REVISION-$GAMBIT_SOURCE_REVISION-$compiler_hash-$patchset_hash', SOURCE)
        self.assertIn('.identity == $identity and .multipleVms == $multipleVms and .multipleThreadedVms == true', SOURCE)

    def test_multiple_vm_flag_and_artifact_checks(self):
        self.assertIn('.configure[], .platforms[$platform].configure[]', SOURCE)
        for avoided_host_flag in ('--enable-single-host=0', '--enable-single-host', '--enable-multiple-hosts'):
            self.assertNotIn(avoided_host_flag, PROFILE['configure'])
            self.assertNotIn(avoided_host_flag, PROFILE['platforms']['Darwin']['configure'])
            self.assertNotIn(avoided_host_flag, PROFILE['platforms']['Linux']['configure'])
        self.assertIn('--enable-inline-jumps', PROFILE['configure'])
        self.assertIn('--enable-multiple-vms', PROFILE['configure'])
        self.assertIn('--enable-multiple-threaded-vms', PROFILE['configure'])
        self.assertIn('--enable-smp', PROFILE['configure'])
        self.assertIn('--enable-c-opt-rts=yes', PROFILE['configure'])
        self.assertIn('--enable-dynamic-clib', PROFILE['configure'])
        self.assertIn('--enable-trust-c-tco', PROFILE['configure'])
        for avoided_flag in ('--enable-gcc-opts', '--enable-c-opt=-O1'):
            self.assertNotIn(avoided_flag, PROFILE['configure'])
            self.assertNotIn(avoided_flag, PROFILE['platforms']['Darwin']['configure'])
            self.assertNotIn(avoided_flag, PROFILE['platforms']['Linux']['configure'])
        self.assertEqual(SOURCE.count("grep -Eq '^#define ___MULTIPLE_THREADED_VMS"), 2)
        self.assertEqual(SOURCE.count('END {exit !enabled}'), 2)
        self.assertEqual(SOURCE.count("grep -Eq '^CONF_PRESERVE_NONE=1$'"), 2)
        self.assertEqual(SOURCE.count("grep -Eq '^#define ___SINGLE_HOST"), 2)
        self.assertIn('clang-19', CI)
        self.assertIn('clang-19', PUBLISH)
        self.assertIn('multipleThreadedVms:true', SOURCE)
        self.assertIn('multipleVms:$multipleVms', SOURCE)
        self.assertEqual(SOURCE.count("grep -Eq '^#define ___MULTIPLE_VMS"), 2)
        self.assertIn('multiple_vms=true', SOURCE)
        self.assertNotIn('multiple_vms=false', SOURCE)
        self.assertIn('(gerbil-runtime-smp?)', SOURCE)
        self.assertIn('gxi tools/ci/multiple_vm_globals.ss', CI)
        self.assertIn('gxi tools/ci/multiple_vm_globals.ss', PUBLISH)

    def test_unsupported_compiler_is_rejected_before_checkout_or_build(self):
        with tempfile.TemporaryDirectory() as temp:
            compiler = Path(temp) / 'fake-old-compiler'
            compiler.write_text('#!/bin/sh\nprintf "#define __GNUC__ 13\\n#define __clang__ 1\\n#define __clang_major__ 17\\n"\n')
            compiler.chmod(0o755)
            env = os.environ.copy()
            env.update(CC=str(compiler), GERBIL_SOURCE_REVISION='1' * 40,
                       GAMBIT_SOURCE_REVISION='2' * 40,
                       GERBIL_SOURCE_DIRECTORY=str(Path(temp) / 'source'),
                       GERBIL_PREFIX=str(Path(temp) / 'install'))
            result = subprocess.run(['bash', str(SCRIPT), 'build'], env=env,
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('requires', result.stderr)
            self.assertFalse((Path(temp) / 'source').exists())

    def test_gambit_gate_uses_bootstrap_gsi_and_rejects_missing_artifacts(self):
        block = re.search(r'      if \[\[ "\$target" == gambit \]\]; then\n(.*?)\n      fi',
                          SOURCE, re.S).group(1)
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            for name in ('build/bin/gsc', 'bootstrap/bin/gsi'):
                path = directory / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('#!/bin/sh\nprintf "artifact-version\\n"\n')
                path.chmod(0o755)
            library = directory / 'build/lib/libgambit.a'
            library.parent.mkdir(parents=True)
            library.touch()
            def check():
                return subprocess.run(['bash', '-ec', block], cwd=directory,
                                      capture_output=True, text=True)
            valid = check()
            self.assertEqual(valid.returncode, 0, valid.stderr)
            self.assertEqual(valid.stdout.count('artifact-version'), 2)
            for name in ('build/bin/gsc', 'bootstrap/bin/gsi', 'build/lib/libgambit.a'):
                path = directory / name
                saved = path.with_suffix('.saved')
                path.rename(saved)
                failed = check()
                self.assertNotEqual(failed.returncode, 0)
                self.assertIn('Gambit build missing', failed.stderr)
                saved.rename(path)


if __name__ == '__main__':
    unittest.main()
