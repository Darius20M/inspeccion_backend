from typing import Literal

CardIssuer = Literal["banreservas", "popular", "bhd", "scotiabank", "apap", "santa_cruz", "banesco"]
CardTier = Literal["gold"]

DOMINICAN_ISSUER_ALIASES: dict[CardIssuer, tuple[str, ...]] = {
    "banreservas": ("banreservas", "banco de reservas", "banco de reservas de la republica dominicana"),
    "popular": ("banco popular", "banco popular dominicano"),
    "bhd": ("bhd", "bhd leon", "banco bhd", "banco bhd leon", "banco multiple bhd leon", "banco multiple bhd"),
    "scotiabank": ("scotiabank", "scotiabank republica dominicana", "scotiabank dominicana", "the bank of nova scotia"),
    "apap": ("apap", "asociacion popular de ahorros y prestamos"),
    "santa_cruz": ("banco santa cruz", "banco multiple santa cruz"),
    "banesco": ("banesco", "banesco banco multiple", "banesco banco multiple republica dominicana"),
}
