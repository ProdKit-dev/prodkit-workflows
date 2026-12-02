#!/usr/bin/env python3
from __future__ import annotations

import json
import pathlib
import subprocess
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
VALIDATOR = ROOT / "scripts/validate_release_manifest.py"

EXPECTED_GITHUB_WORKFLOWS = {
    "ci.yml",
    "security.yml",
    "release.yml",
    "org-audit.yml",
    "reusable-ci.yml",
    "reusable-ci-compact.yml",
    "reusable-security.yml",
    "reusable-security-compact.yml",
    "reusable-release.yml",
    "reusable-release-metadata.yml",
    "reusable-org-audit.yml",
    "reusable-runner-policy.yml",
    "reusable-release-proof.yml",
    "reusable-codeql.yml",
    "reusable-release-pipeline.yml",
    "reusable-release-metadata-current.yml",
}

EXPECTED_CONSUMER_ADAPTERS = {
    "ci-hygiene.sh",
    "ci-python.sh",
    "ci-node.sh",
    "ci-postgres.sh",
    "ci-container.sh",
    "ci-custom.sh",
    "security-python.sh",
    "security-node.sh",
    "security-container-build.sh",
    "security-custom.sh",
    "release-build.sh",
    "release-proof.sh",
    "codeql-check.sh",
}

EXPECTED_SELF_ADAPTERS = {
    "ci-hygiene.sh",
    "ci-custom.sh",
    "security-custom.sh",
    "release-build.sh",
}

DEFAULT_CALLERS = {
    "ci.yml",
    "security.yml",
    "trusted-release-proof.yml",
    "release.yml",
    "release-metadata.yml",
}


def require(text: str, fragments: tuple[str, ...], *, name: str) -> None:
    for fragment in fragments:
        if fragment not in text:
            raise SystemExit(f"{name} missing contract fragment: {fragment}")


# Reusable action pins must agree with the audited 40-hex SHA across every job.
MANAGED_ACTION_PINS = {
    "actions/setup-node": ("949feb2413d6458794dcd2491c4babbbce0c15c1", "7.1.0"),
    "github/codeql-action/init": ("1bd86f2fdb4b86187fa4059f16f31a3202acc9ea", "4.39.4"),
    "github/codeql-action/analyze": ("1bd86f2fdb4b86187fa4059f16f31a3202acc9ea", "4.39.4"),
    "astral-sh/setup-uv": ("1db35dd8eee11c5894872e0b383ae6c406cf738d", "10.4.0"),
    "actions/download-artifact": ("9000827ccba6bdab643e8b6fd33ac0654aef8333", "8.0.2"),
    "actions/upload-artifact": ("cf430e030ddbb5b0abf93d22962f4752f3646cd9", "7.0.2"),
}


def test_managed_action_pins() -> None:
    seen: set[str] = set()
    for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip().removeprefix("- ").strip()
            for action, (sha, version) in MANAGED_ACTION_PINS.items():
                prefix = f"uses: {action}@"
                if stripped.startswith(prefix):
                    expected = f"{prefix}{sha} # v{version}"
                    if stripped != expected:
                        raise SystemExit(
                            f"{path.relative_to(ROOT)} has unexpected {action} pin: {stripped}"
                        )
                    seen.add(action)
    missing = MANAGED_ACTION_PINS.keys() - seen
    if missing:
        raise SystemExit(f"managed workflow actions missing: {sorted(missing)}")


def run_validator(root: pathlib.Path, *, expect_success: bool) -> None:
    result = subprocess.run(
        ["python3", str(VALIDATOR), "1.2.3", "--root", str(root)],
        text=True,
        capture_output=True,
        check=False,
    )
    if expect_success and result.returncode != 0:
        raise SystemExit(f"validator unexpectedly failed: {result.stderr}")
    if not expect_success and result.returncode == 0:
        raise SystemExit("validator unexpectedly accepted an invalid manifest")


def base_manifest() -> dict[str, object]:
    return {
        "schema_version": 1,
        "version": {"sources": [{"type": "text", "path": "VERSION"}]},
        "notes": {
            "path_template": "docs/V{version}.md",
            "changelog_path": "CHANGELOG.md",
            "changelog_heading_template": "## [{version}]",
        },
        "build": {
            "script": ".prodkit/workflows/release-build.sh",
            "artifact_dir": "dist/release",
            "source_archive": True,
        },
        "release": {"name_template": "Example {tag}"},
    }


