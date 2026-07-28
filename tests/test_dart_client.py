"""dart_client.py에 대한 단위 테스트.

실제 OpenDART 서버를 호출하지 않도록 requests.get을 모두 monkeypatch로 대체한다.
"""

import json

import pytest

from signaldart import dart_client


class _FakeResponse:
    def __init__(self, *, json_body=None, content=b"", status_code=200):
        self._json_body = json_body
        self.content = content
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise dart_client.requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        return self._json_body


@pytest.fixture(autouse=True)
def _api_key(monkeypatch):
    monkeypatch.setenv("OPENDART_API_KEY", "test-key")


@pytest.fixture(autouse=True)
def _raw_data_root(tmp_path, monkeypatch):
    monkeypatch.setattr(dart_client, "_RAW_DATA_ROOT", tmp_path / "data" / "raw")
    return tmp_path


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(dart_client.time, "sleep", lambda _seconds: None)


def test_fetch_disclosures_missing_api_key_raises_config_error(monkeypatch):
    monkeypatch.delenv("OPENDART_API_KEY", raising=False)
    with pytest.raises(dart_client.DartConfigError):
        dart_client.fetch_disclosures("00126380", "20260101", "20260131")


def test_fetch_disclosures_dedupes_across_pages_and_saves_raw(monkeypatch, tmp_path):
    page_1 = {
        "status": "000",
        "message": "정상",
        "page_no": 1,
        "total_page": 2,
        "list": [
            {"rcept_no": "20260710000001", "report_nm": "전환사채권발행결정"},
            {"rcept_no": "20260710000002", "report_nm": "[기재정정]전환사채권발행결정"},
        ],
    }
    page_2 = {
        "status": "000",
        "message": "정상",
        "page_no": 2,
        "total_page": 2,
        "list": [
            # 이전 페이지와 중복된 rcept_no는 제거되어야 한다
            {"rcept_no": "20260710000002", "report_nm": "[기재정정]전환사채권발행결정"},
            {"rcept_no": "20260710000003", "report_nm": "전환사채권발행결정"},
        ],
    }
    responses = [page_1, page_2]

    def fake_get(url, params, timeout):
        assert url == dart_client._DISCLOSURE_LIST_URL
        assert params["last_reprt_at"] == "N"
        return _FakeResponse(json_body=responses[params["page_no"] - 1])

    monkeypatch.setattr(dart_client.requests, "get", fake_get)

    result = dart_client.fetch_disclosures("00126380", "20260101", "20260131")

    assert [item["rcept_no"] for item in result] == [
        "20260710000001",
        "20260710000002",
        "20260710000003",
    ]

    raw_dir = tmp_path / "data" / "raw" / "disclosures"
    meta_files = sorted(raw_dir.glob("*.meta.json"))
    raw_files = [p for p in sorted(raw_dir.glob("*.json")) if p not in meta_files]
    assert len(raw_files) == 2
    assert len(meta_files) == 2
    saved_meta = json.loads(meta_files[0].read_text(encoding="utf-8"))
    assert "crtfc_key" not in saved_meta["request_params"]
    assert saved_meta["request_params"]["corp_code"] == "00126380"
    assert "fetched_at" in saved_meta


def test_fetch_disclosures_no_data_status_returns_empty_list(monkeypatch):
    def fake_get(url, params, timeout):
        return _FakeResponse(
            json_body={"status": "013", "message": "조회된 데이터가 없습니다.", "total_page": 0}
        )

    monkeypatch.setattr(dart_client.requests, "get", fake_get)

    result = dart_client.fetch_disclosures("00126380", "20260101", "20260131")
    assert result == []


def test_fetch_disclosures_retries_then_succeeds_on_transient_status(monkeypatch):
    call_count = {"n": 0}

    def fake_get(url, params, timeout):
        call_count["n"] += 1
        if call_count["n"] < 3:
            return _FakeResponse(json_body={"status": "800", "message": "일시 오류", "total_page": 1})
        return _FakeResponse(
            json_body={
                "status": "000",
                "message": "정상",
                "total_page": 1,
                "list": [{"rcept_no": "20260710000001"}],
            }
        )

    monkeypatch.setattr(dart_client.requests, "get", fake_get)

    result = dart_client.fetch_disclosures("00126380", "20260101", "20260131")
    assert call_count["n"] == 3
    assert len(result) == 1


def test_fetch_disclosures_gives_up_after_retry_count_exhausted(monkeypatch):
    def fake_get(url, params, timeout):
        return _FakeResponse(json_body={"status": "020", "message": "요청 제한"})

    monkeypatch.setattr(dart_client.requests, "get", fake_get)

    with pytest.raises(dart_client.DartAPIError):
        dart_client.fetch_disclosures("00126380", "20260101", "20260131")


def test_fetch_disclosures_unrecoverable_status_fails_immediately(monkeypatch):
    call_count = {"n": 0}

    def fake_get(url, params, timeout):
        call_count["n"] += 1
        return _FakeResponse(json_body={"status": "100", "message": "필드 오류"})

    monkeypatch.setattr(dart_client.requests, "get", fake_get)

    with pytest.raises(dart_client.DartAPIError):
        dart_client.fetch_disclosures("00126380", "20260101", "20260131")
    assert call_count["n"] == 1


