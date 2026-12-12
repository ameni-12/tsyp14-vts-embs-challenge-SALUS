"""Self-signed certificate for the phone page: created once, owner-only, covers the LAN address."""

import ipaddress
import stat

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec

from cabinguard.hmi.tls import ensure_certificate, pairing_url
from cabinguard.protocol.keys import state_dir


def _sans(cert_path):
    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    return cert, set(ext.get_values_for_type(x509.IPAddress)), set(ext.get_values_for_type(x509.DNSName))


def test_certificate_is_ecdsa_and_covers_lan_and_localhost():
    cert_path, _ = ensure_certificate(["192.168.1.20"])
    cert, ips, names = _sans(cert_path)
    assert isinstance(cert.public_key(), ec.EllipticCurvePublicKey)
    assert ipaddress.ip_address("192.168.1.20") in ips
    assert ipaddress.ip_address("127.0.0.1") in ips
    assert "localhost" in names
    assert cert_path.parent == state_dir()


def test_certificate_files_are_owner_only():
    cert_path, key_path = ensure_certificate(["192.168.1.20"])
    for path in (cert_path, key_path):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_certificate_is_reused_when_addresses_are_covered():
    cert_path, _ = ensure_certificate(["192.168.1.20"])
    first = cert_path.read_bytes()
    ensure_certificate(["192.168.1.20"])
    assert cert_path.read_bytes() == first


def test_certificate_is_renewed_when_laptop_address_changes():
    cert_path, _ = ensure_certificate(["192.168.1.20"])
    ensure_certificate(["10.0.0.5"])
    _, ips, _ = _sans(cert_path)
    assert ipaddress.ip_address("10.0.0.5") in ips


def test_pairing_url_puts_token_in_fragment():
    assert pairing_url("192.168.1.20", 8443, "abc") == "https://192.168.1.20:8443/#abc"


def test_pairing_url_brackets_ipv6():
    assert pairing_url("fe80::1", 8443, "abc") == "https://[fe80::1]:8443/#abc"


def test_key_matches_certificate():
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    cert_path, key_path = ensure_certificate(["192.168.1.20"])
    cert, _, _ = _sans(cert_path)
    key = load_pem_private_key(key_path.read_bytes(), password=None)
    assert key.public_key().public_numbers() == cert.public_key().public_numbers()


def test_loose_permissions_force_a_new_key():
    _, key_path = ensure_certificate(["192.168.1.20"])
    old = key_path.read_bytes()
    key_path.chmod(0o644)
    ensure_certificate(["192.168.1.20"])
    assert key_path.read_bytes() != old
    assert stat.S_IMODE(key_path.stat().st_mode) == 0o600


def test_token_is_128_bits_url_safe():
    from cabinguard.hmi.tls import make_token

    token = make_token()
    assert len(token) == 22
    assert make_token() != token
    assert all(c.isalnum() or c in "-_" for c in token)


def test_qr_code_is_printed_with_the_url():
    import io

    from cabinguard.hmi.tls import print_pairing

    out = io.StringIO()
    print_pairing("https://192.168.1.20:8443/#abc", out)
    text = out.getvalue()
    assert "https://192.168.1.20:8443/#abc" in text
    assert len(text.splitlines()) > 10


def test_lan_addresses_are_ip_literals_without_loopback():
    from cabinguard.hmi.tls import lan_addresses

    for address in lan_addresses():
        ip = ipaddress.ip_address(address)
        assert not ip.is_loopback


# --- The laptop's own certificate authority: what the phone app is built to trust ---------------


def _load(path):
    return x509.load_pem_x509_certificate(path.read_bytes())


def _verify_as_app(ca_path, cert_path, address):
    """Validate the way a client that trusts only the laptop's authority does."""
    from cryptography.x509.verification import PolicyBuilder, Store

    verifier = (
        PolicyBuilder()
        .store(Store([_load(ca_path)]))
        .build_server_verifier(x509.IPAddress(ipaddress.ip_address(address)))
    )
    return verifier.verify(_load(cert_path), [])


