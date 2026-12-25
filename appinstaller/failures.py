"""Turns known errors in the log into an explanation and, when there is one, a repair."""
import re
from dataclasses import dataclass, field

from .detect import output
from .methods import APT, manager


@dataclass
class Fix:
    message: str
    label: str = ""                              # button text; empty when only the user can solve it
    steps: list = field(default_factory=list)    # run before trying again


def library_package(library):
    """Debian's name for the package of a library: libgtk-3.so.0 -> libgtk-3-0."""
    name, _, version = library.partition(".so")
    version = version.lstrip(".").split(".")[0]
    base = name.lower().replace("_", "-") + ("-" if name[-1:].isdigit() and version else "") + version
    return next((p for p in (base, base + "t64") if output("apt-cache", "show", p)), None)


def missing_library(match):
    library = match.group(1)
    package = library_package(library) if manager() == "apt-get" else None
    if package:
        return Fix(f"The library {library} is missing. It is in the package {package}.", "Install It and Try Again",
                   [[*APT, "install", "-y", package]])
    return Fix(f"The library {library} is missing. Search for a package that provides it.")


def refresh(_match):
    steps = {"apt-get": [[*APT, "update"]], "dnf": [["pkexec", "dnf", "makecache"]],
             "zypper": [["pkexec", "zypper", "refresh"]]}
    return Fix("The package lists on this computer are out of date.", "Refresh Them and Try Again",
               steps.get(manager(), []))


def missing_header(match):
    return Fix(f"Development files are missing: {match.group(1)}. Install the matching -dev (or -devel) package, then try again.")


KNOWN = [  # the first match wins, so causes come before the general errors they lead to
    (r"No space left on device|You don't have enough free space", lambda m: Fix(
        "The disk is full. Free some space; old downloaded packages can be deleted safely.",
        "Clean Package Cache and Try Again" if manager() == "apt-get" else "Try Again",
        [[*APT, "clean"]] if manager() == "apt-get" else [])),
    (r"Could not get lock|Unable to acquire the dpkg frontend lock|is another process using it", lambda m: Fix(
        "Another program is installing software right now, often the automatic updates. Wait a moment.", "Try Again")),
    (r"dpkg was interrupted", lambda m: Fix(
        "An earlier installation was interrupted and must be finished first.", "Finish It and Try Again",
        [["pkexec", "dpkg", "--configure", "-a"]])),
    (r"Temporary failure (?:in name resolution|resolving)|Could not resolve host|Network is unreachable", lambda m: Fix(
        "There is no internet connection, or the server's name cannot be found.", "Try Again")),
    (r"trying to overwrite '(.+?)', which is also in package (\S+)", lambda m: Fix(
        f"It conflicts with the installed package {m.group(2)}: both contain {m.group(1)}. Remove that one first if you do not need it.")),
    (r"Unmet dependencies\. Try 'apt|--fix-broken install", lambda m: Fix(
        "Another package on this computer is half installed and blocks new ones.", "Repair and Try Again",
        [[*APT, "install", "-f", "-y"]])),
    (r"404 +Not Found|Failed to fetch|Unable to locate package|Unable to fetch some archives", refresh),
    (r"held broken packages|Depends: .+ but it is not|unmet dependencies", lambda m: Fix(
        "It depends on packages this system does not offer; it was probably made for another version. "
        "Try the unpack method, or look for a file made for your system.")),
    (r"does not verify: no signature", lambda m: Fix(
        "This package is not signed, and rpm refuses unsigned packages on this system. If you trust where it came "
        "from, go back and use the recommended method.")),
    (r"error while loading shared libraries: ([\w.+-]+)", missing_library),
    (r"dlopen\(\): error loading (libfuse\.so\.2)", missing_library),
    (r"fatal error: (\S+\.h[p]*): No such file", missing_header),
    (r"(?:No package|Package) '([^']+)'(?: found|, required by| not found)", missing_header),
    (r"requires classic|using classic confinement", lambda m: Fix(
        "This snap needs full access. Go back and choose the classic method.")),
    (r"requires the runtime|runtime .+ which was not found", lambda m: Fix(
        "The Flatpak runtime it needs was not found on Flathub.")),
    (r"No usable sandbox|SUID sandbox helper binary was found, but is not configured", lambda m: Fix(
        "The app's own sandbox is blocked by this system. Install it instead; its menu entry usually handles this.")),
    (r"Exec format error", lambda m: Fix("It is made for another type of processor and cannot run here.")),
    (r"GLIBC_[\d.]+'? not found", lambda m: Fix(
        "It was built for a newer Linux system than this one. Look for an older version, a Snap or a Flatpak.")),
]


def explain(log):
    """The Fix for the first known problem in the log, or None."""
    for pattern, build in KNOWN:
        match = re.search(pattern, log)
        if match:
            return build(match)
    return None
