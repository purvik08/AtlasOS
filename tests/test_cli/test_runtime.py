"""Tests for CLI runtime, version, and doctor commands."""

from __future__ import annotations

import pytest
from click.testing import CliRunner

from atlas.cli.main import cli


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


def test_runtime_status(runner: CliRunner) -> None:
    result = runner.invoke(cli, ["runtime", "status"])
    assert result.exit_code == 0
    assert "Runtime Status" in result.output


def test_version(runner: CliRunner) -> None:
    result = runner.invoke(cli, ["version"])
    assert result.exit_code == 0
    assert "Atlas OS" in result.output


def test_doctor(runner: CliRunner) -> None:
    result = runner.invoke(cli, ["doctor"])
    assert result.exit_code == 0
    assert "Atlas OS Doctor" in result.output
