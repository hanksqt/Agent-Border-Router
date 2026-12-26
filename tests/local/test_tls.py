"""Who may speak at all: certificates, names and the protocol name (Sections 2.7 and 3.3)."""

import asyncio
import ssl

import pytest
from sessions import (
    CUSTOMER,
    EAST,
    HUB,
    PORT,
    PROVIDER,
    ROGUE,
    WEST,
    Gateway,
    Neighbor,
    address,
    listening,
    until,
)


async def first(gateway, ev):
    await until(lambda: gateway.events(ev))
    return gateway.events(ev)[0]["error"]


async def test_a_dialer_with_a_certificate_of_another_ca_only_sees_end_of_file(certificates):
    async with (
        Gateway(certificates, HUB, {EAST: PROVIDER}) as hub,
        Gateway(certificates, EAST, {HUB: CUSTOMER}, ca="other") as east,
    ):
        assert "certificate verify failed" in await first(hub, "refused")
        assert await first(east, "dial_failed") == "end of file before any message"
        assert hub.core.seen == east.core.seen == []


async def test_a_listener_with_a_certificate_of_another_ca_is_refused_by_the_dialer(certificates):
    async with (
        Gateway(certificates, HUB, {EAST: PROVIDER}, ca="other") as hub,
        Gateway(certificates, EAST, {HUB: CUSTOMER}) as east,
    ):
        assert "certificate verify failed" in await first(east, "dial_failed")
        assert hub.core.seen == east.core.seen == []


async def test_a_refused_dialer_waits_longer_each_time(certificates):
    async with (
        Gateway(certificates, HUB, {EAST: PROVIDER}),
        Gateway(certificates, EAST, {HUB: CUSTOMER}, ca="other") as east,
    ):
        await until(lambda: len(east.events("dial_failed")) == 4)
        times = [event["t"] for event in east.events("dial_failed")]
        one, two, three = [later - earlier for earlier, later in zip(times, times[1:])]  # noqa: B905
        assert 0.15 <= one < 0.3 <= two < 0.6 <= three < 0.95


async def test_a_client_without_a_certificate_is_refused(certificates):
    bare = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    bare.load_verify_locations(certificates / "ca/ca.pem")
    bare.set_alpn_protocols(["abrp/1"])
    async with Gateway(certificates, HUB, {EAST: PROVIDER}) as hub:
        reader, writer = await asyncio.open_connection(
            address(HUB), PORT, ssl=bare, server_hostname=f"gw.{HUB}"
        )
        assert await reader.read() == b""
        writer.close()
        assert "peer did not return a certificate" in await first(hub, "refused")


async def test_a_neighbor_behind_the_wrong_address_is_refused_by_the_dialer(certificates):
    async def west(domain):
        return address(WEST), PORT

    async with (
        Gateway(certificates, WEST, {EAST: PROVIDER}) as wrong,
        Gateway(certificates, EAST, {HUB: CUSTOMER}, find=west) as east,
    ):
        assert "certificate is not valid for 'gw.hub.example'" in await first(east, "dial_failed")
        assert wrong.core.seen == east.core.seen == []


async def test_a_dialer_that_offers_another_protocol_is_refused(certificates):
    async with Gateway(certificates, HUB, {EAST: PROVIDER}) as hub:
        east = await Neighbor.connect(certificates, EAST, HUB, alpn="h2")
        assert await east.read() is None
        assert await first(hub, "refused") == "ALPN is None, expected abrp/1"


async def test_a_listener_that_offers_another_protocol_is_refused(certificates):
    heard = []

    async def talk(neighbor):
        heard.append(await neighbor.read())

    async with (
        listening(certificates, HUB, talk, alpn="http/1.1"),
        Gateway(certificates, EAST, {HUB: CUSTOMER}) as east,
    ):
        assert await first(east, "dial_failed") == "ALPN is None, expected abrp/1"
        await until(lambda: heard)
        assert heard[0] is None


@pytest.mark.parametrize(
    ("caller", "listener", "neighbors", "error"),
    [
        (ROGUE, HUB, {EAST: PROVIDER}, "no neighbor has the certificate name gw.rogue.example"),
        (HUB, EAST, {HUB: CUSTOMER}, "gw.hub.example may not connect now"),
    ],
    ids=["unknown domain", "should not dial"],
)
async def test_a_caller_nobody_waits_for_gets_no_message(
    certificates, caller, listener, neighbors, error
):
    async with Gateway(certificates, listener, neighbors) as gateway:
        neighbor = await Neighbor.connect(certificates, caller, listener)
        assert await neighbor.read() is None
        assert await first(gateway, "refused") == error
        assert gateway.core.seen == []


async def test_an_older_tls_version_is_refused(certificates):
    old = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    own = certificates / "ca" / EAST
    old.load_verify_locations(own / "ca.pem")
    old.load_cert_chain(own / "cert.pem", own / "key.pem")
    old.set_alpn_protocols(["abrp/1"])
    old.maximum_version = ssl.TLSVersion.TLSv1_2
    async with Gateway(certificates, HUB, {EAST: PROVIDER}) as hub:
        with pytest.raises(OSError):
            await asyncio.open_connection(address(HUB), PORT, ssl=old, server_hostname=f"gw.{HUB}")
        assert "unsupported protocol" in await first(hub, "refused")
