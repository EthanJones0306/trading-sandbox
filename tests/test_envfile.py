"""The .env loader. Uses fake values in temp files only."""
import os
import sys

from sandbox import cli
from sandbox.envfile import load_env_file


def isolate(monkeypatch, *names):
    """Unset `names` for this test and remove whatever the loader sets afterwards."""
    for name in names:
        monkeypatch.setenv(name, "placeholder")
        monkeypatch.delenv(name)


def test_parses_common_formats(tmp_path, monkeypatch):
    names = [f"SBX_TEST_{c}" for c in "ABCDEFGHI"]
    isolate(monkeypatch, *names)
    monkeypatch.setenv("SBX_TEST_KEEP", "from-environment")
    env = tmp_path / ".env"
    env.write_text("\n".join([
        "# a comment",
        "",
        "SBX_TEST_A=plain",
        "  SBX_TEST_B = spaced value  ",
        "export SBX_TEST_C=exported",
        'SBX_TEST_D="double # not a comment"  # but this is',
        "SBX_TEST_E='single $NOT_EXPANDED \\n'",
        "SBX_TEST_F=value # comment",
        'SBX_TEST_G="esc \\"q\\" \\\\ \\n end"',
        "SBX_TEST_H=",
        'SBX_TEST_I="unclosed',
        "not a variable line",
        "=no-name",
        "BAD-NAME=x",
        "SBX_TEST_KEEP=from-file",
    ]))
    assert load_env_file(env) == names
    assert [os.environ[n] for n in names] == [
        "plain", "spaced value", "exported", "double # not a comment", "single $NOT_EXPANDED \\n",
        "value", 'esc "q" \\ \n end', "", '"unclosed',
    ]
    assert os.environ["SBX_TEST_KEEP"] == "from-environment"  # the real environment wins


def test_returns_names_only_and_last_duplicate_wins(tmp_path, monkeypatch):
    isolate(monkeypatch, "SBX_TEST_DUP")
    env = tmp_path / "x.env"
    env.write_text("SBX_TEST_DUP=first\nSBX_TEST_DUP=fake-secret-value\n")
    assert load_env_file(env) == ["SBX_TEST_DUP"]
    assert os.environ["SBX_TEST_DUP"] == "fake-secret-value"
    assert load_env_file(env) == []  # already set now


def test_missing_file_sets_nothing(tmp_path):
    assert load_env_file(tmp_path / "nope.env") == []


def test_handles_a_byte_order_mark_and_windows_newlines(tmp_path, monkeypatch):
    isolate(monkeypatch, "SBX_TEST_BOM", "SBX_TEST_CRLF")
    env = tmp_path / ".env"
    env.write_bytes("﻿SBX_TEST_BOM=1\r\nSBX_TEST_CRLF=2\r\n".encode())
    assert load_env_file(env) == ["SBX_TEST_BOM", "SBX_TEST_CRLF"]
    assert (os.environ["SBX_TEST_BOM"], os.environ["SBX_TEST_CRLF"]) == ("1", "2")


def test_command_line_loads_dotenv_from_the_working_directory(tmp_path, monkeypatch, capsys):
    isolate(monkeypatch, "SBX_TEST_CLI")
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("SBX_TEST_CLI=loaded\n")
    assert cli.main(["agents"]) == 0  # argv given (tests, embedding): no .env
    assert "SBX_TEST_CLI" not in os.environ
    monkeypatch.setattr(sys, "argv", ["sandbox", "agents"])
    assert cli.main() == 0
    assert os.environ["SBX_TEST_CLI"] == "loaded"
    assert "loaded" not in capsys.readouterr().out
