<p align="center">
  <img src="assets/org.linuxappinstaller.App.svg" alt="Linux App Installer icon" width="112" height="112">
</p>

<h1 align="center">Linux App Installer</h1>

<p align="center">
  Open any downloaded Linux software file, choose <b>how</b> to install it, and see the exact commands first.
</p>

<p align="center">
  <img src="assets/screenshot.png" alt="Four ways to install a .deb file, with APT recommended" width="640">
</p>

## What it does

Drop in a file, browse for it, or type its path. The app recognises the file by its content, recommends one install method and offers the others. Type an app name such as `vlc` instead to compare what APT, Snap and Flatpak offer.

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

- **Nothing hidden:** open a method to see its commands, or where its files will go.
- **Warnings first:** wrong architecture, missing dependencies, packages that would be removed, and AppImages that need FUSE 2.
- **Missing tools:** if a method needs a tool you don't have, it is installed first when your package manager offers it.
- **Clean removal:** the Installed tab removes what you installed with the app. Alien conversions, Docker images and anything a script or installer program set up are not tracked there.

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

Existing folders and commands that this app did not create are never overwritten.

## Safety

The app does not check whether software is trustworthy. Install only files from sources you trust: packages and scripts can run code with your rights, or as administrator. Administrator steps ask for your password through the system prompt (`pkexec`), or `sudo` in a terminal.

## Status

Real installs and removals of `.deb`, AppImage, `.tar.gz` and APT packages were tested in Ubuntu containers. RPM, Snap, Flatpak, Docker and disk image methods have not yet been tested with real installs.

## Development

```bash
make test   # unit tests; nothing is installed on your system
make deb    # build dist/linux-app-installer_<version>_all.deb
```
