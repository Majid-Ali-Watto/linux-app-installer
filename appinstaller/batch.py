"""Installs several files in one go, with one password prompt."""
import re
import shlex

from .detect import simulate_apt
from .methods import APT, HELPER

BATCHABLE = {"Install", "Update", "Downgrade", "Reinstall", "Load", "Build"}
MARK = "=> part"


def recommended(choices):
    """The method used for a file in a batch, or None when it must be opened on its own."""
    method = next((m for m in choices if m.recommended), None)
    return method if method and method.action in BATCHABLE and "--system" not in method.steps[-1] else None


class Batch:
    """items: [(Package, Method)]. Everything that needs root runs first, as one command."""

    def __init__(self, items):
        self.items = items
        self.root = []   # [command, item numbers]
        self.user = []
        debs = [n for n, (pkg, _) in enumerate(items) if pkg.kind == "deb"]
        if debs:  # together, because they may depend on each other
            paths = [str(items[n][0].path) for n in debs]
            self.root.append([[*APT, "install", "-y", "--reinstall", "--allow-downgrades", *paths], debs])
        for n, (pkg, method) in enumerate(items):
            for step in method.steps if pkg.kind != "deb" else []:
                group = self.root if step[0] == "pkexec" else self.user
                same = next((entry for entry in group if entry[0] == step), None)
                if same:
                    same[1].append(n)
                else:
                    group.append([step, [n]])
        self.steps = [["pkexec", "sh", "-c", self.root_script()]] if self.root else []
        self.owners = [[]] * len(self.steps) + [owners for _, owners in self.user]
        self.steps += [step for step, _ in self.user]

    def root_script(self):
        # shlex.join quotes every argument, so file names cannot become commands
        return "\n".join(f"if {shlex.join(step[1:])}; then echo '{MARK} {n} ok'; else echo '{MARK} {n} failed'; fi"
                         for n, (step, _) in enumerate(self.root))

    def warnings(self):
        debs = [str(pkg.path) for pkg, _ in self.items if pkg.kind == "deb"]
        if not debs:
            return []
        problem, _extra, removed = simulate_apt(debs)
        return ([problem] if problem else []) + (["Installing these REMOVES: " + ", ".join(removed)] if removed else [])

    def failed(self, log, codes):
        """Numbers of the items that were not installed, from the log and the exit codes so far."""
        bad = set()
        if self.root and codes:
            fine = {int(n) for n in re.findall(rf"^{MARK} (\d+) ok$", log, re.M)}
            for n, (_, owners) in enumerate(self.root):
                if n not in fine:
                    bad.update(owners)
        for code, owners in zip(codes, self.owners):
            if code:
                bad.update(owners)
        return bad

    def skip(self, log, codes):
        """Whether the next step only serves items that have already failed."""
        owners = self.owners[len(codes)]
        return bool(owners) and set(owners) <= self.failed(log, codes)

    @property
    def preview(self):
        steps = [step for step, _ in self.root + self.user]
        shows = [f"{pkg.name}: {method.shows.splitlines()[0]}" for pkg, method in self.items if method.shows]
        return "\n".join([shlex.join(s) for s in steps if s[:2] != HELPER] + shows)
