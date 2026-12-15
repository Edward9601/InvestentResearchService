from __future__ import annotations

from collections.abc import Collection
from ipaddress import ip_address


def is_test_destination_allowed(
    address: object,
    allowed_database_ports: Collection[int],
) -> bool:
    """Return whether an address is an explicitly permitted loopback DB endpoint."""
    if not isinstance(address, tuple) or len(address) < 2:
        return False

    host, port = address[:2]
    if not isinstance(host, str):
        return False

    try:
        port_number = int(port)
        host_address = ip_address(host)
    except (TypeError, ValueError):
        return False

    return host_address.is_loopback and port_number in allowed_database_ports