def write_manifest_fixture(root: pathlib.Path, manifest: dict[str, object]) -> None:
    (root / ".prodkit/workflows").mkdir(parents=True)
    (root / ".prodkit/workflows/release-build.sh").write_text("#!/bin/sh\nexit 0\n")
    (root / "VERSION").write_text("1.2.3\n")
    (root / "CHANGELOG.md").write_text("# Changelog\n\n## [1.2.3]\n")
    (root / "docs").mkdir()
    (root / "docs/V1.2.3.md").write_text("# v1.2.3\n")
    (root / ".prodkit/release.json").write_text(json.dumps(manifest))


def test_manifest_contract() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        write_manifest_fixture(root, base_manifest())
        run_validator(root, expect_success=True)

    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        manifest = base_manifest()
        manifest["version"] = {"sources": []}
        write_manifest_fixture(root, manifest)
        run_validator(root, expect_success=False)

    schema = json.loads((ROOT / "contracts/release-manifest.schema.json").read_text())
    if schema.get("additionalProperties") is not False:
        raise SystemExit("release schema must reject unknown top-level properties")


def assert_direct_caller(path: pathlib.Path) -> None:
    text = path.read_text()
    if "reusable-runner-policy.yml@" in text:
        raise SystemExit(f"consumer caller must not use runner-controller workflow: {path}")
    for forbidden in (
        "PRODKIT_RUNNER_MODE",
        "needs: runner",
        "needs.runner.outputs.runner_json",
        "runner-probe:",
        "needs.runner-probe",
        "options: [policy, auto, github-hosted, self-hosted]",
    ):
        if forbidden in text:
            raise SystemExit(
                f"consumer caller contains retired runner-controller detail: {path}: {forbidden}"
            )
    if "runner_json:" not in text:
        raise SystemExit(f"consumer caller must select runner JSON directly: {path}")


def test_bootstrap() -> None:
    with tempfile.TemporaryDirectory() as td:
        dest = pathlib.Path(td) / "consumer"
        dest.mkdir()
        sha = "a" * 40
        subprocess.run(
            [
                "python3",
                str(ROOT / "scripts/bootstrap_consumer.py"),
                "--workflows-repository",
                "example/workflows",
                "--workflows-sha",
                sha,
                "--destination",
                str(dest),
            ],
            check=True,
        )
        generated = {path.name for path in (dest / ".github/workflows").glob("*.yml")}
        if generated != DEFAULT_CALLERS:
            raise SystemExit(f"bootstrap workflow drift: {sorted(generated)}")
        for name in DEFAULT_CALLERS:
            text = (dest / ".github/workflows" / name).read_text()
            if f"@{sha}" not in text or "example/workflows/.github/workflows/" not in text:
                raise SystemExit(f"bootstrap pin failure: {name}")
            assert_direct_caller(dest / ".github/workflows" / name)

        ci = (dest / ".github/workflows/ci.yml").read_text()
        security = (dest / ".github/workflows/security.yml").read_text()
        proof = (dest / ".github/workflows/trusted-release-proof.yml").read_text()
        release = (dest / ".github/workflows/release.yml").read_text()
        metadata = (dest / ".github/workflows/release-metadata.yml").read_text()
        if "reusable-ci-compact.yml@" not in ci:
            raise SystemExit("bootstrap CI caller must use compact reusable CI")
        if "reusable-security-compact.yml@" not in security:
            raise SystemExit("bootstrap Security caller must use compact reusable Security")
        if "source_sha: ${{ github.sha }}" not in proof:
            raise SystemExit("bootstrap proof caller must certify dispatched current main")
        if "reusable-release.yml@" not in release or "reusable-release-pipeline.yml@" in release:
            raise SystemExit("bootstrap Release caller must use the guarded publisher directly")
        if "target_sha: ${{ github.sha }}" not in release:
            raise SystemExit("bootstrap Release caller must publish dispatched current main")
        if "proof_workflow_file: .github/workflows/trusted-release-proof.yml" not in release:
            raise SystemExit("bootstrap Release caller must delegate Trusted Release Proof authorization centrally")
        if "proof-gate:" in release or "urllib.request" in release:
            raise SystemExit("bootstrap Release caller must not duplicate the central proof gate")
        if "reusable-release-metadata-current.yml@" not in metadata:
            raise SystemExit("bootstrap metadata caller must use current release metadata workflow")

        adapters = {path.name for path in (dest / ".prodkit/workflows").glob("*.sh")}
        if adapters != EXPECTED_CONSUMER_ADAPTERS:
            raise SystemExit(f"bootstrap adapter drift: {sorted(adapters)}")

    with tempfile.TemporaryDirectory() as td:
        dest = pathlib.Path(td) / "consumer"
        dest.mkdir()
        subprocess.run(
            [
                "python3",
                str(ROOT / "scripts/bootstrap_consumer.py"),
                "--workflows-sha",
                "b" * 40,
                "--destination",
                str(dest),
                "--include-codeql",
            ],
            check=True,
        )
        codeql = dest / ".github/workflows/codeql.yml"
        if not codeql.is_file():
            raise SystemExit("bootstrap --include-codeql did not install CodeQL caller")
        assert_direct_caller(codeql)


