"""Wait until a TCP port accepts connections (used by CI before talking to the simulator).

Usage: python scripts/wait_for_port.py 5026 [timeout_s]
"""

from __future__ import annotations

import socket
import sys
import time


def wait_for_port(port: int, timeout_s: float = 10.0, host: str = "127.0.0.1") -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with socket.socket() as sock:
            if sock.connect_ex((host, port)) == 0:
                return True
        time.sleep(0.1)
    return False


if __name__ == "__main__":
    port = int(sys.argv[1])
    timeout = float(sys.argv[2]) if len(sys.argv) > 2 else 10.0
    if not wait_for_port(port, timeout):
        sys.exit(f"nothing listening on port {port} after {timeout} s")
