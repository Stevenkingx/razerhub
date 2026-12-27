# OpenRazer 3.12.5

This is the work of the [OpenRazer project](https://openrazer.github.io) and its contributors, unchanged, under the
GNU General Public License, version 2 or later (`LICENSE`). RazerHub knows hundreds of keyboards, mice, mousepads and
accessories thanks to them.

Taken from https://github.com/openrazer/openrazer, tag `v3.12.5`
(sha256 of the archive: `d82e2b18d1f9abe5ab5f0565c0ffee5fe0eeecd406134749db921093b23f515b`):

| Here | There |
|---|---|
| `driver/` | `driver/` (without its Makefile) |
| `openrazer_daemon/` | `daemon/openrazer_daemon/` |
| `openrazer/` | `pylib/openrazer/` |
| `razer.conf` | `daemon/resources/razer.conf` |

`driver/` is the source of kernel modules. RazerHub compiles it as an ordinary library instead (see `native/`), so that
nothing has to be loaded into the kernel. To update: replace these files with those of the new tag, change the version
and the hash above, run `tools/make_catalog.py` and the tests.
