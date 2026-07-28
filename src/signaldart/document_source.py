"""Prepare a bounded PDF transport from one OpenDART document archive."""

from __future__ import annotations

import hashlib
import io
import re
import stat
import zipfile
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import PurePosixPath

from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas


MAX_XML_BYTES = 4 * 1024 * 1024
MAX_COMPRESSION_RATIO = 200
CONTEXT_LINE_RADIUS = 1
SUPPORTED_ANCHORS = (
    "최초제출일",
    "정정 전",
    "정정 후",
    "정정사유",
    "사채의 종류",
    "회차",
    "이사회결의일",
    "납입일",
    "사채만기일",
    "전환청구기간",
    "사채의 권면(전자등록)총액",
    "사채의 권면총액",
    "시설자금",
    "영업양수자금",
    "운영자금",
    "채무상환자금",
    "타법인 증권 취득자금",
    "기타자금",
    "표면이자율",
    "만기이자율",
    "전환가액",
    "원금상환방법",
    "옵션에 관한 사항",
    "담보제공에 관한 사항",
    "발행 대상자명",
    "최대주주(최대출자자)",
)
_SUBMISSION_ID = re.compile(r"^[0-9]{14}$")
_DRIVE_PATH = re.compile(r"^[A-Za-z]:")
_DATE_VALUE = re.compile(
    r"^(?:\|?\s*)?(?:"
    r"[0-9]{4}\s*년\s*[0-9]{1,2}\s*월\s*[0-9]{1,2}\s*일"
    r"|[0-9]{4}-[0-9]{2}-[0-9]{2}"
    r"|[0-9]{4}\s*\.\s*[0-9]{1,2}\s*\.\s*[0-9]{1,2}"
    r")\s*$"
)
_DATE_VALUE_ANCHORS = (
    "최초제출일",
    "이사회결의일",
    "납입일",
    "사채만기일",
)
_MONEY_VALUE_ANCHORS = (
    "사채의 권면(전자등록)총액",
    "사채의 권면총액",
    "시설자금",
    "영업양수자금",
    "운영자금",
    "채무상환자금",
    "타법인 증권 취득자금",
    "기타자금",
    "표면이자율",
    "만기이자율",
    "전환가액",
)
_TEXT_VALUE_ANCHORS = (
    "원금상환방법",
    "옵션에 관한 사항",
    "담보제공에 관한 사항",
)
_WIDE_CONTEXT_ANCHORS = (
    "최대주주(최대출자자)",
)
_BLOCK_TAGS = frozenset(
    {
        "br",
        "caption",
        "div",
        "document",
        "h1",
        "h2",
        "h3",
        "h4",
        "li",
        "p",
        "table",
        "tr",
    }
)


class DocumentSourceError(ValueError):
    """The OpenDART document container is unsafe or unusable."""


@dataclass(frozen=True, slots=True)
class PreparedDocument:
    filename: str
    media_type: str
    content: bytes
    source_archive_sha256: str
    source_member: str