def test_authority_is_a_ca_that_signs_only_server_certificates():
    from cabinguard.hmi.tls import ensure_authority

    ca_path, _ = ensure_authority()
    ca = _load(ca_path)
    constraints = ca.extensions.get_extension_for_class(x509.BasicConstraints)
    assert constraints.critical and constraints.value.ca and constraints.value.path_length == 0
    usage = ca.extensions.get_extension_for_class(x509.KeyUsage).value
    assert usage.key_cert_sign and not usage.digital_signature
    assert ca.subject == ca.issuer
    assert ca_path.parent == state_dir()


def test_authority_files_are_owner_only():
    from cabinguard.hmi.tls import ensure_authority

    for path in ensure_authority():
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_authority_is_created_once():
    from cabinguard.hmi.tls import ensure_authority

    ca_path, ca_key_path = ensure_authority()
    first = (ca_path.read_bytes(), ca_key_path.read_bytes())
    assert (ensure_authority()[0].read_bytes(), ensure_authority()[1].read_bytes()) == first


def test_certificate_is_issued_by_the_authority_and_is_not_a_ca():
    from cabinguard.hmi.tls import ensure_authority

    cert_path, _ = ensure_certificate(["192.168.1.20"])
    cert = _load(cert_path)
    cert.verify_directly_issued_by(_load(ensure_authority()[0]))
    assert not cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca


def test_app_that_trusts_only_the_authority_accepts_the_lan_address():
    from cabinguard.hmi.tls import ensure_authority

    cert_path, _ = ensure_certificate(["192.168.1.20"])
    _verify_as_app(ensure_authority()[0], cert_path, "192.168.1.20")


def test_app_refuses_an_address_the_certificate_does_not_cover():
    import pytest
    from cryptography.x509.verification import VerificationError

    from cabinguard.hmi.tls import ensure_authority

    cert_path, _ = ensure_certificate(["192.168.1.20"])
    with pytest.raises(VerificationError):
        _verify_as_app(ensure_authority()[0], cert_path, "192.168.1.99")


def test_authority_stays_the_same_when_the_laptop_address_changes():
    """The app is built with the authority inside it: a new network must not need a new app."""
    from cabinguard.hmi.tls import ensure_authority

    ensure_certificate(["192.168.1.20"])
    ca_path, _ = ensure_authority()
    before = ca_path.read_bytes()
    cert_path, _ = ensure_certificate(["10.0.0.5"])
    assert ca_path.read_bytes() == before
    _verify_as_app(ca_path, cert_path, "10.0.0.5")


def test_certificate_from_an_older_authority_is_replaced():
    """Also covers the self-signed certificate made before the authority existed."""
    from cabinguard.hmi.tls import ensure_authority

    cert_path, _ = ensure_certificate(["192.168.1.20"])
    old = cert_path.read_bytes()
    for path in ensure_authority():
        path.unlink()
    cert_path, _ = ensure_certificate(["192.168.1.20"])
    assert cert_path.read_bytes() != old
    _verify_as_app(ensure_authority()[0], cert_path, "192.168.1.20")


def test_authority_with_loose_permissions_is_replaced():
    from cabinguard.hmi.tls import ensure_authority

    _, ca_key_path = ensure_authority()
    old = ca_key_path.read_bytes()
    ca_key_path.chmod(0o644)
    _, ca_key_path = ensure_authority()
    assert ca_key_path.read_bytes() != old
    assert stat.S_IMODE(ca_key_path.stat().st_mode) == 0o600


# --- The authority is limited to local-network addresses ----------------------------------------
# On an iPhone it has to be trusted for the whole phone, so it must be useless for anything else.


