#!/usr/bin/env python3
"""
Gera um novo par de chaves Ed25519.
Use apenas se precisar rotacionar as chaves (exige redistribuir o app com a nova chave pública).

Após gerar:
1. Atualize _PUBLIC_KEY_B64  em license.py           (vai no app)
2. Atualize _PRIVATE_KEY_B64 em tools/generate_license.py  (fica só com você)
"""
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PrivateFormat, PublicFormat, NoEncryption
import base64

priv = Ed25519PrivateKey.generate()
pub  = priv.public_key()

priv_b64 = base64.b64encode(priv.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())).decode()
pub_b64  = base64.b64encode(pub.public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()

print(f"PRIVATE (tools/generate_license.py): {priv_b64}")
print(f"PUBLIC  (license.py):                {pub_b64}")