class _SourceTextParser(HTMLParser):
    """Non-networking source-text reader that preserves table boundaries."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.parts: list[str] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        lowered = tag.lower()
        if lowered in _BLOCK_TAGS:
            self.parts.append("\n")
        elif lowered in {"td", "th"}:
            self.parts.append(" | ")

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.lower()
        if lowered in _BLOCK_TAGS or lowered in {"td", "th"}:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def handle_entityref(self, name: str) -> None:
        self.parts.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self.parts.append(f"&#{name};")

    def lines(self) -> list[str]:
        return [
            line.strip()
            for line in "".join(self.parts).splitlines()
            if line.strip()
        ]


def prepare_opendart_document(
    archive_bytes: bytes,
    submission_id: str,
) -> PreparedDocument:
    """Validate one same-receipt XML and render only CB-relevant source windows."""
    if _SUBMISSION_ID.fullmatch(submission_id) is None:
        raise DocumentSourceError("submission_id must be a 14-digit receipt number")
    archive_digest = hashlib.sha256(archive_bytes).hexdigest()
    try:
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
            members = archive.infolist()
            normalized: set[str] = set()
            regular: list[zipfile.ZipInfo] = []
            for member in members:
                safe_name = _safe_member_name(member.filename)
                if safe_name in normalized:
                    raise DocumentSourceError(
                        f"duplicate normalized member: {safe_name}"
                    )
                normalized.add(safe_name)
                mode = member.external_attr >> 16
                file_type = stat.S_IFMT(mode)
                if stat.S_ISLNK(mode):
                    raise DocumentSourceError("document member cannot be a symlink")
                if member.flag_bits & 0x1:
                    raise DocumentSourceError("document member cannot be encrypted")
                if member.is_dir():
                    continue
                if file_type not in {0, stat.S_IFREG}:
                    raise DocumentSourceError(
                        "document member must be a regular file"
                    )
                regular.append(member)

            if len(regular) != 1:
                raise DocumentSourceError(
                    "document archive must contain one regular file"
                )
            member = regular[0]
            expected_member = f"{submission_id}.xml"
            if member.filename != expected_member:
                raise DocumentSourceError(
                    "document archive requires one same-receipt XML member"
                )
            if member.file_size > MAX_XML_BYTES:
                raise DocumentSourceError("document XML exceeds the size limit")
            if member.file_size and (
                member.compress_size == 0
                or member.file_size / member.compress_size
                > MAX_COMPRESSION_RATIO
            ):
                raise DocumentSourceError(
                    "document XML exceeds the compression ratio limit"
                )
            try:
                raw_xml = archive.read(member)
            except RuntimeError as error:
                raise DocumentSourceError(
                    "document member cannot be encrypted"
                ) from error
    except DocumentSourceError:
        raise
    except (zipfile.BadZipFile, OSError, EOFError) as error:
        raise DocumentSourceError("document payload must be a valid ZIP") from error

    if len(raw_xml) != member.file_size or len(raw_xml) > MAX_XML_BYTES:
        raise DocumentSourceError("document XML size is inconsistent")
    try:
        xml_text = raw_xml.decode("utf-8", errors="strict")
    except UnicodeDecodeError as utf8_error:
        try:
            xml_text = raw_xml.decode("cp949", errors="strict")
        except UnicodeDecodeError:
            raise DocumentSourceError(
                "document XML must be strict UTF-8 or CP949"
            ) from utf8_error
    lowered = xml_text.lower()
    if "<!doctype" in lowered or "<!entity" in lowered:
        raise DocumentSourceError("document XML declarations are not supported")

    parser = _SourceTextParser()
    try:
        parser.feed(xml_text)
        parser.close()
    except Exception as error:
        raise DocumentSourceError("document XML text could not be parsed") from error
    selected_text = _selected_context(parser.lines())
    pdf_bytes = _render_pdf(selected_text, submission_id)
    return PreparedDocument(
        filename=f"{submission_id}.pdf",
        media_type="application/pdf",
        content=pdf_bytes,
        source_archive_sha256=archive_digest,
        source_member=member.filename,
    )


def _safe_member_name(name: str) -> str:
    relative = PurePosixPath(name)
    if (
        not name
        or "\\" in name
        or name.startswith("/")
        or _DRIVE_PATH.match(name)
        or relative.is_absolute()
        or not relative.parts
        or ".." in relative.parts
        or relative.as_posix() in {"", "."}
    ):
        raise DocumentSourceError(f"unsafe document member name: {name!r}")
    return relative.as_posix()


def _selected_context(lines: list[str]) -> str:
    body_markers = [
        index
        for index, line in enumerate(lines)
        if re.sub(r"\s+", "", line.strip(" |"))
        == "전환사채권발행결정"
    ]
    body_start = body_markers[-1] if body_markers else 0
    anchor_indices = [
        index
        for index, line in enumerate(lines)
        if (
            index >= body_start
            and any(anchor in line for anchor in SUPPORTED_ANCHORS)
        )
        or "최초제출일" in line
    ]
    if not anchor_indices:
        raise DocumentSourceError("document XML contains no supported CB anchor")
    selected: set[int] = set()
    for index in anchor_indices:
        radius = (
            16
            if any(anchor in lines[index] for anchor in _WIDE_CONTEXT_ANCHORS)
            else CONTEXT_LINE_RADIUS
        )
        start = max(index - radius, 0)
        end = min(index + radius + 1, len(lines))
        selected.update(range(start, end))

    selected_indices = sorted(selected)
    sections: list[str] = []
    previous: int | None = None
    position = 0
    while position < len(selected_indices):
        index = selected_indices[position]
        if previous is not None and index != previous + 1:
            sections.append("--- source window ---")
        line = lines[index]
        next_index = (
            selected_indices[position + 1]
            if position + 1 < len(selected_indices)
            else None
        )
        combined = None
        if next_index == index + 1:
            combined = _inline_source_value(line, lines[next_index])
        if combined is None:
            sections.append(line)
        else:
            sections.append(combined)
            previous = next_index
            position += 2
            continue
        previous = index
        position += 1
    return "\n".join(sections)


def _inline_source_value(label: str, value: str) -> str | None:
    stripped_value = value.strip()
    if "회차" in label and re.fullmatch(r"\|?\s*[0-9]+\s*", stripped_value):
        return f"{label} | {stripped_value.strip(' |')}"
    if (
        any(anchor in label for anchor in _DATE_VALUE_ANCHORS)
        and _DATE_VALUE.fullmatch(stripped_value)
    ):
        return f"{label} | {stripped_value.strip(' |')}"
    if (
        any(anchor in label for anchor in _MONEY_VALUE_ANCHORS)
        and re.fullmatch(
            r"\|?\s*(?:-|[0-9][0-9,]*(?:\.[0-9]+)?%?)\s*",
            stripped_value,
        )
    ):
        return f"{label} | {stripped_value.strip(' |')}"
    if (
        any(anchor in label for anchor in _TEXT_VALUE_ANCHORS)
        and stripped_value.strip(" |")
        and not any(
            anchor in stripped_value
            for anchor in SUPPORTED_ANCHORS
        )
    ):
        return f"{label} | {stripped_value.strip(' |')}"
    return None


def _render_pdf(text: str, submission_id: str) -> bytes:
    output = io.BytesIO()
    # ReportLab 5 exposes the Korean Adobe CID face under this registered name.
    font_name = "HYSMyeongJo-Medium"
    try:
        pdfmetrics.getFont(font_name)
    except KeyError:
        pdfmetrics.registerFont(UnicodeCIDFont(font_name))

    page_width, page_height = A4
    left = 42
    top = page_height - 44
    bottom = 42
    font_size = 9
    leading = 13
    document = canvas.Canvas(
        output,
        pagesize=A4,
        pageCompression=1,
        invariant=1,
    )
    page_number = 1

    def header() -> float:
        document.setFont(font_name, 11)
        document.drawString(
            left,
            top,
            f"SignalDART source excerpt | {submission_id}",
        )
        document.setFont(font_name, font_size)
        return top - 2 * leading

    def footer(number: int) -> None:
        document.setFont(font_name, 8)
        document.drawRightString(
            page_width - left,
            bottom - 12,
            f"page {number}",
        )

    y = header()
    for source_line in text.splitlines():
        for wrapped in _wrap_line(
            source_line,
            font_name,
            font_size,
            page_width - 2 * left,
        ):
            if y < bottom:
                footer(page_number)
                document.showPage()
                page_number += 1
                y = header()
            document.drawString(left, y, wrapped)
            y -= leading
    footer(page_number)
    document.save()
    return output.getvalue()


def _wrap_line(
    line: str,
    font_name: str,
    font_size: int,
    max_width: float,
) -> list[str]:
    if not line:
        return [""]
    wrapped: list[str] = []
    current = ""
    for character in line:
        candidate = current + character
        if current and pdfmetrics.stringWidth(
            candidate, font_name, font_size
        ) > max_width:
            wrapped.append(current)
            current = character
        else:
            current = candidate
    wrapped.append(current)
    return wrapped
