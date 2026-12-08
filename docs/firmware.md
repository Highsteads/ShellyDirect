---
title: Firmware updates
nav_order: 9
---

# Firmware updates

Shelly releases new firmware for its devices now and then. The plugin can tell you when an update is waiting and install it for you, one Shelly at a time.

## Finding out what is waiting

Each Shelly keeps its own list of the firmware it could install, and refreshes that list itself about once a day. The plugin reads the list. It never asks a Shelly to go and look for an update unless you start that yourself, from the menu item or the update below.

An update counts as waiting only when the list holds a **stable** version that is newer than the version the Shelly is running. A beta version never counts, so a Shelly that has only a beta on offer is up to date.

- **Two states on each device** say what the plugin found the last time it read the list, on the device's **Detail Sweep**:

  | State | What it holds |
  |---|---|
  | `sysUpdateAvailable` | True when a newer stable version is waiting, false when none is. |
  | `sysUpdateVersion` | That version, such as `2.3.0`. Blank when none is waiting. A device gains this state the first time a newer version waits for it. |

  If the plugin cannot read which version the Shelly is running, it leaves both states as they were, because it cannot tell whether the version on offer is newer.
- **Plugins → Shelly Direct → Check Firmware Versions** asks every Shelly to look for an update now, and writes the answer for each to the Event Log. A Shelly that does not answer, or refuses, is listed as a failed check and not as up to date.
- **Daily Firmware Update Notifications**, in the plugin's settings, reads each Shelly's list by itself when the plugin starts and once a day after that. When a newer stable version is waiting, the Event Log has one short message, such as "New Shelly firmware for one device. Firmware 2.3.0 is ready for Desk Lamp Plug, which is on 2.2.0. To install it, use Plugins, Shelly Direct, Update Firmware on All Devices. This notice is not repeated." If you have the Pushover plugin installed and enabled, the same message goes to your phone. If it cannot be sent, because Pushover is not running yet or the send fails, the plugin tries again at the next daily check.

  You are told about each Shelly and version once. A version the Shelly is running is only ever taken from the Shelly the device is: if another Shelly has taken its address, the plugin treats the version as unknown and says nothing about it. The plugin remembers what it has told you through a restart, and says nothing again until a newer version still is waiting or another Shelly has one. A Shelly with **Hold Firmware** ticked is never in the message. When there is nothing new to say, nothing is logged or sent.

## Installing updates

- **Plugins → Shelly Direct → Update Firmware on All Devices...** updates every Shelly in turn. It opens a dialog first, and **Cancel** sends nothing. When you click **Update Firmware**, the Event Log names the Shellys it will update and those it leaves alone, held, offline or already up to date, before any update is sent. A Shelly offered a version that is not newer than the one it runs counts as up to date. A Shelly already marked offline is not asked at all.
- The **Update Firmware** action updates one device, so you can do it from an action group or a schedule — at three in the morning, say.

Nothing the plugin does by itself ever installs an update. For each Shelly, when you start one, the plugin:

1. asks the Shelly to look for an update, and reads the version it is running from the device's own Shelly just before anything is installed. If the Shelly cannot be asked, or the version it is running cannot be read, nothing is installed and the Event Log says why. Versions are compared by their numbers first, so a Shelly running a beta such as 2.3.0-beta1 is updated to the release 2.3.0, or to any version with higher numbers. Nothing is installed when the two cannot be compared, which means two different pre-releases of the same version (2.3.0-rc2 and 2.3.0-beta1) or a version that does not start with numbers, and the Event Log says so. When the Shelly refuses, the Event Log gives the Shelly's own reason, such as "Not committed".
2. notes whether each relay output is on or off. If that cannot be read, nothing is installed, because the plugin could not put anything back afterwards.
3. installs the latest stable firmware, if a newer one is waiting.
4. waits for the Shelly to restart and come back on the new version, for up to five minutes. If it does not, the Event Log says so. It names the version the Shelly came back on when that can be read, and says only that it did not come back on the new one when it cannot.
5. checks each relay output against what it noted, and writes a warning to the Event Log saying what the restart changed and whether it was switched back.

A Shelly with several outputs is only updated once. When the menu item has finished, the Event Log has one line listing what happened to each Shelly — updated, already up to date, held, not updated and why, or not reachable.

Only one update runs at a time. If you start a second while the first is running, the Event Log says so and nothing else happens.

The battery sensors and BLU devices cannot be updated from here.

### When an output is switched back

A restart can leave an output different from how it was. The plugin switches it back once, and only when it is sure that is what you would want. It leaves the output as it finds it, and says so, when:

- one of the Shelly's own timers was running on that output when the update started,
- the output is set on the Shelly to switch itself on or off after a time, as a door or gate release is, or that setting could not be read,
- Indigo sent that output a command while the Shelly was updating,
- the output has **Lock Off** ticked and switching it back would mean switching it off,
- the plugin is stopping.

An output with **Lock Off** ticked that the restart turned off is switched back on.

## Holding a Shelly back

Tick **Hold Firmware** on any Shelly that must never restart without you there — the plug feeding the Mac that runs Indigo, say, or a fridge. The update action and menu item leave it alone, and say so, and the daily message leaves it out.

A Shelly with several outputs has an Indigo device for each, and they all restart together. Ticking **Hold Firmware** on any one of them holds the whole Shelly.

The **Set Firmware Hold** action ticks or unticks it, so you can change it from a schedule or a script as well as the device dialog. It works on the same devices as **Update Firmware**. On a battery sensor or a BLU device, which have no firmware to update from here, it changes nothing and says so in the Event Log.
