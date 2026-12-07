"""Bind a prospectively frozen RSI protocol to the existing solver environment."""

from __future__ import annotations

from hashlib import sha256

from .mechanism_environment_bindings import EnvironmentBindings


MAX_PROTOCOL_BYTES = 16 * 1024


class SearchBindings(EnvironmentBindings):
    """Keep the existing delivery and execution path with a per-condition protocol pin."""

    def __init__(self, protocol_text, evidence_root, protocol_sha256, environment_manifest,
                 credit_root=None, secret_filter=None):
        super().__init__("", evidence_root, environment_manifest=environment_manifest,
                         credit_root=credit_root, secret_filter=secret_filter)
        if type(protocol_text) is not str:
            raise ValueError("an exact UTF-8 protocol text is required")
        raw = protocol_text.encode("utf-8")
        if len(raw) > MAX_PROTOCOL_BYTES:
            raise ValueError("the frozen protocol exceeds the byte budget")
        if type(protocol_sha256) is not str or sha256(raw).hexdigest() != protocol_sha256:
            raise ValueError("the frozen protocol bytes differ from the per-condition SHA-256")
        self.protocol_text = protocol_text
