"""Optional HTTPS (--https): a local certificate authority plus a server certificate.

The CA is created once; install and trust it on the phone (see README). The
server certificate is re-issued whenever the computer's addresses change.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import json
import os
import ssl
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


def _save_key(path: Path, key):
    path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption()))
    if os.name == "posix":
        os.chmod(path, 0o600)


def _load_key(path: Path):
    return serialization.load_pem_private_key(path.read_bytes(), password=None)


def ensure_ca(directory: Path):
    key_p, crt_p = directory / "ca.key", directory / "ca.pem"
    if key_p.exists() and crt_p.exists():
        return _load_key(key_p), x509.load_pem_x509_certificate(crt_p.read_bytes())
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "boardpad local CA"),
                      x509.NameAttribute(NameOID.ORGANIZATION_NAME, "boardpad")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True,
                                         content_commitment=False, key_encipherment=False,
                                         data_encipherment=False, key_agreement=False,
                                         encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .sign(key, hashes.SHA256()))
    _save_key(key_p, key)
    crt_p.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return key, cert


def ensure_server_cert(directory: Path, hostnames, ips) -> tuple:
    """Return (cert_chain_path, key_path), re-issuing if the names changed."""
    ca_key, ca_cert = ensure_ca(directory)
    crt_p, key_p, meta_p = directory / "server.pem", directory / "server.key", directory / "server.json"
    want = {"hosts": sorted(set(hostnames)), "ips": sorted(set(ips))}
    if crt_p.exists() and key_p.exists() and meta_p.exists():
        try:
            meta = json.loads(meta_p.read_text())
            cert = x509.load_pem_x509_certificates(crt_p.read_bytes())[0]
            fresh = cert.not_valid_after_utc - dt.datetime.now(dt.timezone.utc) > dt.timedelta(days=14)
            if meta == want and fresh:
                return crt_p, key_p
        except Exception:
            pass
    key = ec.generate_private_key(ec.SECP256R1())
    now = dt.datetime.now(dt.timezone.utc)
    san = [x509.DNSName(h) for h in want["hosts"]] + [x509.IPAddress(ipaddress.ip_address(i)) for i in want["ips"]]
    cert = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, want["hosts"][0])]))
            .issuer_name(ca_cert.subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(days=1))
            .not_valid_after(now + dt.timedelta(days=396))  # total 397 days: under Apple's limit for TLS server certs
            .add_extension(x509.SubjectAlternativeName(san), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256()))
    _save_key(key_p, key)
    crt_p.write_bytes(cert.public_bytes(serialization.Encoding.PEM) +
                      ca_cert.public_bytes(serialization.Encoding.PEM))
    meta_p.write_text(json.dumps(want))
    return crt_p, key_p


def ssl_context(directory: Path, hostnames, ips) -> ssl.SSLContext:
    crt, key = ensure_server_cert(directory, hostnames, ips)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(str(crt), str(key))
    return ctx


def ca_der(directory: Path) -> bytes:
    _, cert = ensure_ca(directory)
    return cert.public_bytes(serialization.Encoding.DER)
