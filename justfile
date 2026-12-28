set shell := ["bash", "-euo", "pipefail", "-c"]

bazel := env_var_or_default("BAZEL", "bazelisk")
scenario_receipt := env_var_or_default("SCENARIO_RECEIPT", ".ci/receipts/build-scenarios.json")

default: check

query:
    {{ bazel }} query //...

build:
    {{ bazel }} build \
      //tests/smoke:compile \
      //tests/smoke:receipt_compile

test:
    {{ bazel }} test \
      //gerbil:run_project_test \
        //gerbil:project_receipt_schema_test \
      //gerbil:project_receipt_v1_instances_test \
        //gerbil:resource_guard_test \
      //gerbil:validate_json_test \
      //tests/smoke:guarded_project_receipt_test \
      //tests/smoke:gxpkg_native_package_test \
      //tests/smoke:install_dependencies_test \
      //tests/smoke:native_math_receipt_test \
      //tests/smoke:project_receipt_test \
      //tests/smoke:project_library_view_test \
      //tests/smoke:reuse_test_one \
      //tests/smoke:reuse_test_two \
      //tests/smoke:source_package_visibility_test \
      //tests/smoke:source_root_test \
      //tests/smoke:test \
      //tests/smoke:toolchain_environment_test \
      --test_output=errors

dev:
    {{ bazel }} run //tests/smoke:dev

dev-test:
    {{ bazel }} run //tests/smoke:dev_test

scenario-test:
    tools/bench/run_build_scenarios.py \
      --bazel {{ bazel }} \
      --receipt {{ scenario_receipt }}

scenario-runner-test:
    python3 tools/bench/run_build_scenarios_test.py

std-make-scheduler-runner-test:
    python3 tools/bench/run_std_make_scheduler_scenarios_test.py

std-make-scheduler-scenario:
    tools/bench/run_std_make_scheduler_scenarios.py \
      --gxi "${GERBIL_GXI:-gxi}" \
      --receipt .ci/receipts/std-make-scheduler.json

check: query build test scenario-runner-test std-make-scheduler-runner-test auto-test prebuilt-test source-package-test

lock-check:
    {{ bazel }} mod deps --lockfile_mode=error

lock-update:
    {{ bazel }} mod deps --config=lock_update

mod-tidy:
    {{ bazel }} mod tidy --config=lock_update

prebuilt-test:
    tools/ci/test_repository_provider.sh prebuilt
    GERBIL_EXPECT_INSTALL_DIGEST_MISMATCH=1 \
      GERBIL_PREBUILT_INSTALL_DIGEST_OVERRIDE=$(printf '0%.0s' {1..64}) \
      tools/ci/test_repository_provider.sh prebuilt

auto-test:
    tools/ci/test_repository_provider.sh auto

source-package-test:
    tools/ci/test_source_package_repository.sh

release-test:
    python3 tools/ci/test_source_toolchain.py
    python3 tools/ci/test_release_toolchain.py

sync-upstream:
    python3 tools/release/sync_upstream_profile.py --profile tools/toolchain/profile.json

homebrew-sync release_dir=".ci/release":
    python3 tools/release/sync_homebrew_formula.py \
      --release-dir {{ release_dir }} \
      --formula homebrew/Formula/gerbil-scheme@0.19.rb
