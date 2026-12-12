import argparse

from freehand import cli


def test_standalone_update_never_fetches_upstream(capsys, monkeypatch):
    def unexpected(*_args, **_kwargs):
        raise AssertionError("an unpublished source export must not run an installer")

    monkeypatch.setattr(cli.subprocess, "call", unexpected)
    assert cli.cmd_update(argparse.Namespace()) == 2
    result = capsys.readouterr()
    assert "no update feed" in result.err and not result.out
    assert "https://" not in cli.WSL_GUIDANCE
