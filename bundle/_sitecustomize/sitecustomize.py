"""Verify-only: ``SIMAPTIC_VERIFY_MAP=host=ip:port`` sends connections for ``host``
to a local mock (the config's ``api_host`` cannot carry a port), while TLS still
checks the certificate for ``host``."""

import os
import socket

_spec = os.environ.get("SIMAPTIC_VERIFY_MAP")
if _spec:
    _host, _target = _spec.split("=", 1)
    _ip, _port = _target.rsplit(":", 1)
    _real = socket.getaddrinfo

    def _getaddrinfo(host, port, *args, **kwargs):
        if host == _host:
            return _real(_ip, int(_port), *args, **kwargs)
        return _real(host, port, *args, **kwargs)

    socket.getaddrinfo = _getaddrinfo
