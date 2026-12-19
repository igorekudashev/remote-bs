"""Pin the server certificate before sending a random 128-bit client secret."""
from base64 import urlsafe_b64encode
from datetime import datetime, timezone
from hashlib import sha256
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
import secrets
import ssl
import sys
import tempfile

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec

LOCAL = (Path(sys.executable).resolve().parents[2] if getattr(sys, "frozen", False)
         else Path(__file__).resolve().parents[1]) / ".local/stream"
NETWORKS = tuple(map(IPv4Network, ("127.0.0.0/8", "192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12")))


def private(ip):
    try:
        return any(IPv4Address(ip) in subnet for subnet in NETWORKS)
    except ValueError:
        return False


def identity(path=LOCAL/"server.pem"):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        key = ec.generate_private_key(ec.SECP256R1())
        subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Pixel Stream")])
        cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
                .serial_number(x509.random_serial_number()).public_key(key.public_key())
                .not_valid_before(datetime(2020,1,1,tzinfo=timezone.utc))
                .not_valid_after(datetime(2045,1,1,tzinfo=timezone.utc)).sign(key, hashes.SHA256()))
        with path.open("xb") as out:
            out.write(cert.public_bytes(ser.Encoding.PEM))
            out.write(key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))
    cert = x509.load_pem_x509_certificate(path.read_bytes())
    pin = sha256(cert.public_bytes(ser.Encoding.DER)).digest()[:16]
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_cert_chain(str(path))
    return ctx, pin


def credentials(lab=False, renew=False):
    if lab:
        with tempfile.TemporaryDirectory(dir=LOCAL) as directory:
            ctx, pin = identity(Path(directory) / "lab.pem")
        token = secrets.token_bytes(16)
    else:
        ctx, pin = identity()
        path = LOCAL/"device.key"
        if renew or not path.exists():
            path.write_bytes(secrets.token_bytes(16))
        token = path.read_bytes()
        if len(token) != 16:
            raise ValueError("Invalid pairing secret. Use --renew")
    code = urlsafe_b64encode(pin + token).decode("ascii").rstrip("=")
    if not lab:
        (LOCAL/"pair.txt").write_text(code, encoding="ascii")
    return ctx, token, code
