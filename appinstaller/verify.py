"""Checks that a file is what its publisher released: checksums and GPG signatures."""
import hashlib
import re
import shutil
import subprocess
from pathlib import Path

HEX = r"[0-9a-fA-F]{64}(?:[0-9a-fA-F]{64})?"
SUMS_FILE = re.compile(r"(sha(256|512)(sums?)?|checksums?)([-_.][\w.-]*)?$", re.I)


def digest(path, algorithm="sha256"):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, algorithm).hexdigest() if hasattr(hashlib, "file_digest") else _slow(f, algorithm)


def _slow(f, algorithm):  # Python 3.10
    total = hashlib.new(algorithm)
    while block := f.read(1 << 20):
        total.update(block)
    return total.hexdigest()


def find_sum(text, name, only_file=False):
    """The checksum listed for `name`; with only_file, a single entry counts whatever its name is."""
    found = []
    for line in map(str.rstrip, text.splitlines()):  # stripped here: "\s*$" is very slow on crafted lines
        match = re.match(rf"\\?({HEX})(?:\s+\*?(.+))?$", line)
        bsd = re.match(rf"SHA\d+ \((.+)\) = ({HEX})$", line)
        if match:
            found.append((Path(match.group(2) or "").name, match.group(1).lower()))
        elif bsd:
            found.append((Path(bsd.group(1)).name, bsd.group(2).lower()))
    exact = next((value for listed, value in found if listed == name), None)
    return exact or (found[0][1] if only_file and len(found) == 1 else None)


def matches(path, expected):
    expected = expected.strip().lower()
    return digest(path, "sha512" if len(expected) == 128 else "sha256") == expected


def published_sum(path):
    """(checksum, file it came from) from the checksum files beside a download."""
    own = [path.with_name(path.name + s) for s in (".sha256", ".sha256sum", ".sha512", ".sha512sum")]
    shared = [p for p in sorted(path.parent.iterdir()) if SUMS_FILE.match(p.name)]
    for file in [*own, *shared]:
        if file.is_file() and file.stat().st_size < 1 << 20:
            value = find_sum(file.read_text(errors="replace"), path.name, only_file=file in own)
            if value:
                return value, file.name
    return None, None


def check_signature(path):
    """(good, message) for a .asc or .sig beside the file, or None when there is none."""
    signature = next((s for s in (path.with_name(path.name + e) for e in (".asc", ".sig")) if s.is_file()), None)
    if not signature or not shutil.which("gpg"):
        return None
    done = subprocess.run(["gpg", "--batch", "--no-auto-key-retrieve", "--status-fd", "1", "--verify", signature, path],
                          capture_output=True, text=True, errors="replace")
    signer = re.search(r"GOODSIG \S+ (.+)", done.stdout)
    if signer and done.returncode == 0:
        return True, f"Signed by {signer.group(1)}, whose key is in your keyring"
    if "BADSIG" in done.stdout:
        return False, f"The signature in {signature.name} does not match this file. It was changed or damaged."
    key = re.search(r"NO_PUBKEY (\S+)", done.stdout)
    if key:
        return None, f"Signed with key {key.group(1)}, which is not in your keyring, so it cannot be checked"
    return None, f"{signature.name} could not be checked"


def check(pkg):
    """Add what can be verified to the package; a mismatch blocks installing it."""
    expected, source = published_sum(pkg.path)
    if expected:
        if matches(pkg.path, expected):
            pkg.facts.append(("Checksum", f"Matches {source}"))
        else:
            pkg.damaged = f"The checksum does not match {source}. The file was changed or damaged; download it again."
    signature = check_signature(pkg.path)
    if signature:
        good, message = signature
        if good is False:
            pkg.damaged = message
        else:
            pkg.facts.append(("Signature", message))
    if pkg.damaged:
        pkg.warnings.insert(0, pkg.damaged)
