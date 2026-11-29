"""Lossless inline and scoped RAW storage for replenishment evidence."""
from .evidence_codec import pack_payload as _pack, unpack_payload as _unpack


def pack_payload(payload, evidence=None):
    if evidence is None:
        return _pack(payload)
    return evidence.pack(payload)


def unpack_payload(payload, evidence=None):
    if evidence is None:
        return _unpack(payload)
    return evidence.unpack(payload)
