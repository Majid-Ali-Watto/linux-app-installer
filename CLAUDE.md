# Linux App Installer

GTK 4 / libadwaita desktop app in plain Python (standard library + PyGObject, no pip packages). It detects a software file, offers several install methods and runs the chosen one.

## Commands

- `make run`: start from this folder
- `make test`: all unit tests; one test: `python3 -B -m unittest tests.test_installer.UserInstall.test_deb_without_root`
- Lint: `uvx ruff check --select F,E9 .`
- `make deb`: build the package; the version is `VERSION` in `appinstaller/__init__.py`

## Layout

- `appinstaller/detect.py`: file type by content, package details, warnings. `inspect(path)` returns a `Package` or raises `Unsupported` with a message for the user.
- `appinstaller/methods.py`: `BUILDERS` maps each kind to its list of `Method`s; `prepare()` adds install steps for missing tools and leaves exactly one method recommended.
- `appinstaller/stores.py`: search by app name in APT, Snap and Flatpak.
- `appinstaller/userinstall.py`: helper run as a separate process for files no package manager tracks (install, build, remove, run in terminal).
- `appinstaller/history.py`: the Installed list, in `~/.local/share/linux-app-installer/installed.json`.
- `appinstaller/verify.py`: checksums and GPG signatures; a mismatch sets `pkg.damaged`, which blocks every method.
- `appinstaller/download.py`: links and GitHub releases (https only). `updates.py` compares a history record's `source` with the latest release.
- `appinstaller/failures.py`: `KNOWN` maps error text in the log to an explanation and repair steps.
- `appinstaller/batch.py`: several files at once; all root steps become one `pkexec sh -c` script.
- `appinstaller/apps.py`: every app on the computer, its menu entry, removal command and leftover folders. `target(undo)` identifies an app.
- `appinstaller/contents.py`: files and scripts inside a package.
- Interface, no install logic: `app.py` (window, choosing), `runpage.py` (running, log, repair), `installed.py` (Installed tab), `ui.py` (shared pieces).

## Rules

- Steps are argument lists, never shell strings. When `sh -c` is needed, pass paths as `"$1"`, not inside the script; `batch.py` is the exception and quotes with `shlex.join`.
- Root goes through `pkexec`, one call per method where possible, since each call asks for the password. Never run the app or `userinstall.py` as root.
- Every method shows what it does before it runs: the commands, or `shows` for helper steps.
- A method that can be reversed sets `undo`; without it the install is not listed under Installed.
- `userinstall.py` only replaces or deletes folders holding its `.linux-app-installer` marker, and only symlinks pointing into them.
- `userinstall.py` runs as a script, so it must not import from the package.
- Keep it working on Ubuntu 24.04 (GTK 4.14, libadwaita 1.5): no `Adw.Spinner`, no CSS `var()`.
- Escape text with `esc()` in Adw titles and subtitles; they are parsed as markup.
- Leftover settings go to the trash, never deleted, and only folders that match the app's name exactly.
- Files inside a package are untrusted: a symlink may point anywhere, so check `resolve()` before reading and use `os.replace()` to write.
- Errors go to `window.problem()` (a dialog); toasts cut long text and disappear.
- Buttons repeated on every row pass `speak=` to `button()`, for screen readers.
- Slow work goes through `in_background()`; only touch widgets in its callback or `GLib.idle_add`.

## Adding a file type

Add it to `KINDS` and `identify()` in `detect.py`, add a builder to `BUILDERS`, add missing tools to `TOOLS`, then a test. `test_every_kind_offers_one_recommended_method` covers new kinds automatically.

## Testing

Unit tests use a temporary home folder. `tests/test_window.py` builds the window without showing it and is skipped without a display. `tests/ui_smoke.py` (drives the window) and `tests/real_installs.py` install real software: run them in a container, never on the host. CI runs both on every push; Snap, Flatpak, Docker and disk images are only covered there.

## Releasing

Set `VERSION`, then push the tag `v<VERSION>`; `release.yml` tests and publishes the `.deb` with `SHA256SUMS`.
