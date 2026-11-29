"""Create the first platform administrator and enqueue email verification."""
import argparse
import asyncio
from getpass import getpass

from pydantic import EmailStr, TypeAdapter, ValidationError
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.db.session import get_engine
from app.integrations.email.client import validate_delivery_settings
from app.modules.auth.repositories.authentication import audit, user_by_email
from app.modules.auth.services.otp import send_account_code
from app.modules.users.models.user import User, UserRole


async def bootstrap(email: str, name: str, password: str) -> None:
    validate_delivery_settings()
    engine = get_engine()
    try:
        async with AsyncSession(engine) as db, db.begin():
            await db.execute(text("SELECT pg_advisory_xact_lock(742014661)"))
            if await db.scalar(select(UserRole.user_id).where(UserRole.role == "PLATFORM_ADMIN").limit(1)):
                raise SystemExit("Ya existe un administrador de plataforma.")
            if await user_by_email(db, email):
                raise SystemExit("Usa un correo que todavía no esté registrado.")
            admin = User(email=email, full_name=name, password_hash=await hash_password(password))
            db.add(admin)
            await db.flush()
            db.add(UserRole(user_id=admin.id, role="PLATFORM_ADMIN", status="active"))
            await send_account_code(db, admin, "verify_email", "bootstrap")
            audit(db, "platform_admin_bootstrap", admin.id)
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", required=True)
    parser.add_argument("--name", required=True)
    args = parser.parse_args()
    name = args.name.strip()
    if not 1 <= len(name) <= 120:
        parser.error("El nombre debe tener entre 1 y 120 caracteres.")
    try:
        email = str(TypeAdapter(EmailStr).validate_python(args.email)).casefold()
    except ValidationError:
        parser.error("El correo es inválido.")
    password = getpass("Contraseña: ")
    if not 12 <= len(password) <= 128 or password != getpass("Repite la contraseña: "):
        parser.error("Las contraseñas deben coincidir y tener entre 12 y 128 caracteres.")
    asyncio.run(bootstrap(email, name, password))
    print("Administrador creado y verificación de correo encolada.")


if __name__ == "__main__":
    main()
