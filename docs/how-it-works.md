---
title: How it works
nav_order: 4
---

# How it works

You do not need to know any of this to use the plugin. It is here for anyone who likes to know what is going on.

## Three ways of hearing from a Shelly

The plugin keeps up to date in three ways, each a backstop for the others.

1. **The live connection.** The plugin keeps a connection open to every mains Shelly, and the Shelly reports each change down it the moment it happens. The [live connection](live-connection.md) page covers it.
2. **Webhooks.** A webhook is a web address a Shelly calls when something happens to it. The plugin gives each Shelly its own address to call when it switches, when a button is pressed or when a blind moves, and listens for those calls on port 8178 of the Indigo Mac. While the live connection is up, a webhook for a switch or a button is ignored, because the connection has already delivered it.
3. **Checking.** The plugin asks each Shelly how it is at the pace set by the device's **Poll Interval** — every 30 seconds for most, every 10 seconds for a blind or an i4. While the live connection is up, that slows to every five minutes.

The battery sensors, the H&T, Smoke and Flood, sleep between readings, so the plugin never asks them anything. They only use webhooks.

## Setting up the webhooks

When a Shelly is added, and whenever its address changes, the plugin sets up its webhooks on the Shelly for you.

- **Only the right Shelly gets them.** Before writing any webhook, the plugin makes sure the Shelly at that address is the one the device belongs to, by reading its MAC address unless it did so in the last hour. If a different Shelly answers, or the Shelly answers without a readable MAC address, nothing is written and it tries again later. A healthy Shelly whose webhooks are already right is never written to.
- **Webhooks you set up yourself are left alone.** The plugin only ever touches the ones it made.
- **They are checked every six hours.** Any that have gone missing are put back. Any of the plugin's own that no longer belong on that Shelly are removed — one for a device you have deleted, one for a device that now lives on another Shelly, one pointing at an old address or port of the Indigo Mac, or a second copy of one already there.
- **A BLU button's webhooks are checked as a full set** on its gateway, one for each kind of press. If only some have gone, the missing ones are put back. If the gateway still refuses them after three tries, the log gives one warning, and the plugin stops trying for that button until it restarts. That is usually a gateway at its webhook limit.
- **A blind has one webhook for each way it moves**, opening, closing and stopping, each with its own web address. Blinds set up by an older version carried one address for all three, so a single survivor hid the loss of the other two. Those are replaced by the new set the first time the plugin checks them.
- **A webhook is only reported as removed once the Shelly says it has gone.** If the Shelly refuses, the log says so once and the plugin tries again at the next check.
- **If you change Indigo Server IP** in the plugin's settings, every Shelly's webhooks are pointed at the new address a moment after you click **Save**, rather than at the next six-hourly check. Saving the same address again writes nothing.
- **If the plugin cannot listen on its port**, it sets up no webhooks at all, because they would call a port nothing answers. It tries the port again every five minutes, and every half hour after the first hour, and sets the webhooks up as soon as the port is free. Meanwhile the six-hourly check still puts back any switch setting that has been changed and still warns about two devices for the same Shelly, but writes no webhooks.
- **A Shelly that cannot be reached** when its webhooks are due is simply checked instead, and tried again later. It is only mentioned in the log after three failed tries in a row.
- **Only the right Shelly is believed.** A webhook is only accepted from the Shelly it names, at the address the device holds. When one arrives from another address, the plugin asks the sender for its MAC address. If it is the device's own Shelly at a new address, the device moves to that address, with every other channel of the same Shelly, the log says so once, and its webhooks are accepted from then on. Before it moves, the plugin asks the device's stored address too, without sending your Shelly login: if the Shelly there still answers with the device's own MAC address, the device stays where it is. Webhooks from the other address are still accepted, because a Shelly on both Ethernet and Wi-Fi answers at two addresses, and the plugin asks both again every five minutes. If nothing answers there, or what answers gives another MAC address or none, the device moves. It does not move onto an address another of your Shellys holds. If it is a different Shelly, the webhook is ignored, that device's webhooks are removed from the sender, and the log says once what happened, including when the removal did not work. If the sender does not answer, the webhook is ignored and nothing is removed.
- **A device showing "wrong device at" in the log** has its webhooks ignored quietly, and none are set up or removed for it, until the right Shelly is back or you accept the new one.
- **A webhook for a device Indigo no longer has** is removed from the Shelly that sent it only when that Shelly has announced itself on the network and its MAC address, read there and then, matches. Otherwise it is ignored.
- If a router between Indigo and your Shellys changes their addresses on the way, untick **Check Webhook Sender** in the plugin's settings.

