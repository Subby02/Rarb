import sys

import pytest

import rarb.__main__ as cli


def run(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["rarb", *args])
    monkeypatch.setattr(sys, "stdout", sys.__stdout__)
    monkeypatch.setattr(sys, "stderr", sys.__stderr__)
    return cli.main()


@pytest.mark.parametrize("args, threshold", [
    ([], 0.5), (["--threshold", "0"], 0), (["watch"], 0.5), (["watch", "--threshold", "0"], 0),
])
def test_plain_run_watches_everything(tmp_path, monkeypatch, args, threshold):
    seen = []
    monkeypatch.setattr(cli, "Store", lambda path: type("S", (), {"close": lambda self: None})())
    monkeypatch.setattr(cli, "watch", lambda cfg, store, key: seen.append(cfg.threshold_pct) or 0)
    config = tmp_path / "config.toml"
    config.write_text("threshold_pct = 0.5", encoding="utf-8")
    if args[:1] == ["watch"]:
        args = [*args, "--config", str(config)]
    else:
        args = ["--config", str(config), *args]
    assert run(monkeypatch, *args) == 0
    assert seen == [threshold]


@pytest.mark.parametrize("option", ["--combos", "--margin", "--direction"])
def test_removed_options(monkeypatch, option):
    with pytest.raises(SystemExit):
        run(monkeypatch, option)
