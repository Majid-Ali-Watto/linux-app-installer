"""Finds and downloads software from a direct link or a GitHub repository."""
import json
import platform
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import verify
from .methods import manager
from .userinstall import ARCHIVE_SUFFIX

GITHUB = re.compile(r"(?:https://)?(?:www\.)?github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?"
                    r"(?:/releases(?:/latest|/tag/([^/?#]+)|/download/([^/?#]+)/([^/?#]+))?)?/?$")
OTHER_SYSTEM = re.compile(r"(^|[^a-z])(win(dows|32|64)?|mac(os)?|darwin|osx|android|freebsd|openbsd|netbsd)([^a-z]|$)", re.I)
INSTALLABLE = re.compile(r"\.(deb|rpm|appimage|snap|flatpak|run|tar\.\w+|t[gx]z|zip)$", re.I)
ARCHITECTURES = (  # first match wins, so x86_64 is tried before x86
    ("x86_64", r"x86[-_]?64|x64|amd64|linux64"), ("aarch64", r"aarch64|arm64"), ("arm", r"arm(hf|v\d\w*|el)?"),
    ("i386", r"i[3-6]86|x86|ia32|linux32"), ("other", r"riscv\w*|(ppc|powerpc)\w*|s390x?|loong\w*|mips\w*"))
SIDECARS = (".sha256", ".sha256sum", ".sha512", ".asc", ".sig")


class DownloadError(Exception):
    pass


@dataclass
class Remote:
    """A file that can be downloaded."""
    url: str
    name: str = ""
    size: int = 0
    sha256: str = ""
    beside: dict = field(default_factory=dict)      # suffix -> url of a checksum or signature for this file
    sums: list = field(default_factory=list)        # urls of files listing checksums
    source: dict = field(default_factory=dict)      # kept in the history, to look for updates
    verified: str = ""                              # after fetch(): the result of the checksum check
    warning: str = ""                               # after fetch(): why a published checksum was not used


class HttpsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise DownloadError("The link leads to an address without encryption, so it was refused.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


opener = urllib.request.build_opener(HttpsOnly)


def open_url(url, method="GET"):
    if not url.startswith("https://"):
        raise DownloadError("Only https links are allowed, so nobody can change the file on its way.")
    request = urllib.request.Request(url, method=method, headers={"User-Agent": "linux-app-installer"})
    try:
        return opener.open(request, timeout=30)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            raise DownloadError("Nothing was found at this address.")
        if error.code in (403, 429) and "api.github.com" in url:
            raise DownloadError("GitHub allows only a limited number of requests per hour. Try again later.")
        raise DownloadError(f"The server answered with error {error.code}.")
    except (OSError, ValueError) as error:
        raise DownloadError(f"The download server could not be reached: {getattr(error, 'reason', error)}")


def architecture(name):
    return next((a for a, words in ARCHITECTURES if re.search(rf"(^|[^a-z0-9])({words})([^a-z0-9]|$)", name, re.I)), "")


def suits_this_computer(name):
    plain_program = "." not in name and "linux" in name.lower()
    return (bool(INSTALLABLE.search(name)) or plain_program) and not OTHER_SYSTEM.search(name) \
        and architecture(name) in ("", platform.machine())


def rank(names):
    """Files for this computer, the best one first."""
    order = {"apt-get": ["deb", "appimage"], "dnf": ["rpm", "appimage"], "zypper": ["rpm", "appimage"]}
    order = order.get(manager(), ["appimage"]) + ["flatpak", "snap"]

    def key(name):
        kind = name.lower().rsplit(".", 1)[-1]
        foreign = kind in ("deb", "rpm") and kind != order[0]
        return foreign, order.index(kind) if kind in order else len(order), not architecture(name), len(name)
    return sorted((n for n in names if suits_this_computer(n)), key=key)


def github_release(repo, tag=None):
    """(tag, {file name: Remote}) for every file of a release, the latest by default."""
    try:
        with open_url(f"https://api.github.com/repos/{repo}/releases/" + (f"tags/{tag}" if tag else "latest")) as reply:
            release = json.load(reply)
    except DownloadError as error:
        if "Nothing was found" in str(error):
            raise DownloadError(f"github.com/{repo} has no such published release.")
        raise
    urls = {a["name"]: a["browser_download_url"] for a in release["assets"]}
    sums = [url for name, url in urls.items() if verify.SUMS_FILE.match(name)]
    files = {}
    for asset in release["assets"]:
        name = asset["name"]
        sha256 = (asset.get("digest") or "").removeprefix("sha256:")
        files[name] = Remote(
            asset["browser_download_url"], name, asset["size"], sha256,
            {s: urls[name + s] for s in SIDECARS if name + s in urls}, sums,
            {"repo": repo, "tag": release["tag_name"], "asset": name, "sha256": sha256})
    return release["tag_name"], files


def resolve(link):
    """The files a link offers for this computer, the best one first."""
    match = GITHUB.match(link.split("?")[0].split("#")[0])
    if not match:
        return [Remote(link, beside={".sha256": link + ".sha256"} if "?" not in link else {})]
    owner, name, tag, file_tag, file = match.groups()
    repo = f"{owner}/{name}"
    if file:
        try:
            return [github_release(repo, file_tag)[1][unquote(file)]]
        except (DownloadError, KeyError):
            return [Remote(link)]
    tag, files = github_release(repo, tag)
    ranked = rank(files)
    if not ranked:
        raise DownloadError(f"Release {tag} of {repo} has no file for Linux on this computer.")
    return [files[n] for n in ranked]


def free_path(folder, name):
    """A new path: 'app.deb', then 'app-1.deb'. Existing files are never replaced."""
    suffix = ARCHIVE_SUFFIX.search(name)
    stem, end = (name[:suffix.start()], suffix.group()) if suffix else (name, "")
    path, count = folder / name, 0
    while path.exists():
        count += 1
        path = folder / f"{stem}-{count}{end}"
    return path


def file_name(reply, url):
    name = reply.headers.get_filename() or unquote(urlsplit(reply.geturl()).path) or unquote(urlsplit(url).path)
    name = re.sub(r"[\x00-\x1f]", "", name.replace("\\", "/").rsplit("/", 1)[-1]).lstrip(".-")
    return name[:200] or "download"


def small_text(url):
    """Text of a small file, or None when it cannot be downloaded."""
    try:
        with open_url(url) as reply:
            return reply.read(1 << 20).decode(errors="replace")
    except DownloadError:
        return None


def find_published_sum(remote, name):
    """(checksum or None, whether a checksum file could not be downloaded)"""
    lists = [(u, True) for s, u in remote.beside.items() if s.startswith(".sha")] + [(u, False) for u in remote.sums]
    missed = False
    for url, only_file in lists:
        text = small_text(url)
        missed = missed or text is None
        found = verify.find_sum(text or "", name, only_file)
        if found:
            return found, False
    return None, missed


def fetch(remote, folder, progress=lambda done, total: None, cancelled=lambda: False):
    """Download and verify; returns the path, or None when cancelled. A file that fails its checksum is deleted."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    with open_url(remote.url) as reply:
        name = remote.name or file_name(reply, remote.url)
        if reply.headers.get_content_type() == "text/html":
            raise DownloadError("This link opens a web page, not a file. Copy the address of the download itself.")
        total, done = int(reply.headers.get("Content-Length") or remote.size), 0
        path = free_path(folder, name)
        part = path.with_name(path.name + ".part")
        try:
            with open(part, "wb") as f:
                while block := reply.read(1 << 18):
                    if cancelled():
                        return None
                    f.write(block)
                    done += len(block)
                    progress(done, total)
            if total and done < total:
                raise DownloadError("The connection was lost before the download finished. Try again.")
            expected, missed = (remote.sha256, False) if remote.sha256 else find_published_sum(remote, name)
            if expected and not verify.matches(part, expected):
                raise DownloadError("The file does not match its published checksum, so it was deleted.")
            part.rename(path)
        except OSError as error:
            raise DownloadError(f"The download failed: {error}")
        finally:
            part.unlink(missing_ok=True)
        remote.verified = "Matches the published checksum" if expected else "Not checked: no checksum was found for it"
        if missed and remote.source:  # a release lists these files; for a plain link they are only a guess
            remote.warning = "The published checksum could not be downloaded, so this file was not checked. " \
                             "Download it again later, or paste the checksum below."
        if not remote.source:
            remote.source = {"url": remote.url, **url_state(reply)}
    remote.sha256 = expected or ""
    for suffix in (".asc", ".sig"):
        text = small_text(remote.beside[suffix]) if suffix in remote.beside else ""
        if "BEGIN PGP" in text:
            path.with_name(path.name + suffix).write_text(text)
    return path


def url_state(reply):
    """What identifies this version of a file at a fixed address."""
    return {k: reply.headers[h] for k, h in (("etag", "ETag"), ("modified", "Last-Modified"), ("size", "Content-Length"))
            if reply.headers.get(h)}