**Plugins → Shelly Direct → Reconfigure Webhooks (All Devices)** sets them all up again at once, which helps after a change to your network.

A battery sensor is usually asleep when the plugin tries to set up its webhooks. If it cannot, the Event Log gives the web address to put into the sensor by hand, or you can press the sensor's button to wake it and choose **Reconfigure Webhooks** again.

## Knowing which Shelly is which

Your router hands out network addresses, and now and then it hands a Shelly a different one — after a power cut, say. If Indigo simply trusted the address, it could end up reading one plug's power into another plug's device.

So the plugin knows each Shelly by its **MAC address** — a number every network device is made with and never changes, a bit like a serial number.

- **Once an hour** (the **Identity Re-check Interval** setting), the plugin asks the Shelly at each address for its MAC address before it accepts its readings.
- **A Shelly that has missed three checks in a row** is asked for its MAC address first when it answers again, before anything it reports is recorded, in case a different Shelly has taken its address meanwhile. While it is still not answering, that question is the one request the plugin makes of it each time, so a plug switched off at the wall costs no more than before.
- **If a different Shelly answers**, nothing from it is recorded, the Event Log says once which Shelly it found and where, the device is shown in red with the words `wrong device`, and the plugin looks for the right one. The red goes when the right Shelly is found again or you accept the new one. Only a MAC address the plugin has actually read counts: a Shelly that does not answer, or answers without a readable MAC address, is never taken for the wrong one.
- **If you correct a device's address yourself**, the plugin checks the Shelly at the new address straight away and carries on there. A different Shelly found at the old address does not hold it back.
- **If the live connection hears a different Shelly**, it stops counting as connected for that device, and the device's next check asks the Shelly for its MAC address there and then.
- **A device with no MAC address stored yet** learns it from the Shelly at its address, unless another of your devices already has that MAC address. Then the Event Log says so once, and the device carries on at its stored address.
- **Shellys announce themselves on the network** (this is known as mDNS or Bonjour), and the plugin listens. When the right Shelly turns up at a new address, the plugin checks it there, updates the device's address itself and says so in one line.
- **A Shelly that stops answering** is looked for the same way, quietly, no more than once every ten minutes, in case it has moved.
- **The device dialog refuses an address** that another of your Shelly devices already uses on the same output, because two devices on one Shelly would mix up each other's readings.
- **Discovery never makes a second device** for a Shelly it already knows. If one has moved, discovery updates its address instead, for every device on that Shelly (each channel of a two-channel Shelly, say).

**Plugins → Shelly Direct → Show mDNS Discovered Shellys** lists every Shelly announcing itself, its MAC address and current address, and the Indigo device it matches, and points out any device whose stored address is out of date.

Commands you send — on, off, brightness, a blind position — go to the stored address straight away, without waiting for this check, so a garage door or a light is never left uncontrollable. The one exception is when the check has already found a different Shelly answering at that address: then the command is not sent, because it would switch the wrong Shelly, and the Event Log says so. Once the plugin finds the right Shelly again, commands go through as normal.

## Shellys that insist on a secure connection

A Shelly that leaves the factory on firmware 2.0 or later only accepts secure (HTTPS) connections. The plugin notices the first time a Shelly asks for this, says so in the log, and uses a secure connection to it from then on. Shelly signs these connections itself, so the plugin does not check the certificate.

## A command that does not arrive

If the plugin cannot connect to a Shelly when it sends a command, it tries once more a second later before it reports the command as failed. It only does this when the command certainly never reached the Shelly.

A Shelly that Indigo already shows as offline gets one try and no second one. Indigo sends its commands one at a time, so every second spent on a plug that is switched off at the wall is a second the next command waits. The one try is still made in full, so a plug you have just switched back on is reached even before Indigo shows it as online.

