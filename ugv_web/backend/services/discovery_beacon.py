"""
Lightweight UDP discovery responder so the silent PC AI background service can automatically
find ugv_web on any Wi-Fi network (robot hotspot, home router, or lab LAN) with zero IP setup.
"""
from __future__ import annotations

import json
import os
import socket
import threading

DISCOVERY_PORT = int(os.environ.get("UGV_DISCOVERY_PORT", "5005"))
WEB_PORT = int(os.environ.get("UGV_WEB_PORT", "5000"))


class DiscoveryBeacon:
    def __init__(self, discovery_port: int = DISCOVERY_PORT, web_port: int = WEB_PORT) -> None:
        self.discovery_port = discovery_port
        self.web_port = web_port
        self._running = True
        threading.Thread(target=self._serve_loop, daemon=True, name="ugv-udp-discovery").start()

    def _serve_loop(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("0.0.0.0", self.discovery_port))
        except OSError:
            try:
                sock.close()
            except OSError:
                pass
            return

        reply = json.dumps({"service": "ugv-beast-web", "port": self.web_port}).encode("utf-8")
        while self._running:
            try:
                data, addr = sock.recvfrom(256)
            except OSError:
                break
            if data and b"UGV_DISCOVER" in data:
                try:
                    sock.sendto(reply, addr)
                except OSError:
                    pass
