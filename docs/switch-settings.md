---
title: Switch settings on the Shelly
nav_order: 8
---

# Switch settings on the Shelly

A Shelly relay can hold a few safety settings of its own. Because the Shelly enforces them itself, they keep working when Indigo, the plugin or your network is down. The plugin lets you set them from Indigo, so they are written down in one place and put back if anything changes them.

## The settings

Double-click a Shelly Relay in Indigo and tick **Manage Switch Settings from Indigo**. Four more fields appear:

| Setting | What it does |
|---|---|
| **Turn Off After (minutes)** | The relay turns itself off this long after being turned on, however it was turned on. Part of a minute is allowed, such as 0.5 for 30 seconds, and the most is 10080, which is a week. Put 0 for never, and the plugin then switches off any timer already set on the Shelly. Leave it blank and the plugin leaves the Shelly's own timer alone, whatever it is. |
| **Cut Power Above (W)** | The relay turns off if the load draws more than this many watts, from 1 to 10000. Leave it blank, or put 0, to keep the Shelly's own limit. |
| **Cut Power Above (A)** | The same, in amps, from 0.1 to 100. Leave it blank, or put 0, to keep the Shelly's own limit. A Plus Plug UK allows up to 3000 W and 13 A. |
| **After a Power Cut** | What the relay does when the power comes back: **Stay off**, **Come on**, **Go back to how it was**, or **Follow its switch**. **Leave as set on the device** leaves it alone. |

Click **Save**. The plugin sends only what has changed, and the Event Log says what it set, such as "set on the device: cut the power above 2000 W". The dialog will not save a value that is not a usable number, and tells you which field is wrong.

A blank field is never sent. This matters for a relay that pulses a garage door or a gate, which depends on a short turn-off timer set on the Shelly itself. Leave **Turn Off After** blank on such a relay and that timer stays as it is.

A few settings only take effect after the Shelly restarts. When the Shelly says so, the Event Log has a warning naming the relay. The plugin does not restart a Shelly for you, because that would switch off whatever it feeds. Restart it from the Shelly app or its web page when it suits you.

## Keeping them in place

Every six hours the plugin reads the settings back from each Shelly it manages and puts right any that something else has changed — the Shelly app, or a Shelly that has been reset. It says so in the Event Log when it does. When all is well it says nothing.

Untick **Manage Switch Settings from Indigo** and the plugin stops managing them. Unticking does not undo anything. The Shelly keeps whatever it was last set to, so a turn-off timer or a limit you set from Indigo stays on the Shelly until you change it there or from Indigo.

The plugin never reads or writes these settings on a relay that does not have the box ticked.

If a setting cannot be made, the Event Log has a warning naming the relay. If a field somehow holds a value that is not a usable number, the Event Log has one warning naming the relay and the field, and the plugin writes none of that relay's settings until you put the field right.
