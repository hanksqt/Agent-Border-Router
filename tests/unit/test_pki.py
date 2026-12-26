"""The lab CA, its certificates, and TLS contexts that are strict on both sides."""

import ssl
import stat
from datetime import UTC, datetime, timedelta

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID

from abr.crypto.keys import write_private
from abr.pki import client_context, create_ca, issue_leaf, log_keys, peer_name, server_context

EAST, HUB = "gw.east.example", "gw.hub.example"


@pytest.fixture(scope="module")
def lab(tmp_path_factory):
    folder = tmp_path_factory.mktemp("pki")
    ca = create_ca(folder / "ca")
    for name in (EAST, HUB):
        issue_leaf(ca, name, folder / name)
    return folder


def files(folder):
    return folder / "cert.pem", folder / "key.pem", folder / "ca.pem"


def contexts(lab, client=EAST, server=HUB):
    return client_context(*files(lab / client), "abrp/1"), server_context(
        *files(lab / server), "abrp/1"
    )


def handshake(client, server, hostname=HUB):
    """Both sides of a TLS connection in memory. The server may still refuse after the client."""
    to_client, to_server = ssl.MemoryBIO(), ssl.MemoryBIO()
    one = client.wrap_bio(to_client, to_server, server_hostname=hostname)
    two = server.wrap_bio(to_server, to_client, server_side=True)
    waiting = [one, two]
    while waiting:
        for side in list(waiting):
            try:
                side.do_handshake()
                waiting.remove(side)
            except ssl.SSLWantReadError:
                pass
    return one, two


def custom_leaf(ca, folder, names, *, skip=()):
    """A leaf of the lab CA in which some extensions can be left out."""
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([]))
        .issuer_name(ca.certificate.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in names]), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
    )
    if "authority" not in skip:
        builder = builder.add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca.key.public_key()),
            critical=False,
        )
    folder.mkdir()
    certificate = builder.sign(ca.key, hashes.SHA256())
    (folder / "cert.pem").write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    write_private(
        folder / "key.pem",
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )
    (folder / "ca.pem").write_bytes(ca.certificate.public_bytes(serialization.Encoding.PEM))


def test_strict_on_both_sides_and_tls_1_3_and_each_side_knows_the_other(lab):
    client, server = contexts(lab)
    for context in (client, server):
        assert context.verify_flags & ssl.VerifyFlags.VERIFY_X509_STRICT
        assert context.verify_mode is ssl.CERT_REQUIRED
        assert context.minimum_version is ssl.TLSVersion.TLSv1_3
    one, two = handshake(client, server)
    assert one.version() == two.version() == "TLSv1.3"
    assert one.selected_alpn_protocol() == two.selected_alpn_protocol() == "abrp/1"
    assert peer_name(one) == HUB
    assert peer_name(two) == EAST


def test_tls_1_2_is_refused(lab):
    client, server = contexts(lab)
    client.minimum_version = ssl.TLSVersion.TLSv1_2
    client.maximum_version = ssl.TLSVersion.TLSv1_2
    with pytest.raises(ssl.SSLError):
        handshake(client, server)


def test_a_client_of_another_ca_is_refused_by_the_server(lab, tmp_path):
    issue_leaf(create_ca(tmp_path / "ca"), EAST, tmp_path / EAST)
    certificate, key, _ = files(tmp_path / EAST)
    client = client_context(certificate, key, lab / EAST / "ca.pem", "abrp/1")
    with pytest.raises(ssl.SSLCertVerificationError):
        handshake(client, contexts(lab)[1])


def test_a_server_of_another_ca_is_refused_by_the_client(lab, tmp_path):
    issue_leaf(create_ca(tmp_path / "ca"), HUB, tmp_path / HUB)
    certificate, key, _ = files(tmp_path / HUB)
    server = server_context(certificate, key, lab / HUB / "ca.pem", "abrp/1")
    with pytest.raises(ssl.SSLCertVerificationError):
        handshake(contexts(lab)[0], server)


def test_a_client_without_a_certificate_is_refused(lab):
    client = ssl.create_default_context(cafile=lab / EAST / "ca.pem")
    with pytest.raises(ssl.SSLError, match="PEER_DID_NOT_RETURN_A_CERTIFICATE"):
        handshake(client, contexts(lab)[1])


def test_the_client_refuses_a_server_with_another_name(lab):
    with pytest.raises(ssl.SSLCertVerificationError, match="Hostname mismatch"):
        handshake(*contexts(lab), hostname="gw.west.example")


