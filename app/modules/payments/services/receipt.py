from decimal import Decimal
from io import BytesIO
from zoneinfo import ZoneInfo

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen.canvas import Canvas

from app.modules.payments.schemas.payment import CustomerPaymentMovement, CustomerPaymentView


def render_test_receipt(payment: CustomerPaymentView, charge: CustomerPaymentMovement) -> bytes:
    output = BytesIO()
    pdf = Canvas(output, pagesize=A4)
    pdf.setTitle("Comprobante de pago de prueba | CHEQUEAO")
    pdf.setAuthor("Chequeao")
    width, height = A4
    left, right = 52, width - 52
    ink, muted, gold = HexColor("#18181B"), HexColor("#55555C"), HexColor("#FFBC08")

    pdf.setFillColor(ink)
    pdf.rect(0, height - 146, width, 146, fill=1, stroke=0)
    pdf.setFillColor(gold)
    pdf.setFont("Helvetica-Bold", 14)
    pdf.drawString(left, height - 54, "CHEQUEAO")
    pdf.setFillColor(HexColor("#FFFFFF"))
    pdf.setFont("Helvetica-Bold", 24)
    pdf.drawString(left, height - 99, "Comprobante de pago de prueba")

    pdf.setFillColor(HexColor("#F5F3EF"))
    pdf.roundRect(left, height - 270, right - left, 90, 16, fill=1, stroke=0)
    pdf.setFillColor(muted)
    pdf.setFont("Helvetica", 12)
    pdf.drawString(left + 18, height - 210,
                   "Cargo de cancelación simulado" if charge.kind == "cancellation_fee" else "Cobro simulado")
    pdf.setFillColor(ink)
    pdf.setFont("Helvetica-Bold", 25)
    pdf.drawString(left + 18, height - 244, _amount(charge.amount_minor, payment.currency))

    brand = {"visa": "Visa", "mastercard": "Mastercard"}.get(payment.method_brand)
    method = f"{brand} terminada en {payment.method_last4}" if brand and payment.method_last4 else "Tarjeta de prueba"
    timezone = ZoneInfo(payment.timezone)
    fields = [
        ("Estado", "Reembolsado" if payment.status == "refunded" else "Cobrado"),
        ("Fecha del cobro", charge.created_at.astimezone(timezone).strftime("%d/%m/%Y %H:%M %Z")),
        ("Método", method),
        ("Referencia", str(payment.reference).upper()),
    ]
    refunded = next((movement for movement in payment.movements if movement.kind == "refund"), None)
    if refunded is not None:
        fields.extend([
            ("Importe reembolsado", _amount(refunded.amount_minor, payment.currency)),
            ("Fecha del reembolso", refunded.created_at.astimezone(timezone).strftime("%d/%m/%Y %H:%M %Z")),
        ])
    y = height - 314
    for label, value in fields:
        pdf.setFillColor(muted)
        pdf.setFont("Helvetica", 11)
        pdf.drawString(left, y, label)
        pdf.setFillColor(ink)
        pdf.setFont("Helvetica-Bold", 11)
        pdf.drawRightString(right, y, value)
        pdf.setStrokeColor(HexColor("#DFDFDF"))
        pdf.line(left, y - 13, right, y - 13)
        y -= 36

    pdf.setFillColor(muted)
    pdf.setFont("Helvetica", 10)
    pdf.drawString(left, y - 19, "Documento de prueba. Sin valor fiscal.")
    pdf.save()
    return output.getvalue()


def _amount(amount_minor: int, currency: str) -> str:
    return f"{currency} {Decimal(amount_minor).scaleb(-2):,.2f}"
