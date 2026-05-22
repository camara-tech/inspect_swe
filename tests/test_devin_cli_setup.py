"""Tests for the Devin CLI agent install/setup utilities."""

import asyncio

import pytest
from inspect_ai import Task, eval
from inspect_ai.dataset import Sample
from inspect_ai.scorer import Score, Scorer, Target, scorer
from inspect_ai.solver import Generate, Solver, TaskState, solver
from inspect_ai.util import sandbox
from inspect_swe._devin_cli.agentbinary import (
    devin_cli_binary_source,
)

from tests.conftest import skip_if_no_docker

# ---------------------------------------------------------------------------
# Unit tests (no Docker, no network dependency — use cached/known versions)
# ---------------------------------------------------------------------------


def given_a_specific_version_string() -> str:
    """Return a concrete semver-like version string for Devin CLI."""
    return "2026.5.6-12"


def when_resolve_version_is_called(version: str) -> str:
    """Call resolve_version synchronously and return the resolved version."""
    source = devin_cli_binary_source()

    # We only test that a concrete version string is returned unchanged by the
    # resolver (no network call for a pinned version).  We use a dummy platform
    # that exists in the manifest.
    async def _run() -> str:
        result = await source.resolve_version(version, "linux-x64")
        return result.version

    return asyncio.run(_run())


def test_resolve_specific_version_uses_versioned_manifest() -> None:
    """Given an explicit version, resolve_version should return that version."""
    # Given
    version = given_a_specific_version_string()

    # When
    resolved = when_resolve_version_is_called(version)

    # Then
    assert resolved == version


def given_platform_map() -> dict[str, str]:
    """Return the expected SandboxPlatform → Devin target mapping."""
    from inspect_swe._devin_cli.agentbinary import _platform_to_devin_target

    return {
        p: _platform_to_devin_target(p)  # type: ignore[arg-type]
        for p in ("linux-x64", "linux-x64-musl", "linux-arm64", "linux-arm64-musl")
    }


def test_platform_mapping_covers_all_sandbox_platforms() -> None:
    """Given the four supported sandbox platforms, each maps to a Devin target."""
    # Given
    mapping = given_platform_map()

    # When / Then — all values are non-empty strings with the expected prefix
    for platform, target in mapping.items():
        assert target, f"Empty target for platform {platform!r}"
        assert "linux" in target or "unknown" in target, (
            f"Unexpected target {target!r} for {platform!r}"
        )


# ---------------------------------------------------------------------------
# Slow integration test (requires Docker)
# ---------------------------------------------------------------------------


@solver
def install_devin_cli_in_sandbox(version: str = "stable") -> Solver:
    """Solver that installs the Devin CLI and records its path and version."""

    async def solve(state: TaskState, generate: Generate) -> TaskState:
        from inspect_swe._devin_cli.agentbinary import devin_cli_binary_source
        from inspect_swe._util.agentbinary import ensure_agent_binary_installed

        sbox = sandbox()
        devin_binary = await ensure_agent_binary_installed(
            devin_cli_binary_source(), version, user=None, sandbox=sbox
        )
        state.metadata["devin_binary"] = devin_binary

        # Verify the binary is executable and reports a version.
        version_result = await sbox.exec([devin_binary, "--version"], user=None)
        state.metadata["version_ok"] = version_result.success
        state.metadata["reported_version"] = version_result.stdout.strip()
        return state

    return solve


@scorer(metrics=[])
def check_devin_install() -> Scorer:
    """Score whether the Devin CLI was installed and reports a version."""

    async def score(state: TaskState, target: Target) -> Score:
        version_ok = state.metadata.get("version_ok")
        binary = state.metadata.get("devin_binary")
        if not version_ok or not binary:
            return Score(
                value=0,
                explanation=(
                    f"Install failed: binary={binary} version_ok={version_ok}"
                ),
            )
        return Score(
            value=1,
            explanation=(
                f"Installed at {binary}, --version => "
                f"{state.metadata.get('reported_version')!r}"
            ),
        )

    return score


@skip_if_no_docker
@pytest.mark.slow
def test_install_devin_cli_in_docker_sandbox() -> None:
    """Given a Docker sandbox, When the Devin CLI is installed, Then --version succeeds."""
    # Given
    task = Task(
        dataset=[Sample(input="install", target="ok")],
        solver=install_devin_cli_in_sandbox(),
        scorer=check_devin_install(),
        sandbox="docker",
    )

    # When
    logs = eval(task, model="mockllm/model", limit=1)

    # Then
    assert len(logs) == 1
    log = logs[0]
    assert log.status == "success", f"Task failed: {log.error}"
    assert log.samples and log.samples[0].scores

    score_value = list(log.samples[0].scores.values())[0]
    assert score_value.value == 1, score_value.explanation
