"""Standalone binary entry point for lightweight mode."""
import os
import ssl
import sys


def _system_ca_file():
    if "SSL_CERT_FILE" in os.environ or "SSL_CERT_DIR" in os.environ:
        return None
    if sys.platform == "darwin":
        return "/etc/ssl/cert.pem" if os.path.isfile("/etc/ssl/cert.pem") else None
    if sys.platform.startswith("linux"):
        defaults = ssl.get_default_verify_paths()
        if defaults.cafile or defaults.capath:
            return None
        for path in ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt",
                     "/etc/ssl/ca-bundle.pem", "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem",
                     "/etc/ssl/cert.pem"):
            if os.path.isfile(path):
                return path
    return None


if sys.argv[1:2] == ["__terminal__"]:
    from freehand.terminal_child import main
    main()
elif sys.argv[1:2] == ["__acp_mcp__"]:
    from freehand.acp_mcp import main
    main()
else:
    ca_file = _system_ca_file()
    if ca_file:
        os.environ["SSL_CERT_FILE"] = ca_file
    from freehand.cli import main_lightweight
    raise SystemExit(main_lightweight())
