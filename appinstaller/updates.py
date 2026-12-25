"""Looks for newer versions of software that no package manager updates."""
import fnmatch
import re
from concurrent.futures import ThreadPoolExecutor

from . import download


def same_file(name):
    """Name with its numbers removed, so it matches the same file of another version."""
    return re.sub(r"\d+", "#", name.lower())


def newer(source):
    """The Remote to update to, or None when it is current."""
    if "url" in source:
        with download.open_url(source["url"], "HEAD") as reply:
            state = download.url_state(reply)
        for key in ("etag", "modified", "size"):
            if key in source and key in state:
                return download.Remote(source["url"]) if source[key] != state[key] else None
        return None
    tag, files = download.github_release(source["repo"])
    if source.get("glob"):
        matching = fnmatch.filter(files, source["glob"])
    else:
        matching = [n for n in files if same_file(n) == same_file(source["asset"])]
    if not matching:  # renamed since: take the best file of the same type
        suffix = source["asset"].lower().rsplit(".", 1)[-1]
        matching = [n for n in download.rank(files) if n.lower().endswith(suffix)]
    if not matching:
        raise download.DownloadError("The latest release has no matching file.")
    latest = files[matching[0]]
    if latest.sha256 and source.get("sha256"):
        return latest if latest.sha256 != source["sha256"] else None
    return latest if source.get("tag") and tag != source["tag"] else None


def check(records):
    """[(record, Remote)] for those with an update, and how many could not be checked."""
    def look(record):
        try:
            return record, newer(record["source"]), False
        except download.DownloadError:
            return record, None, True
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(look, [r for r in records if r.get("source")]))
    return [(record, remote) for record, remote, _ in results if remote], sum(failed for *_, failed in results)
