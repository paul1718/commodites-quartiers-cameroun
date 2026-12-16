"""Core package for CamerounMaison Amenities Extractor."""

from __future__ import annotations

import socket


def find_free_port(start_port: int = 8502, end_port: int = 8550) -> int:
    """Retourne instantanément le premier port TCP local disponible sur 127.0.0.1."""
    for port in range(start_port, end_port + 1):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return start_port