def _signed_by_authority(san):
    """A server certificate signed with the laptop authority's key, as a thief of that key could."""
    import datetime as dt

    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.serialization import load_pem_private_key
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    from cabinguard.hmi.tls import ensure_authority

    ca_path, ca_key_path = ensure_authority()
    ca = _load(ca_path)
    ca_key = load_pem_private_key(ca_key_path.read_bytes(), password=None)
    key = ec.generate_private_key(ec.SECP256R1())
    now = dt.datetime.now(dt.UTC)
    return (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "rogue")]))
        .issuer_name(ca.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=30))
        .add_extension(x509.SubjectAlternativeName([san]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca.public_key()), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )


def _client_accepts(cert, subject):
    from cryptography.x509.verification import PolicyBuilder, Store, VerificationError

    from cabinguard.hmi.tls import ensure_authority

    verifier = PolicyBuilder().store(Store([_load(ensure_authority()[0])])).build_server_verifier(subject)
    try:
        verifier.verify(cert, [])
    except VerificationError:
        return False
    return True


def test_authority_names_the_local_network_as_its_only_scope():
    from cabinguard.hmi.tls import ensure_authority

    ca = _load(ensure_authority()[0])
    ext = ca.extensions.get_extension_for_class(x509.NameConstraints)
    assert ext.critical
    assert ext.value.excluded_subtrees is None
    permitted = ext.value.permitted_subtrees
    networks = {s.value for s in permitted if isinstance(s, x509.IPAddress)}
    for private in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8"):
        assert ipaddress.ip_network(private) in networks
    assert all(n.is_private or n.is_link_local or n.is_loopback
               or n == ipaddress.ip_network("100.64.0.0/10") for n in networks)
    assert [s.value for s in permitted if isinstance(s, x509.DNSName)] == ["localhost"]


def test_stolen_authority_key_cannot_vouch_for_a_website():
    san = x509.DNSName("bank.example.com")
    assert not _client_accepts(_signed_by_authority(san), san)


def test_stolen_authority_key_cannot_vouch_for_a_public_address():
    san = x509.IPAddress(ipaddress.ip_address("8.8.8.8"))
    assert not _client_accepts(_signed_by_authority(san), san)


def test_authority_can_vouch_for_a_phone_hotspot_address():
    san = x509.IPAddress(ipaddress.ip_address("172.20.10.2"))  # iPhone hotspot range
    assert _client_accepts(_signed_by_authority(san), san)


def test_addresses_outside_the_local_network_are_left_out_of_the_certificate():
    """One name outside the authority's scope would make clients refuse the whole certificate."""
    from cabinguard.hmi.tls import ensure_authority

    cert_path, _ = ensure_certificate(["192.168.1.20", "8.8.8.8"])
    _, ips, _ = _sans(cert_path)
    assert ipaddress.ip_address("8.8.8.8") not in ips
    _verify_as_app(ensure_authority()[0], cert_path, "192.168.1.20")


def test_certificate_is_not_reissued_because_of_an_address_it_cannot_cover():
    cert_path, _ = ensure_certificate(["192.168.1.20", "8.8.8.8"])
    first = cert_path.read_bytes()
    ensure_certificate(["192.168.1.20", "8.8.8.8"])
    assert cert_path.read_bytes() == first


def test_coverable_tells_local_addresses_from_public_ones():
    from cabinguard.hmi.tls import coverable

    assert coverable("192.168.43.1") and coverable("10.1.2.3") and coverable("::1")
    assert not coverable("8.8.8.8") and not coverable("2001:4860:4860::8888")


def test_an_unrestricted_authority_from_before_is_replaced(monkeypatch):
    from cabinguard.hmi import tls

    monkeypatch.setattr(tls, "_scope", lambda: None)  # the authority as first made: no limits
    old_path, _ = tls.ensure_authority()
    old = old_path.read_bytes()
    monkeypatch.undo()
    new_path, _ = tls.ensure_authority()
    assert new_path.read_bytes() != old
    _load(new_path).extensions.get_extension_for_class(x509.NameConstraints)
