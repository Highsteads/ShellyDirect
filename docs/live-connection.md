---
title: The live connection
nav_order: 5
---

# The live connection

From version 4.0, the plugin keeps a connection open to every mains Shelly, one for each Shelly however many outputs it has, and the Shelly tells Indigo about every change the moment it happens: a switch turning on or off, a button press, a change in power.

It is on to start with. There is nothing to set up.

## What it changes

- **A switch shows at once.** When a plug or relay turns on or off, however it was switched, Indigo shows it straight away.
- **A button press runs its trigger at once.** A press on a button wired to a relay, a Uni or an i4 runs the **Button Input Pressed** trigger as soon as the Shelly reports it.
- **Power readings stay at the old pace.** A plug on a live load reports a new power figure about once a second. The plugin writes power and energy at most every 30 seconds, the same pace as the checks it used before, so SQL Logger gets no more history than it did.
- **Other devices are read again when something changes.** For a blind, a dimmer, a colour light, a Uni, an i4 or an energy meter, a change reported down the connection makes the plugin read the device again straight away, and no more often than every 30 seconds.
- **Checking slows to every five minutes** while the connection is up, as a backstop.

## Keeping it honest

- **Every minute** the plugin asks each Shelly for its full state down the connection, which keeps a quiet Shelly showing as online.
- **If nothing is heard for two and a half minutes**, the connection is treated as down, and the Shelly is checked at its normal pace again.
- **If the connection drops**, the plugin reconnects by itself. After a connection that had been working for a minute or more, it tries again within five seconds. A Shelly that keeps dropping the connection straight away is tried after a longer wait each time, up to two minutes. Each wait is shortened a little at random, so that after a Wi-Fi cut the Shellys are not all tried at the same moment.
- **When the connection drops**, the Shelly is checked on the plugin's next round, within ten seconds, and whatever the connection had last reported is forgotten. Checking and webhooks carry on until the connection is back.
- **Every message carries the Shelly's MAC address**, and nothing is recorded from a Shelly that is not the one the plugin expects at that address. Its messages do not count towards the connection being up, so the device shows as not connected and is checked at its normal pace. The device's next check reads the MAC address at that address itself, and if it really is a different Shelly the Event Log says so once.
- **Webhooks stay in place.** While the connection is up, a webhook for a switch or a button is ignored, so nothing happens twice. When it is down, webhooks take over.

## Which Shellys use it

Every mains Shelly in the plugin uses it: relays and plugs, the Uni, covers, dimmers, the RGBW, the i4, energy meters and power meters. The battery sensors sleep, so they do not, and nor do BLU buttons and sensors, which reach Indigo through another Shelly.

## Shellys with a password

From 4.8.0 the connection works with a Shelly that has a password set. The Shelly asks for it when the connection opens, and the plugin answers in the way Shelly's documentation describes, so the password itself is never sent, only proof of it. Before 4.8.0 the connection was switched off for every Shelly whenever a password was set in the plugin. Built from Shelly's documents, not yet proven on a real Shelly with a password.

- The password is the one set in the device's own **Password for this Shelly** field, or for its MAC address in `IndigoSecrets.py`, or else the plugin's **Shelly Password**.
- It is only ever given to the address one of your devices holds. If the Shelly that asks names a different Shelly than the one the plugin expects there, the plugin does not answer.
- If the Shelly refuses the password, or asks for one and none is set, the Event Log says so once, the connection stays off and the Shelly is checked at its normal pace. The connection is tried again as soon as the password is changed in Indigo, or after an hour.

## Turning it off

Untick **Live Connection to Each Shelly** in **Plugins → Shelly Direct → Configure**. The connections close within a minute, and the plugin goes back to checking and webhooks alone.

## Checking it is working

Each mains Shelly device has a **Live Connection to Indigo** state (`liveConnection`), which reads **connected** while its connection is up and **not connected** when it is not. It follows the connection within about ten seconds. You can put it on a control page, or run a trigger when it becomes false. [Your devices](devices.md#live-connection-to-indigo) says what it shows in each case.

**Plugins → Shelly Direct → Show Plugin Info** writes a **Live Connections** line to the Event Log, such as `18 of 18 Shellys`, and under it a **No Live Connection** line naming any device whose connection is down. **Device Health Summary** shows the same thing in its **Live** column.

Do not use the `wsConnected` state for this. It says whether the Shelly has connected outwards to a websocket server of its own, and reads false on a Shelly that Indigo is connected to.

The connection needs a small extra, the websockets package, version 15 or newer, which Indigo installs along with the plugin. If it is missing, the Event Log says so once and the plugin carries on checking as before. Restarting the plugin once Indigo has finished installing it brings the connection up. If the plugin finds an older version when it starts, the Event Log says which version it found, where, and how to replace it, and the plugin carries on checking as before. It never installs or removes anything itself.
