from __future__ import annotations

import importlib.util
from pathlib import Path


def _load_script():
    path = Path("scripts/collect_fixtures.py")
    spec = importlib.util.spec_from_file_location("collect_fixtures", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cli_requires_explicit_inputs_and_never_uses_a_live_session_by_default(monkeypatch) -> None:
    module = _load_script()
    parser = module.build_parser()
    args = parser.parse_args(
        ["--corp-code", "00123456", "--start", "2026-01-01", "--end", "2026-01-02", "--output-dir", "data/raw"]
    )
    assert args.corp_code == "00123456"
    assert args.api_key_env == "OPENDART_API_KEY"
    assert module.main(args, client_factory=lambda _: None) == 2