@pytest.mark.parametrize("side", ["client", "server"])
def test_a_certificate_that_only_strict_checks_refuse_is_refused_on_both_sides(lab, tmp_path, side):
    ca = create_ca(tmp_path / "ca")
    for name in (EAST, HUB):
        custom_leaf(ca, tmp_path / name, [name], skip=("authority",))
        issue_leaf(ca, name, tmp_path / f"good-{name}")
    client = EAST if side == "client" else f"good-{EAST}"
    server = HUB if side == "server" else f"good-{HUB}"
    with pytest.raises(ssl.SSLCertVerificationError, match="Missing Authority Key Identifier"):
        handshake(*contexts(tmp_path, client, server))


def test_a_certificate_with_two_names_identifies_nobody(tmp_path):
    ca = create_ca(tmp_path / "ca")
    custom_leaf(ca, tmp_path / "two", ["gw.east.example", "gw.west.example"])
    issue_leaf(ca, HUB, tmp_path / HUB)
    one, two = handshake(*contexts(tmp_path, "two", HUB))
    assert peer_name(one) == HUB
    assert peer_name(two) is None


def test_private_keys_are_only_readable_by_the_owner(lab):
    for path in (lab / "ca" / "key.pem", lab / EAST / "key.pem"):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_the_key_of_the_ca_is_not_next_to_a_leaf(lab):
    assert {p.name for p in (lab / EAST).iterdir()} == {"cert.pem", "key.pem", "ca.pem"}
    assert (lab / EAST / "key.pem").read_bytes() != (lab / "ca" / "key.pem").read_bytes()


def test_certificates_have_every_extension_and_the_lifetimes_of_section_4_8(lab):
    ca = x509.load_pem_x509_certificate((lab / "ca" / "ca.pem").read_bytes())
    leaf = x509.load_pem_x509_certificate((lab / EAST / "cert.pem").read_bytes())
    now = datetime.now(UTC)
    assert ca.subject.rfc4514_string() == "CN=ABR Lab CA"
    assert ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    assert ca.extensions.get_extension_for_class(x509.KeyUsage).value.key_cert_sign
    assert ca.not_valid_after_utc - ca.not_valid_before_utc == timedelta(days=30, minutes=5)

    def value(kind):
        return leaf.extensions.get_extension_for_class(kind).value

    assert not value(x509.BasicConstraints).ca
    assert value(x509.KeyUsage).digital_signature
    assert set(value(x509.ExtendedKeyUsage)) == {
        ExtendedKeyUsageOID.SERVER_AUTH,
        ExtendedKeyUsageOID.CLIENT_AUTH,
    }
    assert value(x509.SubjectAlternativeName).get_values_for_type(x509.DNSName) == [EAST]
    assert value(x509.SubjectKeyIdentifier).digest
    assert value(x509.AuthorityKeyIdentifier).key_identifier
    assert leaf.not_valid_after_utc - leaf.not_valid_before_utc == timedelta(days=7, minutes=5)
    assert timedelta(minutes=4) < now - leaf.not_valid_before_utc < timedelta(minutes=6)


def test_an_environment_variable_cannot_switch_on_key_logging(lab, tmp_path, monkeypatch):
    monkeypatch.setenv("SSLKEYLOGFILE", str(tmp_path / "keys.log"))
    client, server = contexts(lab)
    handshake(client, server)
    assert client.keylog_filename is None
    assert server.keylog_filename is None


@pytest.mark.parametrize("value", [None, "", "0", "yes"])
def test_keys_are_only_logged_in_the_lab(lab, tmp_path, monkeypatch, value):
    monkeypatch.delenv("ABR_LAB", raising=False)
    if value is not None:
        monkeypatch.setenv("ABR_LAB", value)
    client, server = contexts(lab)
    with pytest.raises(PermissionError, match="ABR_LAB=1"):
        log_keys(server, tmp_path / "keys.log")
    handshake(client, server)
    assert list(tmp_path.iterdir()) == []


def test_in_the_lab_the_file_gets_the_secrets_of_every_connection(lab, tmp_path, monkeypatch):
    monkeypatch.setenv("ABR_LAB", "1")
    client, server = contexts(lab)
    log_keys(server, tmp_path / "keys.log")
    handshake(client, server)
    handshake(client, server)
    text = (tmp_path / "keys.log").read_text()
    assert text.count("CLIENT_TRAFFIC_SECRET_0 ") == text.count("SERVER_TRAFFIC_SECRET_0 ") == 2
