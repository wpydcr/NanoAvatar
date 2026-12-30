"""Verified TLS settings shared by SDK network clients."""
import ssl

import certifi


def _verified_context():
    context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
    # Keep operating system and administrator-managed roots. Add the public
    # bundle for machines whose local trust store is incomplete.
    context.load_verify_locations(cafile=certifi.where())
    return context


TLS_CONTEXT = _verified_context()
