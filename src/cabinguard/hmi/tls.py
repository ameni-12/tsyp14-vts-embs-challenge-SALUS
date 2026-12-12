"""TLS for the phone link, the pairing token and the pairing QR code.

Camera, torch and motion sensors need a secure context, so the page is served over HTTPS.
The laptop keeps a small certificate authority of its own under protocol.keys.state_dir(),
owner-only, made on first start, and issues the server certificate from it. The authority
stays the same when the laptop changes network; only the server certificate is re-issued.

Two clients use it. The Android app is built with the authority's certificate as its trust
anchor (mobile/plugins/withLaptopCa.js), so it validates the link like any TLS client. A
browser does not know the authority and shows a warning once; the user accepts it (see the
start-up text). An iPhone has no per-app trust anchor: there the authority is installed and
trusted for the whole phone, which is why it is limited to local-network addresses (LOCAL_SCOPE)
and cannot vouch for a website even if its key is stolen.
"""

import datetime as dt
import ipaddress
import logging
import os
import secrets
import socket
from collections.abc import Iterable
from pathlib import Path
from typing import TextIO

import segno
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from cabinguard.protocol.keys import state_dir

CERT_NAME = "hmi-cert.pem"
KEY_NAME = "hmi-key.pem"
CA_CERT_NAME = "hmi-ca-cert.pem"  # public: copied into the phone app build
CA_KEY_NAME = "hmi-ca-key.pem"  # secret: never leaves this directory
VALIDITY_DAYS = 365
RENEW_BEFORE_DAYS = 30
CA_VALIDITY_DAYS = 5 * 365  # a new authority means a new app build, so it lives longer
ALWAYS = ("127.0.0.1", "::1")

# Everything the authority may vouch for (X.509 name constraints): private, link-local,
# carrier-NAT (some hotspots) and loopback addresses, and the name "localhost". Nothing else.
LOCAL_SCOPE = tuple(ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "100.64.0.0/10",
    "127.0.0.0/8", "::1/128", "fc00::/7", "fe80::/10",
))

log = logging.getLogger(__name__)


def make_token() -> str:
    """128-bit pairing token, URL-safe (22 characters)."""
    return secrets.token_urlsafe(16)


def pairing_url(host: str, port: int, token: str) -> str:
    """The token sits in the fragment: browsers never send it to the server or its logs."""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"https://{host}:{port}/#{token}"


def print_pairing(url: str, out: TextIO) -> None:
    segno.make(url, error="m").terminal(out=out, compact=True)
    out.write(f"\nScan with the phone, or open: {url}\n")


def lan_addresses() -> list[str]:
    """Best-effort non-loopback IPv4 addresses of this machine. Sends no packet."""
    found: list[str] = []
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.1", 9))  # TEST-NET-1; connect() on UDP only picks a route
        found.append(probe.getsockname()[0])
    except OSError:
        pass
    finally:
        probe.close()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(str(info[4][0]))
    except OSError:
        pass
    result = []
    for address in found:
        ip = ipaddress.ip_address(address)
        if not ip.is_loopback and not ip.is_unspecified and address not in result:
            result.append(address)
    return result


