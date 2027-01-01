"""Archivos para la contabilidad de la empresa: Excel con una fila por cita o PDF con los totales."""
from dataclasses import dataclass
from datetime import date
from io import BytesIO
from uuid import UUID
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen.canvas import Canvas
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import BRAND_ASSETS
from app.modules.companies.models.company import Company
from app.modules.companies.services.payouts import withdrawals_between
from app.modules.companies.services.reports import period
from app.modules.requests.repositories.company_payments import payments_between, provider_market

KINDS = {"evaluation": "Evaluación", "cancellation": "Cancelación", "refund": "Reembolso"}
PLACES = {"home": "A domicilio", "center": "En el local"}
MAX_DAYS = 366


@dataclass
class Sheet:
    name: str
    header: list[str]
    rows: list[list]
    widths: list[int]


async def export_sheets(db: AsyncSession, company_id: UUID, start: date, end: date, *, payments: bool, fees: bool,
                        withdrawals: bool) -> tuple[str, str, list[Sheet]]:
    if end < start or (end - start).days > MAX_DAYS:
        raise HTTPException(422, detail={"code": "REPORT_PERIOD_INVALID"})
    if not (payments or fees or withdrawals):
        raise HTTPException(422, detail={"code": "REPORT_EMPTY"})
    company = await db.get_one(Company, company_id)
    provider_id, timezone, currency = await provider_market(db, company_id)
    zone, sheets = ZoneInfo(timezone), []
    since, until = period(start, end, timezone)
    rows = await payments_between(db, provider_id, currency, since, until) if provider_id and (payments or fees) else []
    rows.reverse()
    if payments or fees:
        header = ["Fecha", "Tipo", "Cliente", "Vehículo", "Evaluador", "Lugar"]
        body = [[row.paid_at.astimezone(zone).strftime("%d/%m/%Y"), KINDS[row.kind], row.customer_name,
                 row.vehicle_description or row.service_name or "", row.evaluator.full_name if row.evaluator else "",
                 PLACES.get(row.modality or "", "")] for row in rows]
        if fees:
            header += ["Cobrado al cliente", "Descuento de Chequeao"]
            for line, row in zip(body, rows, strict=True):
                line += [(row.amount_minor + row.commission_minor) / 100, -row.commission_minor / 100]
        header.append(f"Tu ingreso ({currency})")
        for line, row in zip(body, rows, strict=True):
            line.append(row.amount_minor / 100)
        sheets.append(Sheet("Citas y cobros", header, body, [12, 13, 24, 28, 22, 14] + [18] * (len(header) - 6)))
    if withdrawals:
        taken = await withdrawals_between(db, provider_id, currency, since, until) if provider_id else []
        sheets.append(Sheet("Retiros al banco", ["Fecha", "Banco", "Cuenta", "Monto", "Descuento", f"Recibido ({currency})"],
                            [[row.created_at.astimezone(zone).strftime("%d/%m/%Y"), row.bank, f"•••• {row.last4}", row.gross_minor / 100,
                              -row.fee_minor / 100, (row.gross_minor - row.fee_minor) / 100] for row in taken], [12, 26, 14, 16, 14, 18]))
    return company.brand_name, currency, sheets


def totals(sheet: Sheet) -> list:
    """The sum of every column of money, under its rows."""
    return [sum(row[index] for row in sheet.rows) if sheet.rows and isinstance(sheet.rows[0][index], float) else None
            for index in range(len(sheet.header))]


def column(index: int) -> str:
    return chr(65 + index)


