"""Encryption at rest for the Odoo API keys held by the token store."""

from cryptography.fernet import Fernet, InvalidToken


def generate_master_key() -> str:
    return Fernet.generate_key().decode()


class SecretBox:
    """Fernet (AES-128-CBC + HMAC) with a master key that never lives next to the data."""

    def __init__(self, master_key: str) -> None:
        try:
            self._fernet = Fernet(master_key.encode())
        except ValueError as err:
            raise ValueError("The master key is not a valid Fernet key") from err

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode()).decode()

    def decrypt(self, sealed: str) -> str:
        try:
            return self._fernet.decrypt(sealed.encode()).decode()
        except InvalidToken as err:
            raise ValueError("Cannot decrypt: wrong master key or corrupted data") from err
