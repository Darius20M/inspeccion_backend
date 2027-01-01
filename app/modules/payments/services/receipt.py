from decimal import Decimal
from io import BytesIO
from typing import Literal
from zoneinfo import ZoneInfo

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen.canvas import Canvas

from app.core.config import BRAND_ASSETS
from app.modules.payments.schemas.payment import CustomerPaymentMovement, CustomerPaymentView


def render_test_receipt(
    payment: CustomerPaymentView, charge: CustomerPaymentMovement, language: Literal["es", "en"] = "es",
) -> bytes:
    def text(spanish: str, english: str) -> str:
        return english if language == "en" else spanish

    title = text("Comprobante de pago de prueba", "Test payment receipt")
    output = BytesIO()
    pdf = Canvas(output, pagesize=A4)
    pdf.setTitle(f"{title} | CHEQUEAO")
    pdf.setAuthor("CHEQUEAO")
    width, height = A4
    left, right = 52, width - 52
    ink, muted = HexColor("#18181B"), HexColor("#55555C")

    pdf.setFillColor(ink)
    pdf.rect(0, height - 146, width, 146, fill=1, stroke=0)
    pdf.drawImage(str(BRAND_ASSETS / "chequeao.png"), left, height - 60, width=116, height=30,
                  preserveAspectRatio=True, anchor="w", mask="auto")
    pdf.setFillColor(HexColor("#FFFFFF"))
    pdf.setFont("Helvetica-Bold", 24)
    pdf.drawString(left, height - 99, title)

    pdf.setFillColor(HexColor("#F5F3EF"))
    pdf.roundRect(left, height - 270, right - left, 90, 16, fill=1, stroke=0)
    pdf.setFillColor(muted)
    pdf.setFont("Helvetica", 12)
    charge_label = (text("Cargo por cancelación", "Cancellation fee") if charge.kind == "cancellation_fee"
                    else text("Cobro de la evaluación", "Inspection charge"))
    pdf.drawString(left + 18, height - 210, charge_label)
    pdf.setFillColor(ink)
    pdf.setFont("Helvetica-Bold", 25)
    pdf.drawString(left + 18, height - 244, _amount(charge.amount_minor, payment.currency))

    method = {"visa": "Visa", "mastercard": "Mastercard", "amex": "American Express", "paypal": "PayPal"}.get(
        payment.method_brand, text("Tarjeta de prueba", "Test card"),
    )
    if payment.method_last4:
        method = f"{method} {text('terminada en', 'ending in')} {payment.method_last4}"
    timezone = ZoneInfo(payment.timezone)
    date_format = text("%d/%m/%Y %H:%M %Z", "%m/%d/%Y %H:%M %Z")
    status = text("Reembolsado", "Refunded") if payment.status == "refunded" else text("Cobrado", "Paid")
    fields = [
        (text("Estado", "Status"), status),
        (text("Fecha del cobro", "Charge date"), charge.created_at.astimezone(timezone).strftime(date_format)),
        (text("Método", "Payment method"), method),
        (text("Referencia", "Reference"), str(payment.reference).upper()),
    ]
    tip = next((movement for movement in payment.movements if movement.kind == "tip"), None)
    if tip is not None:
        fields.extend([
            (text("Propina para el evaluador", "Tip for the evaluator"), _amount(tip.amount_minor, payment.currency)),
            (text("Total cobrado", "Total charged"), _amount(charge.amount_minor + tip.amount_minor, payment.currency)),
        ])
    refunded = next((movement for movement in payment.movements if movement.kind == "refund"), None)
    if refunded is not None:
        fields.extend([
            (text("Importe reembolsado", "Refunded amount"), _amount(refunded.amount_minor, payment.currency)),
            (text("Fecha del reembolso", "Refund date"), refunded.created_at.astimezone(timezone).strftime(date_format)),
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
    pdf.drawString(left, y - 19, text("Documento de prueba. Sin valor fiscal.", "Test document. Not valid for tax purposes."))
    pdf.save()
    return output.getvalue()


def _amount(amount_minor: int, currency: str) -> str:
    return f"{currency} {Decimal(amount_minor).scaleb(-2):,.2f}"