def test_fetch_cb_records_returns_list(monkeypatch):
    def fake_get(url, params, timeout):
        assert url == dart_client._CB_ISSUANCE_URL
        return _FakeResponse(
            json_body={
                "status": "000",
                "message": "정상",
                "list": [{"rcept_no": "20260710000001", "bd_fta": "10000000000"}],
            }
        )

    monkeypatch.setattr(dart_client.requests, "get", fake_get)

    result = dart_client.fetch_cb_records("00126380", "20260101", "20260131")
    assert result == [{"rcept_no": "20260710000001", "bd_fta": "10000000000"}]


def test_fetch_financials_returns_list(monkeypatch):
    def fake_get(url, params, timeout):
        assert url == dart_client._FINANCIALS_URL
        assert params["fs_div"] == "CFS"
        return _FakeResponse(
            json_body={
                "status": "000",
                "message": "정상",
                "list": [{"account_id": "ifrs-full_Assets", "thstrm_amount": "1000"}],
            }
        )

    monkeypatch.setattr(dart_client.requests, "get", fake_get)

    result = dart_client.fetch_financials("00126380", "2025", "11011", "CFS")
    assert result == [{"account_id": "ifrs-full_Assets", "thstrm_amount": "1000"}]


def test_download_document_saves_zip_and_returns_path(monkeypatch, tmp_path):
    fake_zip_bytes = b"PK\x03\x04fake-zip-content"

    def fake_get(url, params, timeout):
        assert url == dart_client._DOCUMENT_URL
        assert params["rcept_no"] == "20260710000001"
        return _FakeResponse(content=fake_zip_bytes)

    monkeypatch.setattr(dart_client.requests, "get", fake_get)

    destination = tmp_path / "downloads"
    saved_path = dart_client.download_document("20260710000001", str(destination))

    assert saved_path == str(destination / "20260710000001.zip")
    assert (destination / "20260710000001.zip").read_bytes() == fake_zip_bytes


def test_download_document_xml_error_raises(monkeypatch, tmp_path):
    error_xml = b"<result><status>100</status><message>\xec\x98\xa4\xeb\xa5\x98</message></result>"

    def fake_get(url, params, timeout):
        return _FakeResponse(content=error_xml)

    monkeypatch.setattr(dart_client.requests, "get", fake_get)

    with pytest.raises(dart_client.DartAPIError):
        dart_client.download_document("20260710000001", str(tmp_path / "downloads"))


def test_download_document_no_file_status_returns_none(monkeypatch, tmp_path):
    # 2026-07-28 실제 API로 확인: status 014 = "파일이 존재하지 않습니다" — 013처럼 정상적인
    # "결과 없음"이며 오류가 아니다.
    no_file_xml = b"<result><status>014</status><message>\xed\x8c\x8c\xec\x9d\xbc \xec\x97\x86\xec\x9d\x8c</message></result>"

    def fake_get(url, params, timeout):
        return _FakeResponse(content=no_file_xml)

    monkeypatch.setattr(dart_client.requests, "get", fake_get)

    result = dart_client.download_document("20260710000001", str(tmp_path / "downloads"))

    assert result is None
    assert not (tmp_path / "downloads" / "20260710000001.zip").exists()


# --- handoff_exporter.py 전용 raw bytes 함수 ---


def test_fetch_disclosure_pages_raw_returns_exact_bytes_per_page(monkeypatch):
    page_1_body = {"status": "000", "message": "정상", "page_no": 1, "total_page": 2, "list": []}
    page_2_body = {"status": "000", "message": "정상", "page_no": 2, "total_page": 2, "list": []}
    page_1_bytes = json.dumps(page_1_body).encode("utf-8")
    page_2_bytes = json.dumps(page_2_body).encode("utf-8")

    def fake_get(url, params, timeout):
        body = page_1_body if params["page_no"] == 1 else page_2_body
        raw = page_1_bytes if params["page_no"] == 1 else page_2_bytes
        return _FakeResponse(json_body=body, content=raw)

    monkeypatch.setattr(dart_client.requests, "get", fake_get)

    pages = dart_client.fetch_disclosure_pages_raw("00126380", "20260101", "20260131")

    assert pages == [page_1_bytes, page_2_bytes]


def test_fetch_cb_records_raw_returns_exact_bytes(monkeypatch):
    body = {"status": "000", "message": "정상", "list": [{"rcept_no": "1"}]}
    raw = json.dumps(body).encode("utf-8")

    def fake_get(url, params, timeout):
        return _FakeResponse(json_body=body, content=raw)

    monkeypatch.setattr(dart_client.requests, "get", fake_get)

    result = dart_client.fetch_cb_records_raw("00126380", "20260101", "20260131")

    assert result == raw


def test_fetch_financials_raw_returns_exact_bytes(monkeypatch):
    body = {"status": "000", "message": "정상", "list": [{"account_id": "ifrs-full_Assets"}]}
    raw = json.dumps(body).encode("utf-8")

    def fake_get(url, params, timeout):
        return _FakeResponse(json_body=body, content=raw)

    monkeypatch.setattr(dart_client.requests, "get", fake_get)

    result = dart_client.fetch_financials_raw("00126380", "2025", "11011", "CFS")

    assert result == raw
