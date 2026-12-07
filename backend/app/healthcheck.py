"""The backend container's health check, which follows the server to HTTPS when it has a certificate."""

import os
import ssl
import urllib.request

CA_FILE = "/certs/ca.pem"


def main() -> None:
    tls = bool(os.environ.get("UVICORN_SSL_CERTFILE"))
    context = ssl.create_default_context(cafile=CA_FILE) if tls else None
    urllib.request.urlopen(f"{'https' if tls else 'http'}://localhost:8000/health", context=context, timeout=5)


if __name__ == "__main__":
    main()
