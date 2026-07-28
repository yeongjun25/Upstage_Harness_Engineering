from __future__ import annotations

import os
from pathlib import Path

import pytest

from signaldart.document_ai import UpstageDocumentExtractor
from signaldart.schemas import AiMode, DocumentExtractionRequest


@pytest.mark.integration
def test_real_document_ai_response_validates_canonical_extraction() -> None:
    required = (
        "UPSTAGE_DOCUMENT_AI_URL",
        "UPSTAGE_API_KEY",
        "UPSTAGE_DOCUMENT_PATH",
        "UPSTAGE_DOCUMENT_SUBMISSION_ID",
    )
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        pytest.skip("real Document AI integration requires: " + ", ".join(missing))
    document_path = Path(os.environ["UPSTAGE_DOCUMENT_PATH"])
    if not document_path.is_file():
        pytest.skip("UPSTAGE_DOCUMENT_PATH must point to a real review document")
    request = DocumentExtractionRequest(
        case_id="manual-document-ai-preflight",
        mode=AiMode.PREFER_LIVE,
        submission_id=os.environ["UPSTAGE_DOCUMENT_SUBMISSION_ID"],
        document_path=str(document_path),
        call_required=True,
    )
    adapter = UpstageDocumentExtractor(
        endpoint=os.environ["UPSTAGE_DOCUMENT_AI_URL"],
        api_key=os.environ["UPSTAGE_API_KEY"],
        max_attempts=3,
    )
    extraction = adapter.extract(request)
    assert adapter.adapter_version == "upstage-document-parse-v2"
    assert extraction.submission_id == request.submission_id
    assert extraction.changed_fields or extraction.snapshot_fields
    assert all(
        item.source_page is not None or item.source_section
        for item in [*extraction.changed_fields, *extraction.snapshot_fields]
    )
