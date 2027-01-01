# OC Tunneled Config Sync

The [OpenCreator Config Sync](https://github.com/pappicio/oc-cfg-sync) for the **SBC** (Raspberry, Radxa, Orange Pi...) of a
Creator 5: a small "Beyond Compare" for Klipper configs. It keeps the config of the SBC aligned with the official **SoC config**
published in [opencreator-fs](https://github.com/FlashForge-C5-Modding-Group/opencreator-fs) (`fs/usr/data/config`), by file, section,
macro and line. It knows the differences that the tunnel needs, asks before every write and makes a backup first. All in Python,
standard library only, nothing to compile. It also compares the **printer and the SBC** with each other, in both directions,
calibrations included.

> **Disclaimer**
>
> This plugin is provided "as is", without warranty of any kind, express or implied. Whoever installs or uses it does so entirely at
> their own risk and under their own full responsibility. To the maximum extent permitted by law, the author accepts no
> liability of any kind for any damage, loss or injury, direct or indirect, to the printer, to prints, to property, to data or
> to people, arising from installing it, using it or not being able to use it. By installing it you accept these terms.

```sh
oc-plugin install https://github.com/pappicio/oc-tunneled-cfg-sync
```

Page: `http://<SBC IP>:8791/`, also in the menu of Mainsail.

## Printer or SBC?

The page, the rules and the source are the same as in the version for the printer; this one is next to the files that it changes, and
in tunneled mode it compares the repository with the SBC with the printer off too. **One is enough**: the installer stops if the printer already has its own. Before
stopping it copies the settings here, so to move it: install it here (it stops), `oc-plugin remove oc-cfg-sync` on the printer,
install it here again. Not copied: the Moonraker API key and a customized `rules.json`. The backups are already on the SBC.

## The two sides

Two menus at the top choose what is compared. The **left** side is read, the **right** side is written.

| Left | Right | How |
|---|---|---|
| **Repo** (opencreator-fs on GitHub) | **SBC** | with the tunnel rules: paths, serial ports, beeper |
| **Repo** | **SoC** (the printer) | 1:1 |
| **SoC** | **SBC** | with the tunnel rules |
| **SBC** | **SoC** | with the same rules, read backwards |

The page starts from Repo to the machine that runs Klipper now, and the choice stays until the tab is closed. The repository is only
read. A line whose path has no equivalent on the other machine is marked, and never copied.

- **Invert** swaps the two sides. The file that is open stays open.
- **Copy file to ... &rarr;** copies a whole file, except what is different on purpose. It asks before deleting what is only on the right
  and before copying calibrations.
- **&larr; Copy file to ...** does the same the other way: it inverts the sides, then copies that file.

**Calibrations.** Between SoC and SBC, `printer.cfg` also shows the `SAVE_CONFIG` block, one row for each section (`[extruder]`,
`[probe]`, `[bed_mesh default]`...), and each one can be copied. **Compare Calibrations**, after Check diff, goes
straight there. Those of the repository are not of your printer: they are never copied.
After saving calibrations on the machine that runs Klipper, restart Klipper at once: it still has the old values in memory, and a
`SAVE_CONFIG` before the restart writes them back.

**The machine that is not running Klipper** has its Moonraker off. The SBC is then read from its own folder. The printer is read and
written by its API Server, **1.33.0 or later** (`bridge/cmd/oc-config`). What is written there is used when the printer goes to that mode.

A write is refused while the machine that runs Klipper is printing, and when a file has changed since the last **Check diff**.

How to use the rest of the page: [manual of oc-cfg-sync](https://github.com/pappicio/oc-cfg-sync#quick-start) (quick start, compare
view, own settings in `my-printer.cfg`, config check, rules).

## Backups and .conflict files

**Backups** shows what is on the machine of the right side. When Klipper restarts and works, the page offers to open it.

| What | Deleted with |
|---|---|
| backups made by this plugin | one date at a time, or all of them |
| `*.conflict`: an update that OpenCreator could not merge with your changes | one button; your files stay as they are, without that update |
| `*.mine`, `*.before-save-fix`: your own version of a file, kept by the OpenCreator updater | another button: check first that you do not need them |

Nothing is deleted by itself, and every button asks first. What is deleted cannot be recovered.

## Read-only: different on purpose

Some macros must differ between SoC and SBC: `[gcode_macro _OC_FIRST_SETUP]`, for example, tells the owner of a tunneled printer to
calibrate what the SoC reads from FlashForge's files. **Settings > Read-only** lists them, one per line:

| Line | What it covers |
|---|---|
| `[gcode_macro NAME]`, `[section]` | the whole macro or section, in any file |
| any other text, as in the compare view | that line only, e.g. `pin: PA1` |

`*` is anything, upper and lower case are the same. They get a light blue dot and do not count as differences. **View** shows the two sides,
without copying or editing; in a section with a read-only line that line is skipped and the rest works as usual, without **Replace**.
Not used from Repo to SoC. An empty list turns it off; **Restore defaults** puts back the one of `rules.json` (`read_only`).

## What it installs or checks

The OpenCreator plugins work together, so installing or updating any of them checks that these are present on both
machines, and installs the missing ones:

| Machine | Plugin | What it is for |
|---|---|---|
| Creator 5 | [api-server](https://github.com/pappicio/api-server) | dashboard of the Creator, SoC / tunneled switch, sync with the SBC |
| SBC | [oc-tunneled-mode-monitor](https://github.com/pappicio/oc-tunneled-mode-monitor) | dashboard of the SBC, SoC / tunneled switch, sync with the Creator |

The two machines find each other with OpenCreator's own link ([oc-plugin link](https://opencreatorcfw.github.io/cfw/rpi-klipper/link/)): mDNS is not needed any more. The plugins opencreator-mdns and oc-tunneled-mdns are removed when all the plugins on both machines are up to date.

For itself, this plugin also installs or checks:

- the Mainsail menu entry of the SBC

- After `oc-plugin link` nothing asks for a password. Without the link the installer asks user, SSH port and password of the
  other machine; the password goes to `ssh` only and is not stored.
- **An update asks nothing** when everything is there. During a print nothing is installed on the other machine.
- **Uninstalling** removes only this plugin, never the ones in the table.

## Files

- Settings: `~/printer_data/oc_cfg_sync_data/settings.conf`. A `rules.json` in the same folder replaces the one of the plugin.
- Backups: `config/oc-cfg-sync-backup/<date>/` on the machine that is written. The file is copied as it is at that moment, before every write.
- What is downloaded stays in memory. Log: `oc-plugin logs oc-tunneled-cfg-sync`
- Removing the plugin keeps settings and backups.

## Tests

`sh test/run_tests.sh` (git, Python, Playwright and Chrome): on two simulated Moonraker and a simulated
API Server, with the real command `oc-config` of the `api-server` repository next to this one (or `OC_CONFIG_COMMAND`).
