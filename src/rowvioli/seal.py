"""The worker key pair and sealed connections (libsodium sealed box, decisions 15 and 26)."""
import contextlib
import hashlib
import json
import os
from pathlib import Path

from nacl.encoding import Base64Encoder
from nacl.public import PrivateKey, PublicKey, SealedBox


def new_key():
    """Writes worker.key (mode 600) and worker.pub into the current directory, base64, one key per line.
    Overwrites neither, and leaves neither when it cannot write both."""
    for path in ("worker.key", "worker.pub"):
        if os.path.exists(path):
            raise SystemExit(f"{path} exists, not overwriting it" + (  # reached only without worker.key
                "; if worker.key is lost, remove worker.pub, run `rowvioli key new` again and then `rowvioli apply`, "
                "which seals every connection anew" if path == "worker.pub" else ""))
    key, created = PrivateKey.generate(), []
    try:
        for path, data, mode in (("worker.key", key.encode(Base64Encoder), 0o600),
                                 ("worker.pub", key.public_key.encode(Base64Encoder), 0o666)):
            # O_EXCL: a file created meanwhile is not overwritten either
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
            created.append(path)
            with os.fdopen(fd, "wb") as f:
                f.write(data + b"\n")
    except OSError as e:
        for done in created:  # both whole or neither: a part left behind would stop the next call
            with contextlib.suppress(OSError):
                os.remove(done)
        raise SystemExit(f"{os.path.abspath(path)}: {e.strerror}")


def public_key(path):
    return PublicKey(Path(path).read_bytes().strip(), Base64Encoder)


def key_id(public_key):
    """Names a key pair, so a run can pick the matching private key."""
    return hashlib.sha256(bytes(public_key)).hexdigest()[:16]


def seal(public_key, source, connection):
    """The source name is sealed with its connection, so a ciphertext copied to another source is rejected."""
    return SealedBox(public_key).encrypt(json.dumps({"source": source, "connection": connection}, default=str).encode())


def private_keys(key_file):
    """The private keys of a key file, one per line; a file that holds none, or a line that is none, is a ValueError."""
    keys = []
    try:
        for line in Path(key_file).read_bytes().split():
            keys.append(PrivateKey(line, Base64Encoder))
    except Exception:  # bad base64 and a wrong length come as different errors
        keys = []
    if not keys:
        raise ValueError(f"the key file {key_file} holds no private key: it is not what `rowvioli key new` writes; "
                         "copy worker.key from where `rowvioli key new` was run")
    return keys


def unseal(key_file, key_id_, source, ciphertext):
    """Decrypts a source's connection with the private key in key_file whose key_id matches. The file holds one
    private key per line, so old and new key can be held side by side while the key pair is rotated."""
    for private in private_keys(key_file):
        if key_id(private.public_key) == key_id_:
            sealed = json.loads(SealedBox(private).decrypt(ciphertext))
            if sealed["source"] != source:
                raise ValueError(f"it was sealed for another source, {sealed['source']}")
            return sealed["connection"]
    raise ValueError(f"{key_file} holds no private key {key_id_}: it is not the key the definition was applied with; "
                     "use the worker.key that belongs to the worker.pub next to the definition, "
                     "or apply again with this key's worker.pub")
