"""The same content in the format of each Wallet."""
from html import escape
from uuid import UUID

from app.core.config import get_settings
from app.modules.wallet.models.wallet import WalletPass
from app.modules.wallet.services.art import APPLE_SIZES, GOOGLE_SIZE, compose, mark, png, wordmark
from app.modules.wallet.services.content import Content
from app.modules.wallet.services.tokens import apple_token, qr_token

BACKGROUND, LABELS = "#111214", "rgb(169, 171, 179)"
DESCRIPTIONS = {"vehicle": "Tarjeta de tu vehículo", "evaluator": "Perfil de evaluador", "company": "Perfil de empresa"}


def api_url(path: str) -> str:
    return str(get_settings().wallet_api_origin).rstrip("/") + "/api/v1/wallet" + path


def apple_document(card: WalletPass, content: Content) -> dict:
    fields = [{"key": f"field{index}", "label": label, "value": value} for index, (label, value) in enumerate(content.fields)]
    fields[-1]["textAlignment"] = "PKTextAlignmentRight"
    if content.kind == "vehicle" and not content.retired and content.fields[1][1] in ("Al día", "Vencido"):
        # The only change worth an alert on the lock screen.
        fields[1]["changeMessage"] = "Próximo cuidado: %@"
    back = [{"key": f"link{index}", "label": link.title, "value": link.detail,
             "attributedValue": f'<a href="{escape(link.url, quote=True)}">{escape(link.detail)}</a>'}
            for index, link in enumerate(content.links)]
    back += [{"key": f"detail{index}", "label": label, "value": value} for index, (label, value) in enumerate(content.details)]
    if content.retired:
        back = [{"key": "retired", "label": "Tarjeta retirada", "value": content.retired}]
    document = {
        "formatVersion": 1, "passTypeIdentifier": get_settings().apple_wallet_pass_type_id,
        "teamIdentifier": get_settings().apple_wallet_team_id, "organizationName": "CHEQUEAO",
        "serialNumber": str(card.id), "description": DESCRIPTIONS[content.kind],
        "webServiceURL": api_url("/apple"), "authenticationToken": apple_token(card.id),
        "backgroundColor": "rgb(17, 18, 20)", "foregroundColor": "rgb(255, 255, 255)", "labelColor": LABELS,
        # The card opens a report: forwarding it from Wallet would hand it over unnoticed.
        "sharingProhibited": content.kind == "vehicle",
        "storeCard": {
            "headerFields": [{"key": "header", "label": content.header[0], "value": content.header[1],
                              "textAlignment": "PKTextAlignmentRight"}],
            "primaryFields": [{"key": "name", "label": content.subtitle, "value": content.name}],
            "secondaryFields": fields, "backFields": back,
        },
    }
    if content.retired:
        document["voided"] = True
    else:
        document["barcodes"] = [{"format": "PKBarcodeFormatQR", "message": content.code_url,
                                 "messageEncoding": "iso-8859-1", "altText": content.scan}]
    return document


def apple_images(content: Content) -> dict[str, bytes]:
    strip = compose(content.art, APPLE_SIZES["strip@3x.png"])
    images = {name: png(strip if size == strip.size else strip.resize(size)) for name, size in APPLE_SIZES.items()}
    for factor, suffix in ((1, ""), (2, "@2x"), (3, "@3x")):
        images[f"icon{suffix}.png"] = mark(29 * factor, circle_background=BACKGROUND)
        images[f"logo{suffix}.png"] = wordmark(32 * factor)
    return images


def google_banner(content: Content) -> bytes:
    return png(compose(content.art, GOOGLE_SIZE, banner=True))


def text(value: str) -> dict:
    return {"defaultValue": {"language": "es", "value": value}}


def image(url: str, description: str) -> dict:
    return {"sourceUri": {"uri": url}, "contentDescription": text(description)}


def google_class(content: Content) -> dict:
    names = ("startItem", "middleItem", "endItem")
    cells = {name: {"firstValue": {"fields": [{"fieldPath": f"object.textModulesData['field{index}']"}]}}
             for index, name in enumerate(names[:len(content.fields)] if len(content.fields) == 3 else ("startItem", "endItem"))}
    row = {"threeItems": cells} if len(content.fields) == 3 else {"twoItems": cells}
    return {"id": f"{get_settings().google_wallet_issuer_id}.chequeao_{content.kind}_{len(content.fields)}",
            "classTemplateInfo": {"cardTemplateOverride": {"cardRowTemplateInfos": [row]}}}


def google_object(card_id: UUID, content: Content) -> dict:
    modules = [{"id": f"field{index}", "header": label, "body": value} for index, (label, value) in enumerate(content.fields)]
    modules += [{"id": f"detail{index}", "header": label, "body": value} for index, (label, value) in enumerate(content.details)]
    modules.append({"id": "header", "header": content.header[0], "body": content.header[1]})
    if content.retired:
        modules.append({"id": "retired", "header": "Tarjeta retirada", "body": content.retired})
    picture = api_url(f"/art/{qr_token(card_id)}.png?v={content.digest()[:12]}")
    result = {
        "id": f"{get_settings().google_wallet_issuer_id}.{card_id.hex}", "classId": google_class(content)["id"],
        "state": "INACTIVE" if content.retired else "ACTIVE", "hexBackgroundColor": BACKGROUND,
        "cardTitle": text("CHEQUEAO"), "subheader": text(content.subtitle), "header": text(content.name),
        "logo": image(api_url("/logo.png"), "CHEQUEAO"), "heroImage": image(picture, content.name),
        "textModulesData": modules,
        "linksModuleData": {"uris": [{"id": f"link{index}", "uri": link.url, "description": link.title}
                                     for index, link in enumerate(content.links)]},
    }
    if content.code_url:
        result["barcode"] = {"type": "QR_CODE", "value": content.code_url, "alternateText": content.scan}
    return result
