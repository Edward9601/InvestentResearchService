import socket

import pytest

from tests.network_policy import is_test_destination_allowed


def test_network_policy_allows_only_registered_loopback_database_port() -> None:
    allowed_ports = {54321}

    assert is_test_destination_allowed(("127.0.0.1", 54321), allowed_ports)
    assert is_test_destination_allowed(("::1", 54321, 0, 0), allowed_ports)
    assert not is_test_destination_allowed(("127.0.0.1", 54322), allowed_ports)
    assert not is_test_destination_allowed(("192.0.2.1", 54321), allowed_ports)
    assert not is_test_destination_allowed(("localhost", 54321), allowed_ports)


def test_network_policy_blocks_all_destinations_without_integration_database() -> None:
    assert not is_test_destination_allowed(("127.0.0.1", 5432), set())
    assert not is_test_destination_allowed("/tmp/postgresql.sock", {5432})


def test_unit_fixture_blocks_socket_creation_and_dns_egress() -> None:
    with pytest.raises(AssertionError, match="must not create or use sockets"):
        socket.socket()
    with pytest.raises(AssertionError, match="only to an explicitly provisioned"):
        socket.getaddrinfo("example.com", 443)
