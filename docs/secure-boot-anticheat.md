# Secure Boot & anti-cheat assistant

`razerhub secureboot`, or **Secure Boot & anti-cheat** in the sidebar and the tray menu.

Fedora with its stock kernel only. Tested on Fedora 45 (KDE), kernel 7.3.6, NVIDIA 620.73 from RPM
Fusion and OpenRazer 3.12.5, where it took Fortnite from "does not recognize a Machine Owner Key" to
starting. Nothing else has been tried yet; reports are welcome.

## The problem

RazerHub does not need a kernel driver of its own (see the README). This is about computers that have OpenRazer's or
NVIDIA's. OpenRazer's kernel driver is compiled on your computer (DKMS). So is NVIDIA's (akmods). With Secure
Boot on, the kernel only loads signed drivers, so both tools sign what they build with a key they
generate on your machine, and you enroll that key in the firmware as a *Machine Owner Key* (MOK).

Easy Anti-Cheat for Linux v2, which Fortnite uses since its Linux beta (December 2026), requires
Secure Boot **and** that every enrolled MOK is a well-known distribution key. A key made on your
machine could just as well sign a cheat, so while it is enrolled the game shows:

> This game does not recognize a Machine Owner Key (MOK) enrolled on this system. Remove it.

Remove the key and the drivers stop loading. Keep it and the game does not start.

## What the assistant does

