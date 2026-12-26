"""The key an app signs in with."""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .errors import ConfigurationError


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


class AppKey:
    """An Ed25519 key pair. Kopexa only ever gets :attr:`public_jwk`."""

    __slots__ = ("_key", "_x")

    def __init__(self, key: Ed25519PrivateKey) -> None:
        self._key = key
        self._x = b64url(key.public_key().public_bytes_raw())

    @classmethod
    def generate(cls) -> AppKey:
        return cls(Ed25519PrivateKey.generate())

    @classmethod
    def load(cls, key: AppKey | Ed25519PrivateKey | str | bytes) -> AppKey:
        """Takes a key object or an unencrypted PKCS#8 PEM."""
        if isinstance(key, AppKey):
            return key
        if isinstance(key, Ed25519PrivateKey):
            return cls(key)
        if not isinstance(key, str | bytes):
            raise ConfigurationError("private_key is neither a PEM nor an Ed25519 key")
        problem = "private_key is not a private key in PEM form"
        loaded: object = None
        try:
            pem = key.encode() if isinstance(key, str) else key
            loaded = serialization.load_pem_private_key(pem, password=None)
        except TypeError:
            problem = "private_key is encrypted; pass it decrypted"
        except (ValueError, UnsupportedAlgorithm):
            pass
        if isinstance(loaded, Ed25519PrivateKey):
            return cls(loaded)
        if loaded is not None:
            problem = "private_key is not an Ed25519 key"
        # Raised out here, so that no other exception hangs on to the key.
        raise ConfigurationError(problem)

    @property
    def private_pem(self) -> str:
        """The private key as PKCS#8 PEM. Store it encrypted, never log it."""
        return self._key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode("ascii")

    @property
    def public_jwk(self) -> dict[str, str]:
        return {"crv": "Ed25519", "kty": "OKP", "x": self._x}

    @property
    def key_id(self) -> str:
        """The ``kid`` Kopexa gives this key: its RFC 7638 thumbprint."""
        canonical = json.dumps(self.public_jwk, separators=(",", ":"), sort_keys=True)
        return b64url(hashlib.sha256(canonical.encode()).digest())

    @property
    def fingerprint(self) -> str:
        """As Kopexa shows it, for comparing by eye: ``SHA256:...``."""
        der = self._key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        return "SHA256:" + base64.b64encode(hashlib.sha256(der).digest()).rstrip(b"=").decode()

    def sign_jwt(self, header: dict[str, Any], claims: dict[str, Any]) -> str:
        parts = [
            b64url(json.dumps(part, separators=(",", ":")).encode())
            for part in ({"alg": "EdDSA", **header}, claims)
        ]
        signing_input = ".".join(parts)
        return f"{signing_input}.{b64url(self._key.sign(signing_input.encode()))}"

    def __repr__(self) -> str:
        return f"<AppKey {self.fingerprint}>"

    def __reduce__(self) -> str:
        raise TypeError("an AppKey cannot be pickled; store private_pem encrypted instead")
