# OC Tunneled Config Sync

The [OpenCreator Config Sync](https://github.com/pappicio/oc-cfg-sync) for the **SBC** (Raspberry, Radxa, Orange Pi...) of a
Creator 5: a small "Beyond Compare" for Klipper configs. It keeps the config of the SBC aligned with the official **SoC config**
published in [opencreator-fs](https://github.com/FlashForge-C5-Modding-Group/opencreator-fs) (`fs/usr/data/config`), by file, section,
macro and line. It knows the differences that the tunnel needs, asks before every write and makes a backup first. All in Python,
standard library only: nothing runs on the printer, nothing to compile.

> **Disclaimer:** use this plugin at your own risk. The author takes no responsibility for any damage to the printer,
> to prints, to property or to people caused by using it.

```sh
oc-plugin install https://github.com/pappicio/oc-tunneled-cfg-sync
```

Page: `http://opencreatorsbc.local:8791/`, also in the menu of Mainsail.

## Printer or SBC?

The page, the rules and the source are the same as in the version for the printer; this one is next to the files that it changes, and
in tunneled mode it works with the printer off too. **One is enough**: the installer stops if the printer already has its own. Before
stopping it copies the settings here, so to move it: install it here (it stops), `oc-plugin remove oc-cfg-sync` on the printer,
install it here again. Not copied: the Moonraker API key and a customized `rules.json`. The backups are already on the SBC.

## What is compared

| Printer mode | Source | Compared with |
|---|---|---|
| **Tunneled** | opencreator-fs on GitHub | the Klipper config of this SBC, with the tunnel rules (paths, serial ports, beeper) |
| **SoC** | opencreator-fs on GitHub | the config of the printer, through its Moonraker, 1:1 |

The mode is read from the API Server of the printer; while the printer is off the last mode stays. After a switch the page starts over,
and a write prepared for the other machine is refused.

How to use the page: [manual of oc-cfg-sync](https://github.com/pappicio/oc-cfg-sync#quick-start) (quick start, compare view, own
settings in `my-printer.cfg`, backups, config check, rules).

## Read-only: different on purpose

Some macros must differ between SoC and SBC: `[gcode_macro _OC_FIRST_SETUP]`, for example, tells the owner of a tunneled printer to
calibrate what the SoC reads from FlashForge's files. **Settings > Read-only** lists them, one per line:

| Line | What it covers |
|---|---|
| `[gcode_macro NAME]`, `[section]` | the whole macro or section, in any file |
| any other text, as in the compare view | that line only, e.g. `pin: PA1` |

`*` is anything, upper and lower case are the same. They get a light blue dot and do not count as differences. **View** shows the two sides,
without copying or editing; in a section with a read-only line that line is skipped and the rest works as usual, without **Replace**.
Only in tunneled mode. An empty list turns it off; **Restore defaults** puts back the one of `rules.json` (`read_only`).

## What it installs or checks

The OpenCreator plugins work together, so installing or updating any of them checks that these are present on both
machines, and installs the missing ones:

| Machine | Plugin | What it is for |
|---|---|---|
| Creator 5 | [opencreator-mdns](https://github.com/pappicio/opencreator-mdns) | the name `opencreatorsoc.local` |
| Creator 5 | [api-server](https://github.com/pappicio/api-server) | dashboard of the Creator, SoC / tunneled switch, sync with the SBC |
| SBC | [oc-tunneled-mode-monitor](https://github.com/pappicio/oc-tunneled-mode-monitor) | dashboard of the SBC, SoC / tunneled switch, sync with the Creator |
| SBC | [oc-tunneled-mdns](https://github.com/pappicio/oc-tunneled-mdns) | the name `opencreatorsbc.local` |

For itself, this plugin also installs or checks:

- the Mainsail menu entry of the SBC

- After `oc-plugin link` nothing asks for a password. Without the link the installer asks user, SSH port and password of the
  other machine; the password goes to `ssh` only and is not stored.
- **An update asks nothing** when everything is there. During a print nothing is installed on the other machine.
- **Uninstalling** removes only this plugin, never the ones in the table.

## Files

- Settings: `~/printer_data/oc_cfg_sync_data/settings.conf`. A `rules.json` in the same folder replaces the one of the plugin.
- Backups: `~/printer_data/config/oc-cfg-sync-backup/<date>/`. The file is copied as it is at that moment, before every write.
- What is downloaded stays in memory. Log: `oc-plugin logs oc-tunneled-cfg-sync`
- Removing the plugin keeps settings and backups.

## Tests

`sh test/run_tests.sh` (git, Python, Playwright and Chrome): the same tests of oc-cfg-sync, on two simulated Moonraker.
