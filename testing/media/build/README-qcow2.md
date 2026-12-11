<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# IsardVDI minimal test desktop image (`isard-test.qcow2`)

The smallest practical **bootable** disk image for exercising IsardVDI desktops
and **every viewer** end-to-end. It is the operating-system companion of the
iPXE `testing/media/isard-test.iso`: that ISO proves network boot but cannot do
RDP because it is not an operating system.

**Version:** this is **v3**. v3 makes keyboard and mouse reach the console
session (SPICE, noVNC): Alpine's Xorg discovers input devices only through
udev, and v1/v2 ran `mdev`, so the console X server had no keyboard or pointer
at all (RDP worked, xorgxrdp has its own input drivers). v3 runs `eudev`, adds
a writable ext4 `/data` partition and the probes below (input log, writer,
iperf3/echo, dropbear, diagnosis, audio). v2 requested DHCP option 121 for the
overlay's return route to user-VPN clients; v1 lacked it.

The build writes `testing/media/isard-test.qcow2`; **on the downloads registry
the file name is versioned** (`isard-test-v1.qcow2`, `isard-test-v2.qcow2`, now
`isard-test-v3.qcow2`) **and a name is never reused**: installations identify a
registry entry by its file name (`url-isard`), so an install that already
downloaded `isard-test-v2.qcow2` would never fetch a new image published under
the same name. The catalogue name stays «IsardVDI test desktop», which is what
the tests look up.

Built by [`build-qcow2.sh`](./build-qcow2.sh) (+ [`qcow2-files/configure.sh`](./qcow2-files/configure.sh)
and [`qcow2-files/kernel.config`](./qcow2-files/kernel.config)):

```sh
docker run --rm --privileged -v "$PWD/testing/media:/w" alpine:3.24 sh /w/build/build-qcow2.sh
```

