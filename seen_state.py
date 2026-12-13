"""Compact storage for data/state.json: company -> every job id ever fetched for it.

A company's value is either a sorted list of raw ids (the old format, still used for the employers in
career_req_map.REQ_FORMATS, whose Workday paths that module parses) or one string: HASH_TAG followed by the
sorted, fixed-width hashes of its ids. load-time migration (migrate) turns old lists into the packed form, and a
packed value passes through unchanged, so running it again changes nothing. Only membership is kept for hashed
companies: the original id cannot be read back from them.
"""
import base64
import hashlib

from career_req_map import REQ_FORMATS

__author__ = "Priyanshu Kundu"

HASH_CHARS = 10  # 60 bits: a false "seen" stays near 1e-6 over 10M future ids at 100k ids a company
HASH_TAG = f"h{HASH_CHARS}:"  # the width is in the tag so a later change cannot misread old values
RAW_COMPANIES = frozenset(REQ_FORMATS)  # career_req_map joins requisitions to these raw paths


def id_hash(job_id):
    digest = hashlib.blake2b(str(job_id).encode("utf-8"), digest_size=8).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii")[:HASH_CHARS]


def is_packed(value):
    return isinstance(value, str) and value.startswith(HASH_TAG)


def _unpack(value):
    body = value[len(HASH_TAG):]
    if len(body) % HASH_CHARS:
        raise ValueError(f"corrupt packed state value of length {len(value)}")  # never treat a bad value as empty
    return {body[i:i + HASH_CHARS] for i in range(0, len(body), HASH_CHARS)}


class SeenIds:
    """One company's seen ids. `in` takes a raw id; iteration yields only the ids still stored raw."""

    def __init__(self, value=None):
        self.raw, self.hashes = set(), set()
        if is_packed(value):
            self.hashes = _unpack(value)
        elif isinstance(value, str):
            raise ValueError("unrecognised state value")  # a bare string would otherwise iterate as characters
        else:
            self.raw = {str(i) for i in value or ()}  # str: an int id and its JSON string form are one job

    def __contains__(self, job_id):
        key = str(job_id)
        return key in self.raw or (bool(self.hashes) and id_hash(key) in self.hashes)

    def __iter__(self):
        return iter(sorted(self.raw))

    def encode(self, company, extra=()):
        """The stored value of these ids plus `extra`: a raw list for RAW_COMPANIES never hashed before, else the
        packed hash string. Leaves this object unchanged, so later `in` checks still see only the loaded ids."""
        raw = self.raw | {str(i) for i in extra}
        if company in RAW_COMPANIES and not self.hashes:
            return sorted(raw)
        return HASH_TAG + "".join(sorted(self.hashes | {id_hash(i) for i in raw}))


def merge(company, *values):
    """One stored value holding every id of `values` (raw lists or packed), for a company rename."""
    seen = SeenIds()
    for value in values:
        part = SeenIds(value)
        seen.raw |= part.raw
        seen.hashes |= part.hashes
    return seen.encode(company)


def migrate(state):
    """state.json as loaded -> the compact form. Idempotent; never drops an id's membership."""
    return {name: value if is_packed(value) else SeenIds(value).encode(name) for name, value in state.items()}