If the Shelly was reached but no reply came back, the plugin does not send the command again. The Shelly may already have obeyed, and a relay that switches itself back, such as one that pulses a garage door or a gate, would act twice if the command arrived a second time.

For an on or off command to a relay, and for **Turn On For N Seconds**, the plugin reads the relay once instead:

- If the relay reads as the command asked, the command counts as sent. The Event Log says that no reply came back, that the Shelly reads on (or off) and that nothing was sent again. For **Turn On For N Seconds** the relay must read on with a timer of the length that was asked for.
- If the relay does not read that way, or cannot be read, the Event Log has one warning. It says the command was not sent again and that the device may or may not have acted. The device's state in Indigo is left as it was until the next check reads it.

For a dimmer, a cover or a colour command there is no read-back. The Event Log says the command failed and nothing is sent again.

## When a Shelly stops answering

A mains Shelly is marked offline, with **Device Online** false, when it misses three checks in a row, or when nothing at all has been heard from it for the **Offline Detection Threshold**, ten minutes to start with. The exception is a Shelly that has not answered once since the plugin started. It is marked offline on its first missed check, so that readings from before the restart do not look current. It then runs the **Device Went Offline** trigger.

While it is offline the device is shown in red in Indigo's device list, with the word `unreachable` where its state usually is. That is Indigo's own error state, the same mark it puts on any device in trouble, so anything that watches for devices in error sees it too. The plugin sets it once when the Shelly goes offline and takes it away once when the Shelly answers again. If something else has put a different error on the device, the plugin leaves that one alone.

A Shelly that is offline is checked every five minutes rather than at its usual pace, so a plug that is switched off at the wall does not hold up the others. As soon as it answers, it is back to normal.

The Event Log line waits three minutes before it is written:

- **If three or more Shellys stop answering within three minutes of each other**, the log has one line naming them all, pointing at the Wi-Fi or the router, and the **Several Devices Offline Together** trigger runs.
- **If a Shelly comes back within those three minutes**, there is no warning at all, just a note in the plugin's own log that it stopped answering for a minute or two.
- **Otherwise**, each one has its own line.

Coming back works the same way, with one line for several Shellys.

If the Mac sleeps, or the plugin is held up for a couple of minutes or more, nothing is heard from any Shelly in that time because nothing was listening. The plugin does not count that silence against them: each one is checked again first, and only a Shelly that then fails to answer is marked offline.

A check that fails for a reason other than the network, such as an error answer from the Shelly, gives one warning in the Event Log, and one line when the Shelly answers normally again, however long it lasts.

If a Shelly with a live connection disappears, a plug pulled out of the wall say, the connection notices within 40 seconds and the plugin checks the Shelly on its next round, at most ten seconds later. After three missed checks, about 30 seconds apart, **Device Online** turns false. So in the worst case a reading can be about two and a half minutes old before the device shows as offline. The readings themselves are kept, not cleared, so anything that acts on them should check **Device Online** (`deviceOnline`) as well.

Tick **Suppress Offline Alerts** on a plug that is switched off at the wall between uses, such as one on a washing machine, and it goes offline without a log line or a trigger, and is not shown in red. **Device Online** still turns false. If the plug is already red when you tick the box, the red goes within about ten seconds. Every kind of device has the box except BLU buttons and remotes, which are never marked offline.

## A reading that is not in the reply

If a Shelly's reply leaves out a reading, or sends it as empty, the plugin leaves that state as it was rather than showing 0, off or stopped. This covers a relay's on or off state, power, voltage, a Uni's inputs and voltmeters, an i4's inputs, a dimmer's or an RGBW's level, colour and power, a cover's position and state, the Add-on probe and each BLU sensor reading. An input set up as a button has no on or off state to read, so it is never shown as off. When a relay switches, the power shown is the figure sent with the switch, or else the next one the Shelly sends, a few seconds later.

## What goes in the log

The Indigo Event Log only shows things you might need to act on: warnings and errors, a Shelly going offline or coming back, a blind being moved, a smoke or flood alarm, and a change the plugin makes to a Shelly's own settings. Routine activity — every on, off, dim and colour command, button presses and sensor reports — goes to the plugin's own log file instead. The [Settings](settings.md) page shows how to have it in the Event Log as well.
