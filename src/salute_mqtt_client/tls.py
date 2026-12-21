"""TLS policy for one connection."""

import logging
import ssl

_LOGGER = logging.getLogger(__name__)


def create_ssl_context(verify: bool = True, trusted_certificate: str | None = None) -> ssl.SSLContext:
    """Create an SSL context for the Sber MQTT broker connection.

    Note:
        This performs blocking I/O (loads system CA certificates) and must
        be called via ``asyncio.to_thread`` from the event loop.

    Args:
        verify: If True, verify server certificate (recommended).
                If False, skip verification (for brokers with custom/self-signed CA).

    Returns:
        Configured SSL context.
    """
    ssl_context = ssl.create_default_context()
    if trusted_certificate and verify:
        # The user explicitly pinned this certificate.  Keep hostname
        # verification enabled; the PEM is a trust anchor only for this
        # broker and is never accepted implicitly.
        ssl_context.load_verify_locations(cadata=trusted_certificate)
    if not verify:
        _LOGGER.warning(
            "SSL verification DISABLED for Sber broker — "
            "connection is vulnerable to MITM attacks. "
            "Only use this with a trusted private / self-signed broker."
        )
        ssl_context.check_hostname = False
        ssl_context.verify_mode = ssl.CERT_NONE
    return ssl_context