def workbook(sheets: list[Sheet]) -> bytes:
    """A plain .xlsx: bold headers, frozen first row and money as numbers the accountant can add up."""
    def cell(row: int, index: int, value, style: int) -> str:
        place = f'{column(index)}{row}'
        if value is None:
            return f'<c r="{place}" s="{style}"/>'
        if isinstance(value, float):
            return f'<c r="{place}" s="{style}"><v>{value:.2f}</v></c>'
        clean = "".join(character for character in str(value) if character >= " ")
        return f'<c r="{place}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{escape(clean)}</t></is></c>'

    def page(sheet: Sheet) -> str:
        lines = [(1, [cell(1, index, value, 1) for index, value in enumerate(sheet.header)])]
        for number, row in enumerate(sheet.rows, 2):
            lines.append((number, [cell(number, index, value, 2 if isinstance(value, float) else 0) for index, value in enumerate(row)]))
        if sheet.rows:
            number = len(sheet.rows) + 2
            sums = ["Total", *totals(sheet)[1:]]
            lines.append((number, [cell(number, index, value, 3) for index, value in enumerate(sums)]))
        widths = "".join(f'<col min="{index}" max="{index}" width="{width}" customWidth="1"/>' for index, width in enumerate(sheet.widths, 1))
        data = "".join(f'<row r="{number}">{"".join(cells)}</row>' for number, cells in lines)
        return (f'{head}<worksheet xmlns="{main}"><sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" '
                f'activePane="bottomLeft" state="frozen"/></sheetView></sheetViews><cols>{widths}</cols><sheetData>{data}</sheetData></worksheet>')

    head = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    office = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    package = "http://schemas.openxmlformats.org/package/2006"
    kind = "application/vnd.openxmlformats-officedocument.spreadsheetml"
    numbers = range(1, len(sheets) + 1)
    files = {
        "[Content_Types].xml": f'{head}<Types xmlns="{package}/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                               f'<Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="{kind}.sheet.main+xml"/>'
                               f'<Override PartName="/xl/styles.xml" ContentType="{kind}.styles+xml"/>'
                               + "".join(f'<Override PartName="/xl/worksheets/sheet{number}.xml" ContentType="{kind}.worksheet+xml"/>' for number in numbers) + "</Types>",
        "_rels/.rels": f'{head}<Relationships xmlns="{package}/relationships"><Relationship Id="rId1" Type="{office}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": f'{head}<workbook xmlns="{main}" xmlns:r="{office}"><sheets>'
                           + "".join(f'<sheet name="{escape(sheet.name)}" sheetId="{number}" r:id="rId{number}"/>' for number, sheet in enumerate(sheets, 1)) + "</sheets></workbook>",
        "xl/_rels/workbook.xml.rels": f'{head}<Relationships xmlns="{package}/relationships">'
                                      + "".join(f'<Relationship Id="rId{number}" Type="{office}/worksheet" Target="worksheets/sheet{number}.xml"/>' for number in numbers)
                                      + f'<Relationship Id="rId{len(sheets) + 1}" Type="{office}/styles" Target="styles.xml"/></Relationships>',
        "xl/styles.xml": f'{head}<styleSheet xmlns="{main}"><fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
                         '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills><borders count="1"><border/></borders>'
                         '<cellStyleXfs count="1"><xf/></cellStyleXfs><cellXfs count="4"><xf/><xf fontId="1" applyFont="1"/><xf numFmtId="4" applyNumberFormat="1"/>'
                         '<xf fontId="1" numFmtId="4" applyFont="1" applyNumberFormat="1"/></cellXfs></styleSheet>',
        **{f"xl/worksheets/sheet{number}.xml": page(sheet) for number, sheet in enumerate(sheets, 1)},
    }
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return output.getvalue()


def summary_pdf(company: str, currency: str, start: date, end: date, sheets: list[Sheet]) -> bytes:
    output = BytesIO()
    pdf = Canvas(output, pagesize=A4)
    pdf.setTitle(f"Reporte de {company} | CHEQUEAO")
    pdf.setAuthor("CHEQUEAO")
    width, height = A4
    left, right = 48, width - 48
    ink, muted, line = HexColor("#1E2025"), HexColor("#5B606B"), HexColor("#E3E5E9")

    def write(x: float, y: float, text: str, size: int = 10, *, bold: bool = False, color=ink, end_at: bool = False, room: float | None = None) -> None:
        font = "Helvetica-Bold" if bold else "Helvetica"
        while room and len(text) > 1 and pdf.stringWidth(text, font, size) > room:
            text = text[:-2].rstrip() + "…"
        pdf.setFont(font, size)
        pdf.setFillColor(color)
        (pdf.drawRightString if end_at else pdf.drawString)(x, y, text)

    def money(value: float) -> str:
        return f"{'- ' if value < 0 else ''}{currency} {abs(value):,.2f}"

    pdf.setFillColor(ink)
    pdf.rect(0, height - 128, width, 128, fill=1, stroke=0)
    pdf.drawImage(str(BRAND_ASSETS / "chequeao.png"), left, height - 52, width=108, height=28, preserveAspectRatio=True, anchor="w", mask="auto")
    write(left, height - 86, company, 20, bold=True, color=HexColor("#FFFFFF"), room=right - left)
    write(left, height - 106, f"Del {start:%d/%m/%Y} al {end:%d/%m/%Y}", 11, color=HexColor("#C9CBD1"))
    y = height - 164
    for sheet in sheets:
        sums = totals(sheet)
        if y < 200:
            pdf.showPage()
            y = height - 60
        write(left, y, sheet.name, 15, bold=True)
        write(right, y, str(len(sheet.rows)), 11, color=muted, end_at=True)
        y -= 26
        for name, value in zip(sheet.header, sums, strict=True):
            if value is None:
                continue
            write(left, y, name.split(" (")[0], 11, color=muted)
            write(right, y, money(value), 11, bold=True, end_at=True)
            y -= 19
        if not sheet.rows:
            write(left, y, "Sin movimientos en este periodo.", 11, color=muted)
            y -= 19
        y -= 6
        # Date, what it was, who and how much: the rest of the columns live in the Excel file.
        for row in sheet.rows:
            if y < 60:
                pdf.showPage()
                y = height - 60
            pdf.setStrokeColor(line)
            pdf.line(left, y + 13, right, y + 13)
            detail = [row[3], row[2]] if sheet.name.startswith("Citas") else [row[1], row[2]]
            write(left, y, row[0], color=muted)
            write(left + 66, y, " · ".join(part for part in detail if part), room=right - left - 190)
            write(right, y, money(row[-1]), end_at=True)
            y -= 20
        y -= 22
    pdf.save()
    return output.getvalue()
