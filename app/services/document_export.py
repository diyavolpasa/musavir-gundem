# XML sabitleri okunabilir kalmaları için OpenXML satırlarını bölmeden tutulur.
# ruff: noqa: E501

from __future__ import annotations

import csv
import io
import zipfile
from collections.abc import Sequence
from datetime import UTC, datetime
from html import escape
from zoneinfo import ZoneInfo

from app.db.models import Document, Source

HEADERS = (
    "Yayın tarihi",
    "Kaynak",
    "Öncelik",
    "Kategori",
    "Başlık",
    "Kısa açıklama",
    "Bağlantı",
    "Toplanma zamanı",
)
ISTANBUL = ZoneInfo("Europe/Istanbul")


def export_csv(rows: Sequence[tuple[Document, Source]]) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, delimiter=";", lineterminator="\r\n")
    writer.writerow(HEADERS)
    for document, source in rows:
        writer.writerow(
            (
                _display_datetime(document.published_at),
                _safe_text(source.name),
                _safe_text(source.priority),
                _safe_text(source.category),
                _safe_text(document.title),
                _safe_text(document.summary_one_line or ""),
                _safe_text(document.url),
                _display_datetime(document.fetched_at),
            )
        )
    return stream.getvalue().encode("utf-8-sig")


def export_xlsx(rows: Sequence[tuple[Document, Source]]) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", _content_types())
        archive.writestr("_rels/.rels", _root_relationships())
        archive.writestr("docProps/app.xml", _app_properties())
        archive.writestr("docProps/core.xml", _core_properties())
        archive.writestr("xl/workbook.xml", _workbook())
        archive.writestr("xl/_rels/workbook.xml.rels", _workbook_relationships())
        archive.writestr("xl/styles.xml", _styles())
        archive.writestr("xl/worksheets/sheet1.xml", _worksheet(rows))
    return output.getvalue()


def _worksheet(rows: Sequence[tuple[Document, Source]]) -> str:
    xml_rows = [_row_xml(1, list(HEADERS), header=True)]
    for index, (document, source) in enumerate(rows, start=2):
        values: list[object] = [
            document.published_at,
            source.name,
            source.priority,
            source.category,
            document.title,
            document.summary_one_line or "",
            document.url,
            document.fetched_at,
        ]
        xml_rows.append(_row_xml(index, values))
    last_row = max(1, len(rows) + 1)
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<dimension ref="A1:H{last_row}"/>'
        '<sheetViews><sheetView workbookViewId="0" showGridLines="0">'
        '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
        '</sheetView></sheetViews>'
        '<cols><col min="1" max="1" width="20" customWidth="1"/>'
        '<col min="2" max="2" width="34" customWidth="1"/>'
        '<col min="3" max="4" width="14" customWidth="1"/>'
        '<col min="5" max="5" width="58" customWidth="1"/>'
        '<col min="6" max="6" width="72" customWidth="1"/>'
        '<col min="7" max="7" width="55" customWidth="1"/>'
        '<col min="8" max="8" width="20" customWidth="1"/></cols>'
        f'<sheetData>{"".join(xml_rows)}</sheetData>'
        f'<autoFilter ref="A1:H{last_row}"/>'
        '<pageMargins left="0.3" right="0.3" top="0.5" bottom="0.5" header="0.2" footer="0.2"/>'
        '</worksheet>'
    )


def _row_xml(row_number: int, values: list[object], *, header: bool = False) -> str:
    cells: list[str] = []
    for column_index, value in enumerate(values, start=1):
        reference = f"{_column_name(column_index)}{row_number}"
        if isinstance(value, datetime):
            serial = _excel_serial(_local_datetime(value))
            cells.append(f'<c r="{reference}" s="2"><v>{serial:.10f}</v></c>')
        else:
            style = 1 if header else 3 if column_index in {5, 6, 7} else 0
            content = escape(str(value), quote=False)
            cells.append(
                f'<c r="{reference}" s="{style}" t="inlineStr"><is><t xml:space="preserve">'
                f"{content}</t></is></c>"
            )
    height = ' ht="28" customHeight="1"' if header else ""
    return f'<row r="{row_number}"{height}>{"".join(cells)}</row>'


def _excel_serial(value: datetime) -> float:
    if value.tzinfo is not None:
        value = value.astimezone(UTC).replace(tzinfo=None)
    epoch = datetime(1899, 12, 30)
    seconds = (value - epoch).total_seconds()
    return seconds / 86_400


def _column_name(index: int) -> str:
    result = ""
    while index:
        index, remainder = divmod(index - 1, 26)
        result = chr(65 + remainder) + result
    return result


def _display_datetime(value: datetime | None) -> str:
    if value is None:
        return ""
    return _local_datetime(value).strftime("%d.%m.%Y %H:%M")


def _local_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(ISTANBUL).replace(tzinfo=None)


def _safe_text(value: str) -> str:
    # Excel/LibreOffice CSV formül enjeksiyonunu engeller.
    if value.startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def _content_types() -> str:
    return '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>
<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>
</Types>'''


def _root_relationships() -> str:
    return '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>
<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>
</Relationships>'''


def _workbook() -> str:
    return '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
<sheets><sheet name="Gündem Kayıtları" sheetId="1" r:id="rId1"/></sheets>
</workbook>'''


def _workbook_relationships() -> str:
    return '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>'''


def _styles() -> str:
    return '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
<numFmts count="1"><numFmt numFmtId="164" formatCode="dd.mm.yyyy hh:mm"/></numFmts>
<fonts count="2"><font><sz val="10"/><name val="Arial"/></font><font><b/><color rgb="FFFFFFFF"/><sz val="10"/><name val="Arial"/></font></fonts>
<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FF144B3B"/><bgColor indexed="64"/></patternFill></fill></fills>
<borders count="2"><border/><border><bottom style="thin"><color rgb="FFD9E2DE"/></bottom></border></borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="4"><xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyAlignment="1"><alignment vertical="center"/></xf><xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyAlignment="1"><alignment horizontal="center" vertical="center"/></xf><xf numFmtId="164" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyAlignment="1"><alignment vertical="center"/></xf><xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf></cellXfs>
<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>'''


def _core_properties() -> str:
    created = datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    return f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><dc:creator>Müşavir Gündem</dc:creator><cp:lastModifiedBy>Müşavir Gündem</cp:lastModifiedBy><dcterms:created xsi:type="dcterms:W3CDTF">{created}</dcterms:created></cp:coreProperties>'''


def _app_properties() -> str:
    return '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties" xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes"><Application>Müşavir Gündem</Application></Properties>'''