def main() -> None:
    test_managed_action_pins()
    subprocess.run(
        [
            "python3",
            str(VALIDATOR),
            (ROOT / "VERSION").read_text().strip(),
            "--root",
            str(ROOT),
        ],
        check=True,
    )
    test_manifest_contract()

    workflows = {path.name for path in (ROOT / ".github/workflows").glob("*.yml")}
    if workflows != EXPECTED_GITHUB_WORKFLOWS:
        raise SystemExit(
            f"control-plane workflow drift: actual={sorted(workflows)} expected={sorted(EXPECTED_GITHUB_WORKFLOWS)}"
        )

    self_adapters = {path.name for path in (ROOT / ".prodkit/workflows").glob("*.sh")}
    if self_adapters != EXPECTED_SELF_ADAPTERS:
        raise SystemExit(f"control-plane self-adapter drift: {sorted(self_adapters)}")

    template_adapters = {
        path.name for path in (ROOT / "templates/consumer/.prodkit/workflows").glob("*.sh")
    }
    if template_adapters != EXPECTED_CONSUMER_ADAPTERS:
        raise SystemExit(f"consumer adapter template drift: {sorted(template_adapters)}")

    test_bootstrap()

    # Compatibility-only workflow for already-pinned consumers.
    runner = (ROOT / ".github/workflows/reusable-runner-policy.yml").read_text()
    require(
        runner,
        (
            "PRODKIT_RUNNER_MODE",
            "Hosted runner availability",
            "continue-on-error: true",
            "github.event.pull_request.head.repo.full_name == github.repository",
            "runner_json:",
            "lane:",
            "unsupported runner mode",
        ),
        name="Backward-compatible Reusable Runner Policy",
    )

    compact_ci = (ROOT / ".github/workflows/reusable-ci-compact.yml").read_text()
    require(
        compact_ci,
        (
            "name: CI Required",
            "Validate compact matrix contract",
            "Python 3.12",
            "Python 3.13",
            "Python 3.14",
            "Node 20",
            "Node 22",
            "Node 24",
            "Start isolated PostgreSQL",
            "continue-on-error: true",
            "CI compact contract satisfied",
        ),
        name="Reusable Compact CI",
    )

    compact_security = (ROOT / ".github/workflows/reusable-security-compact.yml").read_text()
    require(
        compact_security,
        (
            "name: Security Required",
            "Secret scan",
            "Preserve redacted Gitleaks evidence",
            "Python dependency audit",
            "Node dependency audit",
            "Container vulnerability scan",
            "Source SBOM",
            "continue-on-error: true",
            "Security compact contract satisfied",
        ),
        name="Reusable Compact Security",
    )

    self_ci = (ROOT / ".github/workflows/ci.yml").read_text()
    self_security = (ROOT / ".github/workflows/security.yml").read_text()
    if "uses: ./.github/workflows/reusable-ci-compact.yml" not in self_ci:
        raise SystemExit("control-plane CI must exercise compact reusable CI")
    if "uses: ./.github/workflows/reusable-security-compact.yml" not in self_security:
        raise SystemExit("control-plane Security must exercise compact reusable Security")

    # Keep the organization compatibility checks tied to real reusable outcomes.
    for caller, dependency, check_name in (
        (self_ci, "ci", "test"),
        (self_security, "security", "security"),
    ):
        require(
            caller,
            (
                f"name: {check_name}",
                "if: ${{ always() }}",
                f"needs: [{dependency}]",
                f"RESULT: ${{{{ needs.{dependency}.result }}}}",
                'run: test "$RESULT" = success',
            ),
            name=f"Self caller {check_name} compatibility gate",
        )

    proof = (ROOT / ".github/workflows/reusable-release-proof.yml").read_text()
    require(
        proof,
        (
            "source_sha:",
            "Exact-source enterprise proof",
            "origin/$MAIN_BRANCH",
            "proof path escapes .prodkit/workflows",
            "Assert source remained immutable",
            "trusted-release-proof-${{ inputs.source_sha }}",
            "astral-sh/setup-uv@1db35dd8eee11c5894872e0b383ae6c406cf738d",
            "actions/setup-node@949feb2413d6458794dcd2491c4babbbce0c15c1",
            "corepack prepare",
        ),
        name="Reusable Release Proof",
    )

    release = (ROOT / ".github/workflows/reusable-release.yml").read_text()
    require(
        release,
        (
            "p.name.startswith('.')",
            "consumer release payload must not use hidden asset names",
            "corepack prepare",
            "test \"$(pnpm --version)\"",
            "proof_workflow_file:",
            "Build and seal release payload",
            "Publish sealed release payload",
            "actions/download-artifact@",
        ),
        name="Reusable Release",
    )
    if 'npm install --global "pnpm@' in release:
        raise SystemExit("Reusable Release must not use global npm pnpm installation on persistent runners")

    # Compatibility-only wrapper for already-pinned consumers. It must delegate
    # proof authorization and publication instead of retaining a second gate.
    release_pipeline = (ROOT / ".github/workflows/reusable-release-pipeline.yml").read_text()
    require(
        release_pipeline,
        (
            "uses: ./.github/workflows/reusable-release.yml",
            "proof_workflow_file: ${{ inputs.proof_workflow_file }}",
            "required_push_workflows_json:",
            "required_workflows_json: ${{ inputs.required_push_workflows_json }}",
        ),
        name="Backward-compatible Reusable Release Pipeline",
    )
    if "proof-gate:" in release_pipeline or "urllib.request" in release_pipeline:
        raise SystemExit("compatibility Release Pipeline must not duplicate central proof authorization")

    codeql = (ROOT / ".github/workflows/reusable-codeql.yml").read_text()
    require(
        codeql,
        (
            "CodeQL (${{ matrix.language }})",
            "github/codeql-action/init@1bd86f2fdb4b86187fa4059f16f31a3202acc9ea",
            "github/codeql-action/analyze@1bd86f2fdb4b86187fa4059f16f31a3202acc9ea",
            "CodeQL Required",
            "check_script:",
        ),
        name="Reusable CodeQL",
    )

    metadata = (ROOT / ".github/workflows/reusable-release-metadata-current.yml").read_text()
    require(
        metadata,
        (
            "Select published release",
            "version and source_sha must be supplied together",
            "uses: ./.github/workflows/reusable-release-metadata.yml",
            "normalize_all_titles:",
            "normalize_all_releases:",
            "Normalize SemVer Release names and canonical notes",
            "published Release has non-canonical tag",
            "immutable tag ref changed during presentation repair",
        ),
        name="Reusable Current Release Metadata",
    )

    for name in ("ci.yml", "security.yml", "release.yml", "org-audit.yml"):
        text = (ROOT / ".github/workflows" / name).read_text()
        if "reusable-runner-policy.yml" in text:
            raise SystemExit(f"self caller must not route through runner controller: {name}")
        if "needs.runner.outputs.runner_json" in text or "PRODKIT_RUNNER_MODE" in text:
            raise SystemExit(f"self caller contains retired runner-controller state: {name}")
        if "runner_json:" not in text:
            raise SystemExit(f"self caller must choose runner JSON directly: {name}")

    audit = (ROOT / "scripts/audit_org.py").read_text()
    require(
        audit,
        (
            '"release.yml": "reusable-release.yml"',
            "retired runner-controller orchestration",
            'target_sha: ${{ github.sha }}',
            "proof_workflow_file: .github/workflows/trusted-release-proof.yml",
            "must not duplicate central proof-gate implementation",
        ),
        name="Organization Audit",
    )

    lifecycle = (ROOT / "docs/LIFECYCLE.md").read_text()
    require(
        lifecycle,
        (
            "Pull request",
            "Main branch",
            "Release candidate",
            "Publication",
            "Metadata repair",
            "Trusted Release Proof",
            "workflow_dispatch",
            "does not run on every pull-request commit",
            "Quality is a release-presentation reference",
            "Re-run failed jobs",
        ),
        name="LIFECYCLE.md",
    )

    print("contract tests passed")


if __name__ == "__main__":
    main()
