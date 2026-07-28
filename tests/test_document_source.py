from __future__ import annotations

import hashlib
import io
import stat
import struct
import zipfile

import pytest

from signaldart.document_source import (
    DocumentSourceError,
    prepare_opendart_document,
)


SUBMISSION_ID = "20260526000523"


def _document_zip(
    name: str,
    content: str | bytes,
    *,
    compression: int = zipfile.ZIP_STORED,
    info: zipfile.ZipInfo | None = None,
) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=compression) as archive:
        archive.writestr(info or name, content)
    return buffer.getvalue()


def _mark_first_member_encrypted(payload: bytes) -> bytes:
    mutated = bytearray(payload)
    local = mutated.index(b"PK\x03\x04")
    flags = struct.unpack_from("<H", mutated, local + 6)[0]
    struct.pack_into("<H", mutated, local + 6, flags | 1)
    central = mutated.index(b"PK\x01\x02")
    flags = struct.unpack_from("<H", mutated, central + 8)[0]
    struct.pack_into("<H", mutated, central + 8, flags | 1)
    return bytes(mutated)


def _valid_xml() -> str:
    return """<?xml version="1.0" encoding="utf-8"?>
    <DOCUMENT><TABLE><TR><TD>회차</TD><TD>20</TD></TR>
    <TR><TD>이사회결의일(결정일)</TD><TD>2026년 05월 26일</TD></TR>
    </TABLE></DOCUMENT>"""


def test_prepares_one_same_receipt_xml_as_pdf() -> None:
    archive = _document_zip(f"{SUBMISSION_ID}.xml", _valid_xml())

    prepared = prepare_opendart_document(archive, SUBMISSION_ID)

    assert prepared.filename == f"{SUBMISSION_ID}.pdf"
    assert prepared.media_type == "application/pdf"
    assert prepared.content.startswith(b"%PDF")
    assert prepared.source_member == f"{SUBMISSION_ID}.xml"
    assert prepared.source_archive_sha256 == hashlib.sha256(archive).hexdigest()


def test_rejects_non_zip_encrypted_and_symlink_members() -> None:
    with pytest.raises(DocumentSourceError, match="ZIP"):
        prepare_opendart_document(b"not a zip", SUBMISSION_ID)

    encrypted = _mark_first_member_encrypted(
        _document_zip(f"{SUBMISSION_ID}.xml", _valid_xml())
    )
    with pytest.raises(DocumentSourceError, match="encrypted"):
        prepare_opendart_document(encrypted, SUBMISSION_ID)

    info = zipfile.ZipInfo(f"{SUBMISSION_ID}.xml")
    info.create_system = 3
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    symlink = _document_zip("", b"target", info=info)
    with pytest.raises(DocumentSourceError, match="symlink"):
        prepare_opendart_document(symlink, SUBMISSION_ID)


@pytest.mark.parametrize(
    "name",
    [
        f"../{SUBMISSION_ID}.xml",
        f"/{SUBMISSION_ID}.xml",
        f"C:/{SUBMISSION_ID}.xml",
    ],
)
def test_rejects_unsafe_member_names(name: str) -> None:
    with pytest.raises(DocumentSourceError, match="unsafe"):
        prepare_opendart_document(_document_zip(name, _valid_xml()), SUBMISSION_ID)


def test_rejects_duplicate_multiple_and_wrong_receipt_members() -> None:
    duplicate_buffer = io.BytesIO()
    with zipfile.ZipFile(duplicate_buffer, "w") as archive:
        archive.writestr(f"{SUBMISSION_ID}.xml", _valid_xml())
        with pytest.warns(UserWarning):
            archive.writestr(f"{SUBMISSION_ID}.xml", _valid_xml())
    with pytest.raises(DocumentSourceError, match="duplicate"):
        prepare_opendart_document(duplicate_buffer.getvalue(), SUBMISSION_ID)

    multiple_buffer = io.BytesIO()
    with zipfile.ZipFile(multiple_buffer, "w") as archive:
        archive.writestr(f"{SUBMISSION_ID}.xml", _valid_xml())
        archive.writestr("other.xml", _valid_xml())
    with pytest.raises(DocumentSourceError, match="one regular"):
        prepare_opendart_document(multiple_buffer.getvalue(), SUBMISSION_ID)

    with pytest.raises(DocumentSourceError, match="same-receipt"):
        prepare_opendart_document(
            _document_zip("20260526000000.xml", _valid_xml()),
            SUBMISSION_ID,
        )


def test_rejects_oversized_high_ratio_and_invalid_utf8(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import signaldart.document_source as subject

    monkeypatch.setattr(subject, "MAX_XML_BYTES", 4)
    with pytest.raises(DocumentSourceError, match="size"):
        prepare_opendart_document(
            _document_zip(f"{SUBMISSION_ID}.xml", b"12345"),
            SUBMISSION_ID,
        )

    monkeypatch.setattr(subject, "MAX_XML_BYTES", 4 * 1024 * 1024)
    high_ratio = _document_zip(
        f"{SUBMISSION_ID}.xml",
        ("회차" + "x" * 100_000).encode(),
        compression=zipfile.ZIP_DEFLATED,
    )
    with pytest.raises(DocumentSourceError, match="ratio"):
        prepare_opendart_document(high_ratio, SUBMISSION_ID)

    with pytest.raises(DocumentSourceError, match="UTF-8"):
        prepare_opendart_document(
            _document_zip(f"{SUBMISSION_ID}.xml", b"\xff\xfe\x00"),
            SUBMISSION_ID,
        )


def test_rejects_xml_without_supported_cb_anchor() -> None:
    with pytest.raises(DocumentSourceError, match="anchor"):
        prepare_opendart_document(
            _document_zip(
                f"{SUBMISSION_ID}.xml",
                "<DOCUMENT><P>unrelated filing text</P></DOCUMENT>",
            ),
            SUBMISSION_ID,
        )


def test_only_merged_context_windows_are_rendered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import signaldart.document_source as subject

    captured: dict[str, str] = {}

    def capture(text: str, submission_id: str) -> bytes:
        captured["text"] = text
        captured["submission_id"] = submission_id
        return b"%PDF captured"

    monkeypatch.setattr(subject, "_render_pdf", capture)
    xml = """<DOCUMENT>
    <P>SECRET-BEFORE</P><P>near-before</P><P>회차</P><P>20</P>
    <P>near-after</P><P>gap-1</P><P>gap-2</P><P>gap-3</P>
    <P>납입일</P><P>2026년 06월 04일</P><P>near-end</P>
    <P>SECRET-AFTER</P>
    </DOCUMENT>"""

    prepared = prepare_opendart_document(
        _document_zip(f"{SUBMISSION_ID}.xml", xml),
        SUBMISSION_ID,
    )

    assert prepared.content == b"%PDF captured"
    assert captured["submission_id"] == SUBMISSION_ID
    assert "회차 | 20" in captured["text"]
    assert "납입일" in captured["text"]
    assert "SECRET-BEFORE" not in captured["text"]
    assert "SECRET-AFTER" not in captured["text"]
    assert captured["text"].count("gap-") < 3