def _write_private(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    os.replace(tmp, path)


def _private_and_valid(cert_path: Path, key_path: Path) -> x509.Certificate | None:
    """The certificate, if both files exist, are owner-only and it is not about to expire."""
    if not (cert_path.exists() and key_path.exists()):
        return None
    for path in (cert_path, key_path):
        if path.stat().st_mode & 0o077:
            return None
    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    except ValueError:
        return None
    remaining = cert.not_valid_after_utc - dt.datetime.now(dt.UTC)
    return cert if remaining >= dt.timedelta(days=RENEW_BEFORE_DAYS) else None


def _pem_key(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def _key_usage(*, signs_certificates: bool) -> x509.KeyUsage:
    return x509.KeyUsage(
        digital_signature=not signs_certificates, key_cert_sign=signs_certificates,
        crl_sign=signs_certificates, content_commitment=False, key_encipherment=False,
        data_encipherment=False, key_agreement=False, encipher_only=False, decipher_only=False,
    )


def coverable(address: str) -> bool:
    """Whether the authority may vouch for this address (it lies in LOCAL_SCOPE)."""
    ip = ipaddress.ip_address(address)
    return any(ip.version == network.version and ip in network for network in LOCAL_SCOPE)


def _scope() -> x509.NameConstraints | None:
    return x509.NameConstraints(
        permitted_subtrees=[*(x509.IPAddress(n) for n in LOCAL_SCOPE), x509.DNSName("localhost")],
        excluded_subtrees=None,
    )


def _has_scope(cert: x509.Certificate) -> bool:
    try:
        ext = cert.extensions.get_extension_for_class(x509.NameConstraints)
    except x509.ExtensionNotFound:
        return _scope() is None
    return ext.critical and ext.value == _scope()


def ensure_authority(directory: Path | None = None) -> tuple[Path, Path]:
    """Return (certificate, key) paths of the laptop's authority, creating it on first use.

    It can sign server certificates and nothing below them (path length 0), and only for the
    addresses in LOCAL_SCOPE. An authority made without that limit is replaced; the Android
    app must then be rebuilt with the new certificate and an iPhone must install it again.
    """
    directory = directory or state_dir()
    cert_path, key_path = directory / CA_CERT_NAME, directory / CA_KEY_NAME
    existing = _private_and_valid(cert_path, key_path)
    if existing is not None and _has_scope(existing):
        return cert_path, key_path

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "SALUS laptop authority")])
    now = dt.datetime.now(dt.UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=CA_VALIDITY_DAYS))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(_key_usage(signs_certificates=True), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
    )
    scope = _scope()
    if scope is not None:
        builder = builder.add_extension(scope, critical=True)
    cert = builder.sign(key, hashes.SHA256())
    _write_private(key_path, _pem_key(key))
    _write_private(cert_path, cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path


def _covers(cert_path: Path, key_path: Path, wanted: set[ipaddress._BaseAddress],
            authority: x509.Certificate) -> bool:
    cert = _private_and_valid(cert_path, key_path)
    if cert is None:
        return False
    try:
        cert.verify_directly_issued_by(authority)
        sans = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except (ValueError, TypeError, InvalidSignature, x509.ExtensionNotFound):
        return False
    return wanted <= set(sans.get_values_for_type(x509.IPAddress))


def ensure_certificate(addresses: Iterable[str], directory: Path | None = None) -> tuple[Path, Path]:
    """Return (cert, key) paths, creating or renewing them if they do not cover `addresses`.

    The certificate is issued by the laptop's authority (ensure_authority) and gets a new key
    each time it is issued.
    """
    directory = directory or state_dir()
    cert_path, key_path = directory / CERT_NAME, directory / KEY_NAME
    ca_cert_path, ca_key_path = ensure_authority(directory)
    authority = x509.load_pem_x509_certificate(ca_cert_path.read_bytes())
    wanted = (*addresses, *ALWAYS)
    for address in wanted:
        if not coverable(address):
            # One name outside the authority's scope makes clients refuse the whole certificate.
            log.warning("%s is not a local-network address: the phone link will not work on it",
                        address)
    ips = {ipaddress.ip_address(a) for a in wanted if coverable(a)}
    if _covers(cert_path, key_path, ips, authority):
        return cert_path, key_path

    authority_key = serialization.load_pem_private_key(ca_key_path.read_bytes(), password=None)
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "CabinGuard phone link")])
    now = dt.datetime.now(dt.UTC)
    san = x509.SubjectAlternativeName(
        [x509.DNSName("localhost"), *(x509.IPAddress(ip) for ip in sorted(ips, key=str))]
    )
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(authority.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=VALIDITY_DAYS))
        .add_extension(san, critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(_key_usage(signs_certificates=False), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(authority.public_key()),
            critical=False,
        )
        .sign(authority_key, hashes.SHA256())
    )
    _write_private(key_path, _pem_key(key))
    _write_private(cert_path, cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path