[Universal Blue](https://universal-blue.org) (the project behind Bazzite) builds the same drivers for
Fedora's kernels and signs them with its own key, which is on Epic's list. The assistant:

1. **Enrolls Universal Blue's key** in the firmware. You confirm it on the blue *MOK management*
   screen at the next restart.
2. **Replaces the locally built drivers** with Universal Blue's signed build of the same version,
   for the running kernel. One restart, no blue screen. Your own key is still enrolled at this
   point, so if something does not load, *Undo everything* brings the old drivers back.
3. **Removes the keys the anti-cheat rejects**, each with your confirmation. Second blue screen.

It also adds the kernel options the anti-cheat needs when they are missing (`lockdown=integrity`,
`iommu.passthrough=0`, `sysctl.kernel.kexec_load_disabled=1`) and lists the requirements it can
read: Secure Boot, TPM 2.0, kernel lockdown, kexec, IOMMU, the BPF security module. For the IOMMU it looks at
the `iommu.passthrough=0` option itself, as Epic's launcher does: the kernel may still give an AMD graphics card a
direct mapping, and the launcher accepts that.

Without an NVIDIA card (or with the driver not in use) only OpenRazer is touched.

Three restarts in total. RazerHub is not on screen during the blue screen, so before each one the
window shows what it will look like and what to choose, and after each restart the tray reopens the
assistant where it left off. If the blue screen is missed (it waits 10 seconds), Fedora starts
normally and the assistant offers to ask again.

## What changes on the computer

| Where | What |
|---|---|
| Firmware (MOK list) | Universal Blue's key added; the keys you select removed |
| `/lib/modules/<kernel>/extra/openrazer/`, `.../extra/nvidia/` | signed module files; what they replace is kept in `/var/lib/razerhub/secureboot/backup/` |
| DKMS | `openrazer-driver` is unregistered so it is not rebuilt next to the signed one. The package stays (udev rules, daemon dependency) |
| `/etc/dnf/dnf.conf` | a marked `excludepkgs=` block, see below. An exclude line of your own is merged into it and restored on undo |
| Kernel command line | the options above, through `grubby`, only if missing |
| `/var/lib/razerhub/secureboot/` | state and backups |
| `~/.config/razerhub/secureboot.json`, `~/.cache/razerhub/secureboot/` | what the next restart is expected to do; downloaded modules |

### Held-back packages

A new kernel or driver would be rebuilt locally and signed with the key that is no longer trusted.

* **OpenRazer only:** `openrazer-kernel-modules-dkms` is held. Kernel updates arrive as usual; after
  one, the Razer effects are missing until the signed driver for that kernel is installed (the
  assistant offers it), the rest of the system is unaffected.
* **With NVIDIA:** the kernel and the NVIDIA packages are held too, so the computer never starts a
  kernel without a graphics driver. RazerHub checks once a day and tells you when Universal Blue has
  published drivers for a newer kernel; installing them from the assistant also installs that kernel
  from Fedora's repositories. Expect kernel updates a day or two later than usual.

## What it relies on

* **Universal Blue's key.** You trust that project to sign kernel code for your machine, the same
  trust every Bazzite, Bluefin and Aurora user places in it. The certificate is bundled
  (`razerhub/secureboot/data/`, from [ublue-os/akmods](https://github.com/ublue-os/akmods)) and pinned
  by hash.
* **Signatures, not download locations.** The modules come from `ghcr.io/ublue-os/akmods` and
  `akmods-nvidia-open`. Before anything is installed, each module's signature is verified
  cryptographically against the bundled certificate and its target kernel is checked, once by the
  downloader and again by the root helper on its own copy. A tampered or mismatched file is refused.
* **Epic keeps accepting that key**, and Universal Blue keeps publishing for Fedora's kernels.
  Neither is in RazerHub's hands.

The root helper (`razerhub/secureboot/helper.py`) runs through `pkexec`, only for the three changes
above and for undo.

## Limits

* Fedora Workstation/KDE/etc. with the stock kernel. Not Ubuntu, Arch or openSUSE (no equivalent
  source of signed OpenRazer modules), not kernels from COPRs (CachyOS, Nobara). Image-based Fedora
  (Bazzite, Silverblue with Universal Blue) already ships signed drivers.
* NVIDIA: only RPM Fusion's `akmod-nvidia` with the open kernel modules (GTX 16xx / RTX 20xx and
  newer). The signed module must be the same version as the installed driver; if Universal Blue has
  moved to a newer one, the NVIDIA packages are updated to match when the repositories have it.
* Other locally built drivers (VirtualBox, v4l2loopback, xone...) are not replaced. The assistant
  shows which key signs them before you remove it; they stop loading when it is gone.
* Older kernels keep drivers signed with the removed key and start without them.
* The update path (new kernel plus drivers) uses the same code as the first install but has only
  been run against a kernel that was already current. Treat the first real kernel update as a test.
* The MOK password on the blue screen is fixed (`12345678`, digits because that screen uses the US
  layout). It only proves that the person at the keyboard agrees with a request that root already
  made; it is not a secret.

## After changing the motherboard or clearing the firmware

The key enrollment and the firmware settings (Secure Boot, TPM, IOMMU) live on the board; everything
else is on the disk. Open the assistant: it finds the key missing and starts at step 1, and the
other steps are already done.

## Undo

*Undo everything* restores the backed-up drivers, registers OpenRazer with DKMS again, releases the
held packages, removes the kernel options it added and, if the computer's own signing key was
removed, asks for it to be enrolled again at the next restart. Universal Blue's key stays enrolled;
remove it with `sudo mokutil --delete` if you want.

## Command line

```bash
razerhub secureboot            # open the assistant
razerhub secureboot status     # keys, drivers, requirements and the next step, as text
razerhub secureboot status --json
```

## Sources

* Epic Online Services, [Introducing Easy Anti-Cheat Linux v2](https://onlineservices.epicgames.com/news/introducing-easy-anti-cheat-linux-v2) and
  [EAC Linux v2 brings Fortnite to Linux in beta](https://onlineservices.epicgames.com/news/eac-linux-v2-brings-fortnite-to-linux-in-beta)
* Easy Anti-Cheat, [Linux setup](https://www.easy.ac/support/articles#linux-setup)
* Fedora Discussion, [To what extent is Fedora Workstation good to go for Easy Anti-Cheat v2?](https://discussion.fedoraproject.org/t/to-what-extent-is-fedora-workstation-good-to-go-for-easy-anti-cheat-v2/204992)
