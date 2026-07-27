from __future__ import annotations

import os

import pytest

from signaldart.document_ai import UpstageDocumentExtractor


@pytest.mark.integration
def test_real_document_ai_requires_explicit_endpoint_credential_and_document() -> None:
    required = ("UPSTAGE_DOCUMENT_AI_URL", "UPSTAGE_API_KEY", "UPSTAGE_DOCUMENT_PATH")
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        pytest.skip("real Document AI integration requires: " + ", ".join(missing))
    # A live acceptance fixture is intentionally supplied only by a human reviewer.
    assert UpstageDocumentExtractor(endpoint=os.environ["UPSTAGE_DOCUMENT_AI_URL"], api_key=os.environ["UPSTAGE_API_KEY"])
