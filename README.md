<p align="center">
  <img src="assets/org.linuxappinstaller.App.svg" alt="Linux App Installer icon" width="112" height="112">
</p>

<h1 align="center">Linux App Installer</h1>

<p align="center">
  Open any downloaded Linux software file, choose <b>how</b> to install it, and see the exact commands first.
</p>

<p align="center">
  <img src="assets/screenshot-home.png" alt="Start screen: drop or choose files, or type a path, link or app name" width="49%">
  <img src="assets/screenshot.png" alt="Four ways to install a .deb file, with APT recommended, or try it in a sandbox first" width="49%">
</p>

## What it does

Give it any of these:

- **Files:** drop them in, browse, or type a path. The app recognises a file by its content, recommends one install method and offers the others.
- **A link:** a direct download, or a GitHub project such as `github.com/owner/app`. It lists the release files that suit your computer, the best one first.
- **A name:** type `vlc` to compare what APT, Snap and Flatpak offer.
- **Several files:** they are installed together, with one password prompt.

| File | Ways to install |
|---|---|
| `.deb` | APT, dpkg then repair, GDebi, or unpack in your home folder without a password |
| `.rpm` | DNF, Zypper or rpm where available, convert with Alien, or unpack in your home folder |
| AppImage | Add to the menu, unpack, for all users, or run once |
| `.snap` | Sandboxed, classic or developer mode |
| `.flatpak`, `.flatpakref` | Only for you, or for all users |
| `.tar.*`, `.zip` | Only for you, or for all users; source code can be built |
| `.run`, `.sh`, programs | In a terminal, as administrator, or inside the app; a single program can be added as a command |
| `.iso`, `.img` | Write to a USB stick, or try in a virtual machine |
| Container image archives | Load into Docker |
| Arch packages | pacman, on Arch-based systems |

- **Nothing hidden:** open a method to see its commands, or where its files will go. *Look Inside* shows a package's files and the scripts it runs as administrator.
- **Checked downloads:** files are compared with the checksum their publisher lists on GitHub or in a file beside them, and with GPG signatures when you have the key. You can also paste a checksum. A file that fails is not installed, and the page says when a download could not be checked.
- **Sandbox:** try an AppImage, program, archive or `.deb` without installing it and without giving it access to your files. Some systems, such as Ubuntu 24.04, do not allow this by default.
- **Help when it fails:** common errors, such as a busy package manager, a full disk or a missing library, are explained, often with a button that repairs them.
- **Warnings first:** wrong architecture, missing dependencies, packages that would be removed, and AppImages that need FUSE 2.
- **Missing tools:** if a method needs a tool you don't have, it is installed first when your package manager offers it.
- **All your apps in one place:** the Installed tab opens and removes APT, RPM, Snap, Flatpak and unpacked apps, and offers to move leftover settings to the trash. Docker images and anything a script or installer program set up are not listed.
- **Updates:** for apps installed from a link, and AppImages that name their GitHub project, the Installed tab shows when a newer version is out. It asks the download server once, when you first open the tab. An update is offered the way the app was installed.
- **Shortcuts:** Ctrl+O chooses files, Ctrl+L goes to the text field, Ctrl+F searches your apps and Ctrl+W closes the window.

## Install

Needs Ubuntu 24.04 or newer, or another distribution with Python 3.10+, GTK 4 and libadwaita 1.5+.

```bash
git clone https://github.com/Majid-Ali-Watto/linux-app-installer.git
cd linux-app-installer
make deb-install   # builds the .deb and installs it with apt
```

To run it without installing:

```bash
sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 pkexec
make run
```

`linux-app-installer ~/Downloads/app.deb` opens a file directly. Remove the app with `make deb-remove`.

## Where files go

System packages are handled by your package manager. Everything else gets one folder per app:

| | Only for you | For all users |
|---|---|---|
| Files | `~/.local/opt/<app>` | `/opt/<app>` |
| Menu entry | `~/.local/share/applications` | `/usr/local/share/applications` |
| Terminal command | `~/.local/bin` | `/usr/local/bin` |

Existing folders and commands that this app did not create are never overwritten. Extra programs inside an archive get no terminal command when it would hide a system command such as `python3`.

## Safety

A matching checksum shows that a file is what its publisher released, not that it is harmless. Install only files from sources you trust: packages and scripts can run code with your rights, or as administrator. Administrator steps ask for your password through the system prompt (`pkexec`), or `sudo` in a terminal.

## Status

Every change is tested on GitHub with real installs and removals of `.deb`, RPM (Ubuntu and Fedora), AppImage, archive, Snap, Flatpak and Docker files, and by driving the window itself. For disk images, the tests only check that the virtual machine and the USB writer open. Zypper and pacman methods are untested.

## Development

```bash
make test   # unit tests; nothing is installed on your system (window tests need GTK 4 and a display)
make deb    # build dist/linux-app-installer_<version>_all.deb
```

`tests/ui_smoke.py` and `tests/real_installs.py` install real software, so run them only on throwaway machines; GitHub Actions does it for every push. Pushing a tag such as `v1.0.0` publishes a release with the `.deb` and its checksum.