`--privileged` is only a fallback for the BIOS GRUB install (a loop device, if
`grub-bios-setup`'s image-file mode is refused); otherwise only the Alpine
mirror and kernel.org are used. The build prints the final size, the sha256 and
a per-layer size breakdown, and writes `isard-test.qcow2.packages.txt` (exact
version of every binary package — the GPL source provenance).

Set `KERNEL_MODE=virt` to build with Alpine's `linux-virt` + an initramfs
instead of the own kernel (larger, but no kernel compile); the default
`KERNEL_MODE=own` builds a pinned kernel.org kernel with everything built in.

## What it does when it boots as a desktop

1. **Boots unattended** on BIOS (SeaBIOS) and UEFI (OVMF), from a **virtio** or
   a **SATA** disk — one image, GRUB installed for both `i386-pc` and
   `x86_64-efi` (removable-media path, no NVRAM entry needed).
2. **DHCPs every ethernet NIC** — the default NAT NIC and the isard-vpn
   `wireguard` overlay NIC — requesting the classless-static-routes option
   (121), so the overlay's `10.0.0.0/14`-via-`10.2.0.1` **return route to
   user-VPN clients** is installed (without it, replies to a 10.0.0.x client
   leave by the NAT default and are lost). It also applies the DHCP-provided
   MTU (1386 on the overlay). The leases are printed to the **serial console**
   (`ttyS0`, which IsardVDI logs) and the **video console**.
3. Runs **`qemu-guest-agent`** — IsardVDI reads the guest IP through it.
4. Runs a **minimal console X session** (Xorg `modesetting` on the QXL
   framebuffer + an `xterm`) so the **SPICE viewer** shows an image.
5. Runs **`xrdp` + `xorgxrdp`**, authenticating the default IsardVDI guest
   account, so the **RDP viewers** (file-rdpgw, file-rdpvpn, browser-rdp) work.
6. Runs **`eudev`** (no hardware database), so the console Xorg gets the PS/2
   keyboard and mouse and the USB tablet; the kernel also has UHCI/EHCI, so the
   tablet works whatever USB controller libvirt puts.
7. Mounts an empty **ext4 `/data`** partition (32 MiB) and logs every key and
   button that reaches either X server to `/run/isard/input.log`.
8. Opens **no port but xrdp's 3389**: iperf3, the echo service, the diagnosis
   port (TCP 5202) and dropbear are started on demand, with a time limit,
   through `guest-exec` or by typing `isard-netsvc start` on the console
   (tty1 logs in as root, so the privileged echo port 7 needs nothing else).

## Test probes (v3)

Everything is reachable through the guest agent (`guest-exec`), which is how
the tests drive it; each probe answers one test and says in which hop it fails.

| Piece | What it does | Test that uses it |
|---|---|---|
| `eudev` + UHCI/EHCI | Xorg sees keyboard, mouse and tablet | input through SPICE and noVNC |
| `isard-inputlog` | one line per key/button that reaches an X server (XI2 raw events): X server time (ms, monotonic), uptime, wall clock, display (`:0` console, `:10` RDP), keycode; to `/run/isard/input.log` and `ttyS0` | input per viewer against the `virsh send-key` control; key-to-guest latency |
| `evtest` | reads `/dev/input/event*`: did the event reach the **kernel** | hypervisor-to-kernel hop |
| ext4 `/data` + `isard-writer` | `write N [KiB]` writes fsync'd files and their sha256 to `/data/writer/SUMS`; `verify [DIR]` counts good/bad/missing; `bench [N]` fsync'd 4 KiB write latency (with a tmpfs baseline) and sequential throughput | fsfreeze, the consistent copy of a running desktop, guest write latency |
| `isard-netsvc` | `start [SECONDS]` (default 300) starts an iperf3 server (5201), a TCP/UDP echo (7, busybox `nc`) and the **diagnosis port** (TCP 5202, `ISARD_DIAG_PORT`: each connection gets one full `isard-diag` run and is closed), all killed after the time limit; `stop` closes them, `status` lists them. Runs from `guest-exec` or from the console (SPICE/noVNC, tty1 is root) | throughput/MTU and network QoS, the per-port guest firewall, reading the diagnosis over the VPN without the guest agent or the hypervisor (isard-check) |
| `dropbear` | key-only, root refused, stopped at boot; host keys are made when it starts (tmpfs `/etc`), none in the image | the bastion's inner SSH hop |
| `isard-diag` | input devices (kernel and X), udev, NICs, routes, mounts, `/data`, agent, services, listening sockets, last input events; `--serial` also to `ttyS0` | "where does it break" in one call |
| `notify-send` (stand-in) + `runuser` + `wall` | records uid, user, `DISPLAY`, `DBUS_SESSION_BUS_ADDRESS` and arguments to `/run/isard/notify.log`; `/run/user/1000` exists | the engine's notifier path `guest-exec` → `runuser` → `notify-send` (desktop notifications) |
| HDA audio + `isard-tone [SECONDS]` | plays a generated 500 Hz square tone (S16LE stereo 48 kHz WAV) with `tinyplay`, logged to `/run/isard/audio.log` | SPICE playback channel (tone vs. silence) |

## Validation (v3)

Run on a real IsardVDI (desktop started by the engine, q35 + QXL + virtio,
`qemu-xhci` + USB tablet, HDA `ich9`), with the integration suite
(`testing/integration/test_viewers_real_guest.py`): input through `virsh
send-key` (the viewer-free control), SPICE (inputs channel), noVNC (through
isard-websockify) and RDP (FreeRDP) all reach `isard-inputlog`; on v2 the same
SPICE and noVNC keys reach the kernel but never Xorg. fsfreeze freezes and
thaws `/data`; files written with `isard-writer` all verify on a frozen
`backup-begin` copy attached back to the guest; iperf3, TCP/UDP echo and the
diagnosis port answer from the VPN only after `isard-netsvc start`, whether it
was run through `guest-exec` or typed on the console over SPICE (and stopped
over noVNC); dropbear accepts a temporary key
and refuses another key and root; the SPICE playback channel carries the tone
and is silent without it; nothing but 3389 listens at boot.

### v2 validation

Besides booting on every BIOS/UEFI × virtio/SATA combination, the image is
exercised end to end by the project's own viewer tooling — the I+D RDP probe
(direct X.224 to the guest's xrdp **and** the full RD-Gateway/MS-TSGU chain
through rdpgw) and the per-viewer byte counters — and every viewer connects to
the running desktop with a passing negative control: SPICE (first image), RDP
over the VPN and through the gateway, browser RDP (Guacamole) and browser noVNC.
It is therefore a real end-to-end fixture for the viewer tests that today rely
on a fake in-process RDP guest.

| user | password |
|------|----------|
| `isard` | `pirineus` |

These are the default IsardVDI guest credentials used throughout the codebase.
This is a **public test image**; the password is stored as a fixed-salt SHA-512
crypt hash so the build stays byte-reproducible. Do not reuse these anywhere
real. Set a desktop's `guest_properties.credentials` to `isard`/`pirineus` and
xrdp authenticates its local PAM account against them. `root` is locked.

## Architecture

**Read-only erofs root + tmpfs overlays.** The root filesystem is a compressed,
read-only **erofs** (lz4hc). An early OpenRC service (`isard-rw`, sysinit)
overlays `/etc`, `/var`, `/home` and `/root` with a tmpfs upper so the running
system can write there; `/` and `/usr` stay read-only. `/tmp` and `/dev/shm`
are tmpfs. This makes the root bit-reproducible (erofs is built deterministically)
and needs no initramfs — the kernel mounts the erofs root directly by PARTUUID.

**Own kernel, everything built in.** The kernel is built from a pinned
kernel.org tarball (verified by sha256) with `make tinyconfig` + a small
[`kernel.config`](./qcow2-files/kernel.config) fragment, so every driver the
guest needs is built in (`=y`): virtio blk/net/pci/console/scsi/rng/balloon/input,
AHCI/SATA + `sd_mod`, e1000/e1000e/8139, `af_packet`, QXL/bochs/virtio-gpu + a
minimal DRM, `erofs`, EFI stub + GPT, evdev/hid, vfat for the ESP; v3 adds
USB UHCI/EHCI (the tablet behind any controller), ext4 (`/data`), KVM guest +
`PTP_1588_CLOCK_KVM` (guest clock aligned with the host's, for timestamps),
ACPI PCI hotplug (a disk attached live, used by the consistent-copy test) and
HDA audio with the generic codec (QEMU's `ich9` sound). No loadable modules, no
initramfs. The result is **~3.1 MiB** versus Alpine's ~12 MiB `linux-virt`.

**udev, not mdev.** `udev`, `udev-trigger` and `udev-settle` run in sysinit;
`eudev-hwids` (the hardware database) is not installed: keyboard, mouse and
tablet need only the `input_id` builtin. The xrdp session's Xorg keeps
`AutoAddDevices off`, so it never grabs the console's devices.

**First RDP login after boot.** Two fixes, both found by the input tests:
the hostname resolves from `/etc/hosts` (an unanswered DHCP DNS cost 10 s per
lookup, and xauth and xrdp-sesman look the name up when a session starts), and
`xrdp-waitforx` is wrapped: its first `XOpenDisplay` can hang for its whole
fixed 30 s when it races the Xorg that sesman has just started (reproduced
outside xrdp, about one start in ten), while a new attempt on the same server
gets in at once, so a hung attempt is retried (6 s each, up to 5) and every
other exit code passes through. v1/v2 have the same race.

**`/data`.** A fourth GPT partition, ext4, made at build time with a fixed UUID
and hash seed and `E2FSPROGS_FAKE_TIME`, so it is byte-identical per build; it
is mounted by UUID (virtio or SATA alike) by the `isard-data` service. It is
the only part of the disk the guest writes to, so the desktop's qcow2 grows
once it is used: the size test runs on the freshly downloaded disk.

**No llvm/gallium GL stack (the single biggest size win).** Alpine's
`xorg-server` hard-links `libGL.so.1 → mesa`, and `mesa`'s gallium DRI driver
pulls `libLLVM` (~170 MiB). `xorg-server` is mandatory (xrdp's RDP video driver
is an Xorg DDX). A 2D `xterm` over `modesetting`/`xorgxrdp` never creates a GL
context, so the build **disables GLX/glamor** and **deletes `libLLVM`, the
gallium DRI drivers, Vulkan and the SPIR-V tools** (the small `libgbm`/`libGL`
loader is kept — `modesetting_drv.so` needs `libgbm`).

**X audit.** The image keeps exactly two Xorg video drivers: `modesetting`
(console X on the QXL framebuffer) and `xrdpdev` (xorgxrdp's own DDX for the RDP
session). Every other DDX, the GLX extension and the unused X font directories
(100dpi/75dpi/Type1/cyrillic) are removed; the bitmap `misc` fonts that
`xterm -fn fixed` uses are kept. Docs, man pages, locales and the fontconfig
cache are stripped too.

## Size

Absolute priority is size. The image is **Alpine Linux** (musl + busybox +
OpenRC, no systemd, no dbus), the own kernel, `linux-firmware-none`, and only
the packages the jobs above need. Each layer is measured by the build into
`isard-test.qcow2.sizes.txt` (installed KiB):

```
<!-- SIZES: regenerated by the build into isard-test.qcow2.sizes.txt -->
kernel        3161 KiB  (own 6.18.64 bzImage, no modules; v2: 2849 KiB)
base       +  11280 KiB  (alpine-base, busybox/OpenRC, linux-firmware-none)
xorg       + 268412 KiB  (xorg-server pulls mesa -> llvm; stripped below)
term       +   1960 KiB  (xterm + font-misc-misc)
rdp        +   9232 KiB  (xrdp + xorgxrdp + openssl)
agent      +   7844 KiB  (qemu-guest-agent)
udev       +    952 KiB  (eudev + init scripts, no hwids)
probe      +    168 KiB  (evtest + xinput)
net        +    212 KiB  (iperf3)
ssh        +    488 KiB  (dropbear)
user       +     48 KiB  (runuser)
audio      +    120 KiB  (tinyalsa: tinyplay, no alsa-lib)
wall       +     24 KiB  (util-linux's wall binary alone: the engine's notifier calls it)
trim       - 234028 KiB  (delete llvm/gallium GL, extra DDX, docs/locales/fontcache)
                          final installed rootfs ~65 MiB
erofs        30864 KiB  (lz4hc-compressed read-only root)
data         32768 KiB  (ext4 /data, empty: a few KiB in the qcow2)
qcow2        30079 KiB  (30,801,408 bytes; zstd-compressed, free space zero)
```

The v3 additions cost about 2 MiB installed and **under 1 MiB** in the final
qcow2 (v2: 29,697,024 bytes). The dominant installed layer is Xorg's
`mesa→llvm`; removing the GL stack (unused by a 2D session) is what makes the
image small. The own kernel replaces the ~12 MiB `linux-virt` + ~6 MiB
initramfs with a single ~3.1 MiB `vmlinuz`.

## Reproducibility — bit-for-bit

**Two consecutive builds produce an identical sha256**
(v3: `4436dec7c5d8c8ac65ea27492f8efe043fa099b2d37388baa5944229643d1cb8`, 30,801,408 bytes;
v2 was `12af9c1abbbb8de55b3eed28522b93e047e83314788a9a1bda0f39459a2aa5bb`). How:

- The Alpine release branch (`v3.24`) **and every top-level package version**
  are pinned; the kernel is pinned by tarball **sha256**.
- `SOURCE_DATE_EPOCH` is fixed, and the kernel build exports
  `KBUILD_BUILD_TIMESTAMP`/`USER`/`HOST` so the kernel carries no wall-clock,
  user or host.
- The erofs root is built mount-free and deterministically (`mkfs.erofs` with a
  fixed `-T` timestamp, fixed `-U` UUID, `--all-root`, sorted entries); the ESP
  is `mkfs.fat --invariant` + `mcopy`; the GPT uses fixed GUIDs; the account
  password uses a fixed salt; GRUB (`grub-mkimage`) and `qemu-img` honour
  `SOURCE_DATE_EPOCH`.
- The one class of install-time randomness is removed at build time and
  **regenerated on first boot** into the writable `/etc` overlay: xrdp's
  post-install bakes a random RSA key (`rsakeys.ini`) and a random self-signed
  TLS cert; both are deleted from the image and recreated by the
  `isard-xrdp-cert` service at boot (via `openssl` + `xrdp-keygen`). The
  fontconfig cache and logs are dropped too. dropbear's host keys are never
  in the image (its init script makes them when it is started).
- The ext4 `/data` partition is made with a fixed UUID, a fixed directory hash
  seed and `E2FSPROGS_FAKE_TIME=$SOURCE_DATE_EPOCH`.

Caveat (cross-time): only the top-level packages are pinned; their dependencies
are not, and Alpine has no `snapshot.debian.org`-style time-pinned mirror. When the
`v3.24` branch updates a dependency, the same tree builds a different image with no
error: the v3 published first (`378a14e9…`, 30,798,848 bytes, built on 2026-12-08)
no longer reproduces, and the published v3 is the rebuild above. The exact versions
built against are recorded in
`isard-test.qcow2.packages.txt` (GPL source provenance: `git.alpinelinux.org/aports`
+ each APKBUILD's upstream, or `apk fetch --source <pkg>`).

## Updating to a new version

Pinned versions are not archived anywhere, so when one disappears from the
Alpine mirror (or the kernel tarball is removed from kernel.org) the build
**stops with a clear message naming the version that is gone**. To recover:

1. **Everything to bump is in one block** at the top of
   [`build-qcow2.sh`](./build-qcow2.sh): `ALPINE_VER`, `KVER` + `KSHA` (the
   kernel tarball sha256), and the `PV_*` package pins. Nothing else hardcodes a
   version.
2. Find the new version on the mirror
   (`https://dl-cdn.alpinelinux.org/alpine/v3.24/<main|community>/x86_64/`) or,
   for a new Alpine branch, bump `ALPINE_VER` (the branch is derived from it).
   For the kernel, pick a new `KVER` from kernel.org and set `KSHA` to the
   published `sha256sum` of `linux-<KVER>.tar.xz`.
3. Edit only that block and re-run the build.
4. **Re-run the full test matrix** on the rebuilt image (this is what the build
   verifies functionally): BIOS and UEFI boot × virtio and SATA disk; DHCP on
   both NICs incl. the overlay MTU and the option-121 return route; SPICE
   channel + first image; RDP over the
   VPN and through the gateway (with a bad-password negative control); browser
   RDP; browser noVNC with a real user session; input through `virsh send-key`,
   SPICE, noVNC and RDP seen by `isard-inputlog`; fsfreeze and the frozen copy;
   iperf3/echo and dropbear on demand; SPICE audio; and two consecutive builds
   give the same sha256. Most of it is `testing/integration/test_viewers_real_guest.py`
   (`E2E_TEST_DESKTOP_ID=<desktop>` drives a pool-imported build as-is).
