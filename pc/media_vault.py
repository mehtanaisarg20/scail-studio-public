"""Authenticated, per-file encryption for private phone-uploaded media.

The data key is protected with Windows DPAPI for the current Windows user.
Plaintext is streamed only into the companion's private work directory while a
processing operation is active.
"""
from __future__ import annotations

import os
import secrets
import struct
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import win32crypt

MAGIC = b"SCAILENC"
VERSION = 1
CHUNK_BYTES = 1024 * 1024
HEADER = struct.Struct(">8sBQ8sI")  # magic, version, plaintext size, nonce prefix, wrapped-key bytes
TAG_BYTES = 16


def is_encrypted(path: str | Path) -> bool:
    path = Path(path)
    if path.suffix != ".scailenc":
        return False
    try:
        with path.open("rb") as stream:
            return stream.read(len(MAGIC)) == MAGIC
    except OSError:
        return False


def _protect_key(key: bytes) -> bytes:
    protected = win32crypt.CryptProtectData(
        key, "SCAIL Studio private media key", None, None, None, 0
    )
    return bytes(protected[1] if isinstance(protected, tuple) else protected)


def _unprotect_key(wrapped: bytes) -> bytes:
    unprotected = win32crypt.CryptUnprotectData(wrapped, None, None, None, 0)
    key = unprotected[1] if isinstance(unprotected, tuple) else unprotected
    key = bytes(key)
    if len(key) != 32:
        raise ValueError("The protected media key is invalid for this Windows account")
    return key


def encrypt_file(source: str | Path, destination: str | Path) -> Path:
    source, destination = Path(source), Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    size = source.stat().st_size
    key, nonce_prefix = secrets.token_bytes(32), secrets.token_bytes(8)
    wrapped = _protect_key(key)
    if len(wrapped) > 0xFFFFFFFF:
        raise ValueError("Protected media key is unexpectedly large")
    aad_header = struct.pack(">8sBQ8s", MAGIC, VERSION, size, nonce_prefix)
    header = HEADER.pack(MAGIC, VERSION, size, nonce_prefix, len(wrapped))
    temporary = destination.with_name(destination.name + ".part")
    temporary.unlink(missing_ok=True)
    aes = AESGCM(key)
    try:
        with source.open("rb") as input_stream, temporary.open("xb") as output_stream:
            output_stream.write(header)
            output_stream.write(wrapped)
            index = 0
            while True:
                plain = input_stream.read(CHUNK_BYTES)
                if not plain:
                    break
                if index >= 0xFFFFFFFF:
                    raise ValueError("Media file exceeds supported encrypted chunk count")
                nonce = nonce_prefix + struct.pack(">I", index)
                output_stream.write(aes.encrypt(nonce, plain, aad_header + struct.pack(">I", index)))
                index += 1
            output_stream.flush()
            os.fsync(output_stream.fileno())
        os.replace(temporary, destination)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return destination


def decrypt_file(source: str | Path, destination: str | Path) -> Path:
    source, destination = Path(source), Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".part")
    temporary.unlink(missing_ok=True)
    try:
        with source.open("rb") as input_stream:
            fixed = input_stream.read(HEADER.size)
            if len(fixed) != HEADER.size:
                raise ValueError("Encrypted media header is incomplete")
            magic, version, size, nonce_prefix, wrapped_size = HEADER.unpack(fixed)
            if magic != MAGIC or version != VERSION or wrapped_size < 1:
                raise ValueError("Encrypted media format is unsupported")
            wrapped = input_stream.read(wrapped_size)
            if len(wrapped) != wrapped_size:
                raise ValueError("Encrypted media key is incomplete")
            key = _unprotect_key(wrapped)
            aes = AESGCM(key)
            aad_header = struct.pack(">8sBQ8s", magic, version, size, nonce_prefix)
            remaining = size
            index = 0
            with temporary.open("xb") as output_stream:
                while remaining:
                    count = min(CHUNK_BYTES, remaining)
                    encrypted = input_stream.read(count + TAG_BYTES)
                    if len(encrypted) != count + TAG_BYTES:
                        raise ValueError("Encrypted media data is truncated")
                    nonce = nonce_prefix + struct.pack(">I", index)
                    plain = aes.decrypt(nonce, encrypted, aad_header + struct.pack(">I", index))
                    if len(plain) != count:
                        raise ValueError("Decrypted media chunk has an invalid length")
                    output_stream.write(plain)
                    remaining -= count
                    index += 1
                if input_stream.read(1):
                    raise ValueError("Encrypted media contains unexpected trailing data")
                output_stream.flush()
                os.fsync(output_stream.fileno())
        os.replace(temporary, destination)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return destination


def encrypt_bytes(data: bytes) -> bytes:
    """Encrypt one resumable upload chunk without writing plaintext to disk."""
    key, nonce_prefix = secrets.token_bytes(32), secrets.token_bytes(8)
    wrapped = _protect_key(key)
    aad_header = struct.pack(">8sBQ8s", MAGIC, VERSION, len(data), nonce_prefix)
    return (HEADER.pack(MAGIC, VERSION, len(data), nonce_prefix, len(wrapped)) + wrapped +
            AESGCM(key).encrypt(nonce_prefix + b"\0\0\0\0", data, aad_header + b"\0\0\0\0"))


def decrypt_bytes(data: bytes) -> bytes:
    """Authenticate and decrypt one encrypted resumable upload chunk."""
    if len(data) < HEADER.size:
        raise ValueError("Encrypted upload chunk is incomplete")
    magic, version, size, nonce_prefix, wrapped_size = HEADER.unpack(data[:HEADER.size])
    key_start = HEADER.size
    payload_start = key_start + wrapped_size
    if magic != MAGIC or version != VERSION or payload_start > len(data):
        raise ValueError("Encrypted upload chunk format is invalid")
    key = _unprotect_key(data[key_start:payload_start])
    aad = struct.pack(">8sBQ8s", magic, version, size, nonce_prefix) + b"\0\0\0\0"
    plain = AESGCM(key).decrypt(nonce_prefix + b"\0\0\0\0", data[payload_start:], aad)
    if len(plain) != size:
        raise ValueError("Encrypted upload chunk has an invalid length")
    return plain
