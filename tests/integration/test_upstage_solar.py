from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from signaldart.schemas import SolarRequest
from signaldart.solar import UpstageSolarGenerator, validate_solar_response


@pytest.mark.integration
def test_real_solar_response_passes_grounding_validation() -> None:
    required = (
        "UPSTAGE_SOLAR_URL",
        "UPSTAGE_API_KEY",
        "UPSTAGE_SOLAR_MODEL",
        "UPSTAGE_SOLAR_REQUEST_PATH",
    )
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        pytest.skip("real Solar integration requires: " + ", ".join(missing))
    if os.environ["UPSTAGE_SOLAR_MODEL"] != "solar-open-2":
        pytest.fail("UPSTAGE_SOLAR_MODEL must be exactly solar-open-2")
    request_path = Path(os.environ["UPSTAGE_SOLAR_REQUEST_PATH"])
    if not request_path.is_file():
        pytest.skip("UPSTAGE_SOLAR_REQUEST_PATH must point to a real request JSON")
    request = SolarRequest.model_validate_json(
        json.dumps(
            json.loads(request_path.read_text(encoding="utf-8")),
            ensure_ascii=False,
        )
    )
    generator = UpstageSolarGenerator(
        endpoint=os.environ["UPSTAGE_SOLAR_URL"],
        api_key=os.environ["UPSTAGE_API_KEY"],
        model=os.environ["UPSTAGE_SOLAR_MODEL"],
        max_attempts=3,
    )

    response = generator.generate(request)

    assert validate_solar_response(response, request).valid is True
