---
title: Version history
nav_order: 15
---

# Version history

The newest version is at the top.

## 4.8.1 — 18 December 2026

A patch with comments only. Five functions that list the plugin's devices by address or MAC, and differ on disabled devices and Bluetooth devices, now say why in the code. Nothing the plugin does changes.

## 4.8.0 — 10 December 2026

**A new kind of device, the Shelly Power Meter.** It is for the small Shellys that measure power and cannot switch, such as the Plus PM Mini, the PM Mini Gen 3 and the Plug PM Gen 3. It shows the power, voltage, current, mains frequency, energy today and this month, energy returned, and any alarm limits or faults the Shelly reports, and it uses the live connection. Discovery creates one for each meter. I built it from Shelly's documents and a recorded PM Mini Gen 3 reply, as I have none here, so the Event Log says so once when you create one and asks how it goes.

**The live connection now works with a Shelly that has a password.** Before, setting a password in the plugin switched the live connection off for every Shelly. The plugin now answers the Shelly's own request for the password, in the way Shelly's documents describe, so the password itself never goes over the network. If a Shelly refuses the password, or wants one and none is set, the Event Log says so once and the Shelly is checked at its normal pace, and the connection is tried again when the password changes, or after an hour. Not yet proven on a real Shelly with a password.

**A Shelly can have its own password.** Each device has a new **Password for this Shelly** field, for a Shelly whose password differs from the plugin's. A password in `IndigoSecrets.py` under `SHELLY_DEVICE_PASSWORDS`, by the Shelly's MAC, comes first. It is only ever sent to that device's address. The username is `admin` when left blank, the only one a Shelly has. **Show Plugin Info** now says which passwords are set, never what they are.

**The energy history export no longer stops at a damaged row.** A hand-edited energy file holding a row that is not a proper entry is skipped, and the Event Log says how many rows were left out.

## 4.7.7 — 10 December 2026

A hand-edited energy file could hold, as a device's history, something other than a list. At midnight that stopped the new day starting for that device, and the history export stopped at it. Such a history is now left as it is: no row is added or exported for that device, and its day starts again as usual. Nothing new is sent to a Shelly.

## 4.7.6 — 9 December 2026

A hand-edited energy file could hold, in place of a device's record, an empty value, a number, a list or text. That stopped the device's readings, and could stop the midnight reset and the history export for every device. The plugin now reads such a record as empty when it starts, so that device's figures count afresh. Nothing new is sent to a Shelly.

## 4.7.5 — 9 December 2026

The rest of what 4.7.3 left. Nothing new is sent to a Shelly.

A hand-edited energy file could still stop every reading for a device with a number too large to use in that device's own starting totals or last reading. The plugin now treats any figure there that it cannot read (too large, text, empty or below zero) as one that is not there: a day or month with no starting total begins from the next reading, and a last figure that cannot be read counts as none. The same applies to a first reading of zero still waiting to be confirmed. 4.7.4 mended the carried-over amounts only.

## 4.7.4 — 9 December 2026

The four small items left from the independent check of 4.7.3. Nothing new is sent to a Shelly.

An energy file edited by hand could still hold a whole number too large to use (above about 1.8 followed by 308 noughts) in a carried-over amount, and that stopped every reading for the device. The plugin now counts such an amount as nothing. Tests cover it, and one test's check is now exact.

## 4.7.3 — 8 December 2026

The last small items from the independent check of 4.7.2. Nothing new is sent to a Shelly.

An energy file that had been edited by hand and held a whole number too large for the plugin to work with (more than about 1.8 followed by 308 noughts) in the starting totals, the last reading or its time in the plugin's note of a counter reset stopped every reading for that device, on and off and power included, and the device then read as offline. The plugin now treats such a figure there as no figure. The same number typed into the two carried-over amounts in that note, or into the device's own totals, can still do it, and that is left for a later version.

The [Energy tracking](energy.md) page says more exactly when a glitch can still be taken for a new counter with readings arriving as normal. It is when the low readings were within about a third of a kWh of the total that came back, or about 10 kWh for an energy meter.

More tests, and two older tests no longer depend on the Mac's clock.

## 4.7.2 — 8 December 2026

A second follow-up to 4.7.0, from the independent check of 4.7.1. Nothing new is sent to a Shelly.

**A new counter is no longer mistaken for a glitch coming back.** After a Shelly's energy counter has really been reset, the new counter climbs, and if it passed the old figure on the day of the reset or the day after the plugin took that for the old total coming back and put the old starting totals back, which left Energy Today and Energy This Month too low. The plugin now tells the two apart by how fast the total got there. A glitch comes back in one reading, with far more than the device could have used since the reading before, and a new counter gets there no faster than the device can draw power. The plugin allows 10 kW for a plug or relay and 300 kW for an energy meter, and never takes the time between two readings as less than two minutes. A new counter that passes the old figure is left alone and nothing is logged.

The [Energy tracking](energy.md) page says what can still go wrong. The short of it is a glitch followed by a long gap with no readings on a Shelly that has measured very little in its life.

An energy file that has been edited by hand and holds something that is not a number where the plugin keeps its note of a reset no longer stops the energy figures for that device.

Built, not yet proven on a real counter reset, like the rest of the carry-on from 4.7.0.

## 4.7.1 — 8 December 2026

A follow-up to 4.7.0, from the independent check of that release. Nothing new is sent to a Shelly.

**Suppress Offline Alerts is now on every kind of device** except BLU buttons and remotes, which are never shown as unreachable anyway. In 4.7.0 only relays and plugs had the box, so a blind or a light on an isolator, or a battery sensor that had been put away, could not be kept out of the red. A device made before its kind had the box behaves as if the box were unticked until you open its settings and tick it.

**A counter glitch either side of midnight is now undone.** If a Shelly's energy total read low just before midnight and again just after, the plugin took it as a real reset and kept no note of how things stood before, so when the true total came back the whole of it could be shown as today's energy. The plugin now keeps that note for the day of the reset and the day after. When the old total comes back it puts the starting totals back, takes away what it had carried over, puts the day before into the history with its own figure and starts Energy Today from the reading that came back. After the day following the reset it stops looking, so a new counter is never mistaken for the old one coming back.

A device whose Suppress Offline Alerts setting had been stored as text by a script is now read the same way everywhere, where it could show red with no line in the log.

## 4.7.0 — 8 December 2026

A feature release with two changes to what you see. Nothing new is sent to a Shelly.

**A Shelly that has stopped answering is shown in red.** Indigo's device list now shows it with the word `unreachable`, the way Indigo marks any device in trouble, and the red goes by itself when the Shelly answers again. A device whose address is being answered by a different Shelly shows `wrong device` until the right one is found or you accept the new one. **Device Online**, the Device Went Offline trigger and the Event Log lines all work as before. A plug with **Suppress Offline Alerts** ticked is not shown in red, so tick that box for a plug you switch off at the wall between uses. BLU buttons and remotes are never shown as unreachable, because they sleep between presses.

Anything else that reads Indigo's error state will now see a Shelly that has dropped off. A health monitor may list it, and a HomeKit bridge may show it as not responding until it comes back. That is the point of the change, but it is worth knowing before you update.

**Energy carries on after a Shelly's counter restarts.** When a Shelly's own energy total goes back to zero and a second reading confirms it, Energy Today and Energy This Month used to start again from 0. They now carry on from where they were, and the Event Log says once that the counter has started again and gives the two figures. The day's history row includes what was carried. If the low readings turn out to be a glitch, the old figures come back as before and nothing is counted twice. Built, not yet proven on a real counter reset, because nobody has cleared a real Shelly's counter to try it.

## 4.6.3 — 8 December 2026

A small tidy of **Check Firmware Versions**. It now reads the version each Shelly runs afresh, so an update made from the Shelly app a few hours ago is not missed, and it reads it only from the device's own Shelly. When that version cannot be read, the Event Log says so, where it used to say the two versions could not be compared.

Nothing else changes, and nothing here adds a request to a Shelly on a timer.

## 4.6.2 — 8 December 2026

Follow-ups from the audit of 4.6.1, mostly about firmware updates.

**Update Firmware on All Devices** reads each Shelly's running version again just before it installs, as it did before 4.6.1. Nothing is installed if that read fails, if another Shelly now answers at the address, or if the version on offer is no longer newer.

Versions are now compared by their numbers first, so a Shelly running a beta is updated to the release of that version or to any higher one. When the two versions cannot be compared, nothing is installed, and the Event Log says so. **Check Firmware Versions** makes the same comparison, so a version a Shelly lists that is not newer than the one it runs is no longer called an update.

A Shelly that has moved is followed again when something without a MAC address answers at its old address. It stays put only when the old address answers as that Shelly.

A reading taken just before a command, and arriving just after it, no longer hides the next real switch change from the Switched Outside Indigo trigger.

Nothing here adds a request to a Shelly on a timer.

## 4.6.1 — 8 December 2026

The last fixes from the review, all small.

A Shelly whose webhook arrives from a new address is no longer moved there while its old address still answers as that Shelly. The plugin now asks the old address first, without the sign-in, and moves the device only when it does not answer or answers as a different Shelly. The sign-in is never sent to the new address before the move is made and checked. A two-channel Shelly that does move keeps its webhooks, where it used to have them deleted and made again.

**Update Firmware on All Devices** now compares the version a Shelly is offered with the version it runs before it writes its plan, so a Shelly that is already up to date is listed as up to date and not as one about to restart. The update then uses what the plan read, so no Shelly is asked twice. A Shelly whose running version cannot be read is left alone and named as not checked.

Energy Date is now taken with the figure it describes, so just after midnight yesterday's figure can no longer be shown with today's date. A relay that switches itself off before the reply to Indigo's Turn On comes back now fires Switched Outside Indigo once, where it could fire twice.

In Configure, the Webhook Listener Port takes any number from 1 to 65535 again (4.5.13 had refused ports below 1024), and the battery silence limit has no upper limit.

Nothing here adds a request to a Shelly on a timer.

## 4.6.0 — 7 December 2026

A feature release that adds to what the plugin tells you, without changing anything it already did.

**Two new states.** Energy Date (`energyDate`) sits beside today's energy figure on plugs, relays and energy meters, and says which day that figure belongs to, so a dashboard or script can tell today's figure from one left over from yesterday. Device Errors (`deviceErrors`) on plugs, relays, covers, dimmers, RGBW and energy meters lists the faults a Shelly reports about itself, such as overpower or overtemperature, in plain words. It is blank when there are none. A new fault gives one warning in the Event Log, and its clearing gives one line.

**Two new triggers.** Device Came Back Online fires when a device that had gone offline answers again. Power Back Within Limit fires when a device that went over its power alert limit comes back under it.

**Update Firmware on All Devices** now opens a confirm dialog first, and the Event Log then says which Shellys will be updated and which will not, and why. Cancel sends nothing. **Test Shelly Connection** shows where each Shelly's webhooks point. **Show Plugin Info** says which settings come from the secrets file (the names only, never the values), and the health summary shows each device's Lock Off and Hold Firmware settings without asking a Shelly that is already offline.

Smaller fixes from the 4.5.12 audit: the websockets check also runs when you switch the live connection on in Configure, a poll that started before a device restarted no longer writes to it, and a few log lines now say only what actually happened.

Nothing here adds a request to a Shelly on a timer. The new states are filled from replies the plugin already fetches.

## 4.5.14 — 7 December 2026

Mostly a tidy of the tests, with a handful of small fixes from the 4.5.11 audit.

A Mac sleep that falls in the middle of a round of polling is now seen as a gap, so plugs are not marked offline for it. A request that drips in a byte at a time is dropped after twenty seconds. If the listener cannot start, the Event Log gives the real reason, and says "port in use" only when that is the cause. Switch settings are still put back, and duplicate devices still warned about, while the listener is down.

A Bluetooth gateway that refuses a webhook now gets one warning, where it used to get a line saying the webhook was created. The repair gives up after three refusals. A webhook address the plugin cannot parse is left alone. A change made at the switch just after an Indigo command is less likely to fire the Switched Outside Indigo trigger twice.

For anyone working on the plugin: the tests no longer read the secrets file on the Mac they run on, the test tools are pinned in requirements-dev.txt, and GitHub runs the suite in three time zones.

## 4.5.13 — 7 December 2026

The Configure dialog now checks more of its fields before it saves. It refuses a server address that is not four numbers or a plain host name, a webhook port outside 1024 to 65535, a battery silence limit below one hour, and price limits that are not numbers or where Peak Above is lower than Cheap Below. A blank field still means the default, and a field you cannot see never stops a save. This matters more than it did, because since 4.5.11 a changed server address re-points every Shelly's webhooks at once.

Opening a device's settings and saving without changing anything no longer restarts the device. Cover and energy-meter devices have a Channel menu, for the second channel of a two-channel Shelly.

The price light looks after itself. Only one colour pass runs at a time. When the price stops being known, a ring keeps its colour for ten minutes and is then put back the way you had it, with one line in the Event Log. A rate with no time zone is skipped, with one warning, and never sets a colour. A plug that has not been opted in is never sent a colour.

A Shelly with a password that has no device yet is no longer guessed at by **Discover Shelly Devices**. The plugin does not send your password to an address it does not know, so it lists such a Shelly as "has a password" and asks you to add it by its address. Before this, a protected Shelly in cover mode could be created as two relays.

A device whose Shelly has moved to a new address, and which answers there with its own identity, has its stored address updated, with one line saying so. A device with no stored identity whose first check fails gets its webhooks at the next round, where it used to wait six hours.

**Set Light Effect** is now labelled "not supported". Shelly's Gen 2 and later devices have no built-in effects to start, so the action has always sent nothing. It is kept so that older action groups still load.

## 4.5.12 — 7 December 2026

The live connection recovers faster and more calmly. After a connection that had been up for a minute or more drops, the plugin reconnects in about five seconds, where the wait used to keep growing from one drop to the next. A Shelly that keeps dropping is still backed off, up to two minutes. Each wait is shortened by a random amount, so after a Wi-Fi outage your Shellys do not all reconnect in the same second. When a connection drops, its device is polled on the next round, and readings held from the old connection are thrown away. A reading is now at most about two and a half minutes old in the worst case.

The live connection needs websockets 15.0 or newer. If an older copy is found at start, the plugin says so once, tells you how to refresh it and polls meanwhile. It installs nothing by itself.

Device settings are saved more carefully. Every write the plugin makes to a device's stored settings now fetches the device fresh, changes only its own keys and writes nothing when nothing changed, so two writes close together cannot undo each other and a device is not restarted for no reason. A device that has been stopped, disabled or deleted is no longer written to by a poll that was already under way.

Energy, from the 4.5.9 audit. A clock set days ahead no longer freezes the day and month figures: the plugin warns once and counts from today. A disabled device is not set to 0 at midnight. An energy file that cannot be opened is left where it is, and only a file that opens but makes no sense is set aside. A new device's first 0 keeps the date it arrived on.

## 4.5.11 — 7 December 2026

The plugin's listener copes with whatever is sent to its port. A connection that sends nothing is dropped after ten seconds, where it used to hold a thread for ever. A request that makes no sense gets a plain refusal, and the Event Log has at most one warning an hour about it, never an Error with a traceback. A reading that is not a real number is ignored, and a battery level is held between 0 and 100.

If the listener's port is in use when the plugin starts, the plugin now says so once, tries again every five minutes and sets up the webhooks by itself when the port is free. While the listener is down it writes no webhooks, and **Reconfigure Webhooks** says why.

When you change the address your Shellys use to reach Indigo, the webhooks follow a moment after you press Save, where they used to wait up to six hours. Saving without changing the address sends nothing.

A blind now has a webhook for each of opening, closing and stopping, so the three no longer share one address. The old single webhook is replaced once. A Bluetooth button that has only some of its webhooks gets the missing ones back. A webhook the Shelly refused to delete is no longer logged as removed.

**Dim By** on a light that is off now does nothing, where 4.5.8 switched it on. A change you make at the switch is no longer missed when two presses within a minute happen to land beside a poll. A tick that simply takes a long time is no longer mistaken for the Mac having slept.

## 4.5.10 — 7 December 2026

The Shelly username and password now go only to your own devices. They used to be offered to any address the plugin asked, which included every address in a network scan and any host that announced itself as a Shelly. Now they are sent only to the stored address of an enabled device, and not while a different Shelly has been found there.

Webhooks are written only to a Shelly the plugin has confirmed. Before it creates, changes or removes a webhook, at start and at the six-hourly check, the plugin makes sure the Shelly at the address is the one the device was set up with. If it is a different one, or it does not answer, nothing is written. A healthy plug gets no webhook writes at all, as before.

A push from an address the plugin does not expect is no longer trusted on a network announcement alone. The plugin reads the sender's identity first. It removes webhooks from a Shelly it does not know only after confirming which Shelly that is, and it stops doing so when the plugin is stopping. A device with a different Shelly at its address ignores pushes until that is put right.

**Accept Replaced Shellys** refuses when the Shelly found at the address already belongs to another of your devices, and names it. That stops two Shellys that have swapped addresses from each taking the other's device. After you accept a replacement, the old Shelly's last readings are dropped, so the energy figures cannot briefly show its lifetime total.

The Event Log is tidier. The daily firmware notice is written once while a push keeps failing, the warning that the plugin cannot work out the server's address appears once, and a Shelly's refusal reason is kept to one short line. **Discover Shelly Devices** stops before creating or moving a device when the plugin is stopping.

## 4.5.9 — 7 December 2026

The energy figures are more careful about what they do not know. A reading that is not a real number, or is negative, is ignored and never becomes the starting point for a day. A new device whose first reading is 0 and whose next is its lifetime total now shows 0 for today, not the lifetime total. Today's figure no longer steps back by a few watt-hours within a day. After a missed midnight, a figure worked out yesterday is not written as today's.

Midnight is tidier. Today's energy reads 0 at midnight straight away, where it used to wait for the next poll. After the plugin has been stopped for more than two days, the gap is not written to the history as one large day, and the Event Log names the devices once. No history row is written with an empty date, and no day is written twice.

The energy file is looked after. It is saved within five minutes of a change, where it used to be saved only at midnight and at shutdown, so a crash loses minutes, not a day. If the file cannot be read, the plugin says so once in the Event Log, keeps the file aside under a dated name and starts again, and it will not save over a file it could not move. History is not pruned when the device list comes back empty.

If the Mac's clock steps back past midnight, the plugin warns once and runs no reset.

## 4.5.8 — 7 December 2026

A reading the Shelly did not send is no longer made up. When a reply leaves out whether the relay is on, the plugin keeps what it already knew and still writes the power and energy the reply does carry. The same rule now holds for the Uni, the i4, dimmers, RGBW, covers, add-on sensors and Bluetooth sensors: a missing voltage no longer fails the whole poll, a button input is no longer shown as off, and a cover with no state is no longer called stopped. A real "off" or a real 0 is written as before.

**Set Brightness**, **Brighten By** and **Dim By** now reach a Shelly dimmer or RGBW. Indigo's brightness slider and those actions did nothing before this version. They keep Lock Off and the single try for a device that reads offline.

**Lock Off** now fails safe. A setting the plugin does not recognise counts as locked, where it used to count as unlocked.

The Event Log is quieter and clearer. A Shelly that answers with an error gives one warning and then one "answering normally again" line, where it used to warn on every poll. A change reported twice within a minute is logged and triggers once. A change found on the first reading after a start or a long silence says so. When an action cannot be sent because the device has no address, the line names the action.

After the Mac sleeps or the plugin is held up, devices are no longer all marked offline at once. Each one is judged after its next poll. Power after a live switch change shows within about ten seconds, down from up to thirty, and an old power reading is no longer shown beside the new state. A Shelly that gives no generation during a restart is asked again after a minute, where it used to wait six hours.

## 4.5.7 — 7 December 2026

The check that the right Shelly is at an address is now closed in the places it had gaps. A plug that comes back after missing three or more polls is checked before its first reading is used, so if a different Shelly has taken its address in the meantime nothing from it is written to your device. A live connection is judged for each device by its own Shelly, and a message from the wrong one is no longer counted. If you correct a device's address, an old "wrong device" refusal is cleared at once and the new address is checked straight away. A Shelly whose identity cannot be read is treated as unknown, never as wrong, so a healthy plug is not refused because of one unreadable answer.

**Accept Replaced Shellys** no longer trusts an old sighting. It used to refuse when the old Shelly had been seen on the network at any time since the plugin started. Now a sighting counts only if it is less than half an hour old, or if the old Shelly still answers when asked. After you accept a replacement, today's and this month's energy figures start again from the new Shelly.

**Discover Shelly Devices** moves every output of a multi-output Shelly together when its address changes, stops when the plugin stops, will not run twice at once, and says so in the Event Log when a scan hits an error.

A device with no stored identity will not adopt one that another device already holds. It says so once and carries on polling.

The daily firmware notice is recorded as sent only once the push has gone, so a notice that could not be sent is tried again the next day. When a Shelly refuses a firmware check or update, the Event Log now gives the Shelly's own reason.

## 4.5.6 — 7 December 2026

A command to a Shelly that already shows as offline is tried once, not twice. Before, every command to an unreachable Shelly held Indigo for about seven seconds while it was sent, waited for and sent again. Now it gives up after one try, about three seconds, and says so. A Shelly that shows as online is treated as before.

**Turn Off After** left blank now means "leave the Shelly's own timer alone". With **Manage switch settings** ticked, a blank field used to be written to the Shelly as "no timer", which would have cleared the pulse timer of a relay that works a garage door or a gate. A blank field is now left out of what the plugin writes, and 0 still means never. The device dialog also refuses a value it cannot use (text, a negative number, a power limit above 0 but under 1 W, or over 10000 W, a current over 100 A, a timer over 10080 minutes), and a device that already holds such a value gets one warning and none of its settings written until the field is put right.

**Lock Off** is now read the same way everywhere it is checked, and a stored value of the text "false" no longer counts as locked.

The dialogs for Set Position, Set Tilt, Set Brightness and the colour actions check what you type, and a field that holds a variable (`%%v:12345%%`) is filled in when the action runs. A cover, tilt, brightness or colour action on a device with no address now says so in the Event Log.

After a lost reply the plugin reads the Shelly back before deciding, as in 4.5.4. For **On For Seconds** that read-back now also needs the Shelly's timer to match the one asked for, so an output that was already on is not mistaken for the command having arrived.

## 4.5.5 — 7 December 2026

**Update available** now means what it says. A Shelly keeps a list of the firmware on offer, and the plugin used to count anything in that list, so a plug with only a beta on offer read as having an update, and the version shown beside it was the last stable one it had ever listed, sometimes older than the one it was running. Now `sysUpdateAvailable` is true only when a stable version is on offer that is newer than the one the Shelly runs, compared as numbers. A beta never counts, and `sysUpdateVersion` goes blank when nothing is waiting. On the first check after you install this, expect every device with only a beta on offer to change from true to false.

The daily firmware notice tells you about each Shelly and version once, not every day and not after every restart, and it leaves out any Shelly you have marked **Hold Firmware**. The daily check now reads each Shelly's own list and no longer makes it ask Shelly's servers. Hold Firmware on any device of a multi-output Shelly holds the whole Shelly.

Updating by hand is more careful. An update is not started when the check fails, when the running version cannot be read, or when the outputs cannot be read first, and a failed check is never reported as "up to date". After an update the plugin switches an output back only when that is plainly safe: the output has no timer running and no auto-on or auto-off set on the Shelly, Indigo sent it no command while the update ran, and the plugin is not stopping. A relay that pulses a door is therefore never switched because an update happened to catch it mid-pulse, and a **Lock Off** output is never switched off. The Event Log says what was put back and what was left alone, and why.

**Set Firmware Hold** on a BLU or battery device now says there is nothing to hold and changes nothing.

## 4.5.4 — 7 December 2026

A command is never sent twice after a lost reply. Before, when a command got no answer the plugin sent it again a second later, on the reasoning that sending "on" twice does no harm. That is true for a plug, but not for a relay that switches itself back, such as one that pulses a garage door or a gate. If the Shelly had obeyed and only its reply went missing, the second send arrived after the first pulse had ended and pulsed the relay again, so one press became two.

Now the plugin sends a command again only when it can prove the first one never left, which means the connection to the Shelly was never made. When a reply is lost it does not resend. For a relay it reads the state back once and tells you in the Event Log what it found. Either the Shelly shows the change, so the command arrived and nothing was sent again, or one warning says the command was not sent again and the device may or may not have acted. Dimmer, cover, colour and LED commands with a lost reply now fail straight away with their usual error line.

**Turn On For N Seconds** now respects **Lock Off**. The action switches the relay off again when the time is up, which is exactly what Lock Off is there to stop, so it is refused on a locked device with a warning. It also does nothing for a disabled device, accepts decimals such as 2.5, and refuses a blank, zero, negative or non-numeric Seconds value with an error, in the dialog and when it runs.

Housekeeping: the example hardware addresses in the tests and in one comment are now made-up ones.

## 4.5.3 — 30 November 2026

Housekeeping only: nothing changes in how the plugin works. The long version history at the top of plugin.py now lives only in the changelog.

## 4.5.2 — 28 November 2026

A relay that its own timer switches off is now reported as switched by **the device's own timer**. Before, if Indigo had switched it on, **Last Switched By** went on saying Indigo and **Switched Outside Indigo** did not fire. The same now applies when **On For Seconds** runs out. The three timer readings (**TimerDuration**, **TimerStartedAt** and **TimerType**) also go back to zero and blank once a timer has finished; before, they kept the last timer's values.

## 4.5.1 — 25 November 2026

Deleting a Shelly device from Indigo now removes its stored energy history straight away. Before, it stayed in the plugin's energy file until the plugin was next restarted.

## 4.5.0 — 10 November 2026

**Each device now says whether Indigo is connected to it.**

- **A new state, Live Connection to Indigo.** Every mains Shelly device (relays and plugs, the Uni, covers, dimmers, the RGBW, the i4 and energy meters) has a new state, `liveConnection`. It is true while the plugin's [live connection](live-connection.md) to that Shelly is up and false when it is not, so you can see it in the device's state list, put it on a control page or run a trigger when it changes. It follows the connection within about ten seconds. Battery sensors and BLU devices never hold a live connection, so they do not have the state.
- **It is false whenever the connection is not there, whatever the reason:** the Shelly is off the network, the device is disabled in Indigo, **Live Connection to Each Shelly** is unticked, or a Shelly username and password are set. It is set false when the plugin stops or is disabled, starts false each time the plugin starts, and turns true once the connection is really up. A connection that drops and comes straight back is not recorded, so SQL Logger does not fill with rows.
- **Three older states now say what they really are.** `wsConnected`, `cloudConnected` and `mqttConnected` describe links the Shelly makes outwards by itself: to a websocket server you have told it to call, to Shelly's cloud, and to an MQTT broker. They never described Indigo's connection, which is why `wsConnected` reads false on a Shelly that Indigo is connected to. Their names are unchanged, so your triggers still work, but their labels in Indigo now start with "Shelly's Own". Use **Live Connection to Indigo** to know whether Indigo is connected.
- **Show Plugin Info names any device without a live connection,** under its **Live Connections** line, and **Device Health Summary** has a new **Live** column.
- **A device you enable or disable gets or loses its connection within about ten seconds,** not a minute.

Your existing devices gain the new state by themselves when the plugin restarts after the update. A device that is disabled in Indigo gains it the first time you enable it.

## 4.4.1 — 6 November 2026

**A scan no longer adds a Shelly twice.**

- **Discover Shelly Devices could make a second copy of a device.** If you ran **Create Indigo Devices...** while a scan was still running, the scan could reach the same Shelly and add it again, for example `Conservatory Test Plug (2)`. The scan now checks Indigo again for each Shelly before it adds anything. If you already have a duplicate, delete one of the two devices.

## 4.4.0 — 2 November 2026

**Choose which Shellys become Indigo devices.**

- **The plugin finds your Shellys without creating anything.** While it runs, it notices each Shelly that announces itself on the network and works out what kind of device it is. Nothing is added to Indigo until you ask.
- **A Discovered Shelly menu in New Device and Edit Device.** It lists the Shellys found that match the device type you chose, leaving out any channel that is already an Indigo device. Picking one fills in the IP address, the channel and the power-monitoring setting. You can still type an address yourself. If another device takes that channel while the dialog is open, saving tells you which device has it.
- **A new menu item: Plugins → Shelly Direct → Create Indigo Devices...** Pick one Shelly or all of them, tick the kinds of device you want (relays and plugs, covers, lights, energy meters, sensors) and click **Create Devices**. Only channels that are not already an Indigo device are created, with the same names and settings **Discover Shelly Devices** gives them. Before creating anything, the plugin checks that the right Shelly is still at that address. **Scan Subnets** in the same dialog checks every address in your Discovery Subnets, again without creating anything.
- **Discover Shelly Devices** is unchanged and still creates a device for every new Shelly it finds.
- **Gen 4 relays and dimmers show their inputs.** A Gen 4 relay or dimmer now has an **input0** state (and **input1** and so on where it has more inputs) that is on while the switch or button wired to it is closed. A switch input is read from the Shelly directly. A Shelly does not report whether a button input is being held, so that is read over Modbus if you have switched Modbus on in the Shelly's own settings, and otherwise follows the button being pressed and released. The plugin only reads over Modbus, never switches it on and never changes a setting. An input the plugin cannot read is left blank, never shown as off. **inputReadVia** says how the input was read.

## 4.3.6 — 1 November 2026

Three faults found by a code review are put right.

- **No more old readings shown as current after a restart.** When Indigo, the plugin or the Mac restarted, each Shelly kept showing the readings it had before the restart until three polls in a row had failed, which took a minute or more. A plug switched off at the wall during the restart could show its old power, such as 1,800 W, as if it were still drawing it, and Appliance Monitor could take that as the start of a cycle. Now a Shelly that fails its first poll after a restart is marked offline straight away. Once a Shelly has answered, a single lost poll still does not mark it offline, so a short Wi-Fi drop in the middle of a wash is ignored as before. The power reading is not set to 0 when a Shelly goes offline, because Appliance Monitor relies on the last reading while a cycle is running.
- **One Shelly that stops answering no longer slows down all the others.** The plugin's occasional check on each Shelly's Wi-Fi signal and uptime was retried every 10 seconds when it failed, instead of waiting until it was next due. When several plugs dropped off the Wi-Fi together, every round of polling waited on each of them in turn, and readings from the plugs that were still working went stale. A failed check now waits for its normal interval.
- **An energy meter no longer records a missing figure as 0 W.** If a Shelly Pro EM or 3EM left a figure out of its reply, the plugin wrote 0 W (or 0 V, 0 A) as if it were a real reading. It now writes only the figures the Shelly actually sent and keeps the last real reading for the rest. Plugs and relays already worked this way.

## 4.3.5 — 5 October 2026

**A quieter stop.** When the plugin stopped, a message from a Shelly's live connection could arrive after Indigo had already closed its own connection to the plugin. The plugin tried to write it down anyway and left a "CClientMgr not created" line in its own log. The plugin now notes that it is stopping as soon as Indigo says so, and from then on ignores anything arriving from the live connections, the Shellys' own switch and button messages, and the checks that run in the background. It also closes the live connections and waits a few seconds at most for them to finish. Nothing changes while the plugin is running.

## 4.3.4 — 5 October 2026

Three faults found by an outside review are put right.

- **A command is no longer sent to the wrong Shelly.** When the plugin has found a different Shelly answering at a device's address, it now refuses that device's on, off, brightness, colour, blind and timed commands, and the Event Log says which Shelly is there. Before, it stopped recording that device's readings but still sent its commands, so a mixed-up address could switch another plug. A Shelly that is simply not answering, or has not been checked yet, still gets its commands straight away, so a garage door or a light is never left uncontrollable. Once the plugin finds the device again by its MAC address, its commands go through again by themselves.
- **A disabled device ignores its Shelly.** Switch changes and button presses from a Shelly whose Indigo device is disabled no longer change the device or fire its button triggers.
- **The energy history file cannot be left half-written.** The plugin now writes it to a spare file first and swaps it in, so a crash or a full disk part-way through leaves the old copy whole.

## 4.3.3 — 5 October 2026

**Shelly Dimmer and RGBW lights work from Indigo again.** Turn On, Turn Off, Toggle, Set Brightness, Brighten By and Dim By on a Shelly Dimmer or a Shelly RGBW failed every time. The Event Log showed "actionControlDimmer exception" and the light did nothing. The plugin was asking Indigo for a list of dimmer actions that does not exist, instead of the list Indigo really has. Relays, covers and the rest were never affected. The **Set RGBW Color** action was not affected either, because it takes its own route.

## 4.3.2 — 29 September 2026

Fewer false alarms at midnight. Just after midnight five or six plugs a night logged "cumulative energy went backwards" when their first reading came in a fraction of a watt-hour below the new day's starting point, because that reading was slightly older than the one taken at midnight. A drop that small now simply means no energy used yet. A real counter reset, which falls much further, is still checked twice before it is believed, as before. The energy figures themselves were never affected.

## 4.3.1 — 28 September 2026

No change to how the plugin works. Two notes in the code now explain why the relay list for the Switched Outside Indigo trigger, and discovery, include disabled devices.

## 4.3.0 — 27 September 2026

Writing the guide turned up a few things that did not work as they should, and this version puts them right.

- **The smoke and flood alarms show in Indigo.** The alarm now turns the device on while it is going off and off once it has stopped, so the device list shows it and a trigger can watch it. Before this the alarm only reached the Event Log and the mirrored variable.
- **The i4's first input shows in Indigo**, as the device's own on or off, alongside the other three inputs.
- **The energy meter shows its total power**, in the device list and for a trigger to watch.
- **The H&T, Smoke and Flood report their battery.** It comes with every reading, alarm and all-clear. A sensor set up before this version needs waking with its button and a **Reconfigure Webhooks (All Devices)** to start sending it.
- **The Flood Sensor no longer has a temperature reading.** Shelly's flood sensors have no thermometer, so it was always blank.
- **Accept Replaced Shellys**, a new menu item, lets a device take on a Shelly you have swapped for a new one at the same address, keeping its name, triggers and control pages. The log used to tell you to clear the old Shelly's number in the device dialog, which has no such box, so the only way out was to delete the device and start again.
- **BLU buttons no longer write a reading that went nowhere.** Each press used to set a value the button does not have. The press is still shown in **Last Action** and **Press Count**, and still runs the **BLU Button Pressed** trigger.
- **High Power Alert no longer trips over a missing reading.** When a plug's answer came without a power figure, its regular check failed and the log reported a problem with the plug. Now the alert just waits for the next reading.

## 4.2.0 — 26 September 2026

A new **Set Firmware Hold** action ticks or unticks **Hold Firmware** on a device, so it can be changed from a schedule or a script as well as the device dialog.

## 4.1.0 — 26 September 2026

- **Two new menu items**, **Show Electricity Price on All Plugs** and **Stop Showing Electricity Price on Plugs**, set the price light on every plug with an LED ring at once, instead of one dialog per plug. A plug that cannot be reached is ticked anyway and shows the price when it is back.
- **The LED ring, colour and switch-settings commands work.** The way their settings were written into the request made the Shelly refuse them, so none of them had worked before.
- **"- none -" in the price menus means none.** It used to fall back to the first variable in the list.

## 4.0.0 — 26 September 2026

**A live connection to every Shelly.** The plugin keeps a connection open to each Shelly, and the Shelly tells Indigo about every change the moment it happens — a switch turning on or off, a button press, a change in power.

- Checking drops to every five minutes as a backstop while the connection is up, and goes back to its normal pace the moment it is not.
- Power readings are written at most every 30 seconds, the same pace as before, so SQL Logger gets no more history than it did.
- Webhooks stay in place as a fallback. One arriving while the connection is up is ignored, so nothing happens twice.
- The connection is not used while Shelly Username and Password are set. Those installs work exactly as before.
- A tick box in the plugin's settings turns it off.

## 3.20.0 — 26 September 2026

- **The electricity price on your plugs' LED rings** — green at the cheap rate, amber at the standard rate, red at the peak rate, bright while the plug is on and dim while it is off. The price comes from a variable holding the day's rates in Octopus's format, or one holding the price now. Untick it and the ring goes back to how it was.
- **Safety settings held on the plug itself** — turn off after so many minutes, cut the power above a wattage or current, and what to do after a power cut. The Shelly enforces them, so they keep working when Indigo is down, and the plugin puts them back if something else changes them.
- **Firmware updates from Indigo** — an **Update Firmware** action and an **Update Firmware on All Devices** menu item, which update one Shelly at a time, wait for each to come back, and switch a relay back if the restart changed it. **Hold Firmware** keeps a device out of it. The daily firmware notice reads as a sentence.
- **One line when the network drops.** When three or more Shellys stop answering within three minutes of each other, the log says so in one line and a new **Several Devices Offline Together** trigger runs. A Shelly that drops for a minute and comes straight back gets one quiet note.
- **Who switched it.** Each relay has a **Last Switched By** state, and a new **Switched Outside Indigo** trigger runs when anything other than Indigo switches it.
- **A lost command is sent again**, once, a second later, before it is reported as failed.
- **BLU sensors without scripts.** A new **Shelly BLU Sensor** device reads a BLU H&T, Door/Window, Motion or Distance sensor through a Gen 3, Gen 4 or Pro Shelly's own Bluetooth support, and a new **Show BLU Devices on Gateways** menu item lists what is paired with each gateway. I built this from Shelly's documentation and a Gen 4 gateway, with no BLU sensor to test against.

## 3.19.0 — 26 September 2026

Fixes from a full review of the plugin.

- **A plug could report as another device.** When two devices had once shared an address, a plug could keep the other device's webhooks for ever, and switching it wrote its on and off into the other device. The plugin now removes any webhook that belongs to a device on a different Shelly, points at an old Indigo address or port, or is there twice, and ignores a webhook that did not come from the Shelly it names. A new **Check Webhook Sender** tick box turns that check off for networks where a router changes the addresses.
- **Button and input webhooks work.** The plugin had been asking for them under names Shelly does not use, so no i4, Uni or relay input had ever sent a press to Indigo.
- **Webhooks are set up one at a time per device.** Two could overlap after a settings change, and some plugs ended up with every webhook twice. A device no longer restarts when the plugin saves something it has learned about it, such as its MAC address.
- **The midnight energy reset is checked like every other reading.** It confirms the Shelly's identity, ignores a reading below the day's starting figure, and does not write a second history row for a day already counted. A counter reset that turns out to be a glitch is undone when the real figure comes back.
- **New readings keep their type**, so SQL Logger no longer gets a second column for one reading.
- **Shellys bought new work.** A Shelly that leaves the factory on firmware 2.0 or later only accepts secure connections, and the plugin now uses one for any Shelly that asks.
- **The model list covers the Gen 3 and Gen 4 range**, including the Zigbee versions and Pro Shellys with the add-on fitted.

## 3.18.4 — 23 September 2026

Your plugs no longer fill SQL Logger's history with counters. Every Shelly reports a running on-time counter, how long since it restarted and its Wi-Fi signal, and they change on nearly every check. The plugin now tells SQL Logger to skip those three, and keeps anything you had already told it to skip. Power, voltage, current, energy and temperature are logged as before.

## 3.18.3 — 21 September 2026

No change to what the plugin does. Some comments in the plugin, and the tests, used real network hardware addresses from my own plugs as examples. They are now made-up example values.

## 3.18.2 — 20 September 2026

A BLU button shares its gateway's address, so when the plugin repaired an out-of-date webhook it could pick the button instead of the gateway. It now always picks the right one.

## 3.18.1 — 8 September 2026

A plug that vanishes in the moment between being found and having its webhooks set up is no longer reported as a warning straight away. It only warns after three failed tries in a row, the same as the six-hourly webhook check.

## 3.18.0 — 6 September 2026

Every on and off command now goes to the plugin's own log instead of the Indigo Event Log, with a new **Show Device Activity in the Indigo Event Log** tick box to put them back. Blinds moving, failed commands, Shellys going offline, and smoke and flood alarms still always reach the Event Log.

## 3.17.0 — 29 August 2026

A new **Detail Sweep**, every five minutes to start with and adjustable per device, reads what each Shelly knows about itself — its own Wi-Fi signal, which access point it is on, how long since it restarted, and its cloud connection.

## 3.16.4 — 15 August 2026

A plug switched off at the wall is unreachable at midnight, when the plugin resets its daily energy count. That is now an ordinary note rather than a warning. A midnight failure for any other reason is still a warning.

## 3.16.3 — 9 August 2026

The midnight energy reset skips a Shelly already known to be offline, rather than warning about it every night. A plug switched off at the wall between uses had produced a warning a night, and one that had genuinely died looked just the same.

## 3.16.2 — 27 July 2026

A second way for a day's energy to jump to an impossible figure is closed. A Shelly that reported zero for a single reading made the plugin start counting from nothing, and the next reading became its whole lifetime total. The plugin now waits for a second low reading before it believes one. A Shelly that has been away for weeks no longer has all that energy written down as a single day.

## 3.16.1 — 21 July 2026

Housekeeping on the small file of shared code every one of my plugins carries. Turning log timestamps on and off twice no longer gives every line two timestamps, and a setting saved as the word "false" is read as off.

## 3.16.0 — 21 July 2026

**Each Shelly is known by its MAC address, not its network address.** When a router gave one plug's address to another, two Indigo devices ended up reading the same plug, and one recorded 3,446 kWh in a day. Now every Shelly proves who it is before anything is recorded. If a different Shelly answers, nothing is written, and the plugin looks for the right one by the announcements Shellys make on the network, updating the address itself when it finds it. The device dialog refuses an address another device already uses, and a new **Show mDNS Discovered Shellys** menu item lists what is on the network.

## 3.15.1 — 21 July 2026

Warnings and errors appear in the Event Log as warnings and errors. Before, they all appeared as ordinary lines.

## 3.15 — 17 July 2026

- A new **Test Shelly Connection** menu item checks the whole set-up and writes one summary to the log, made for a support post.
- The **Webhook Listener Port** can be changed, for anyone with something else on 8178.
- Discovery reports its progress, and names the devices you already have that did not answer.
- The plugin no longer installs its own copy of a library Indigo already provides, which makes the install much smaller.

## 3.14 — 17 July 2026

Fixes from the same review: a busy Shelly that sends back part of a reading no longer gives false zero readings, a failed webhook set-up is reported rather than hidden, the plugin starts without waiting on Shellys that are away, and the H&T has its own temperature state.

## 3.13 — 16 July 2026

More fixes from the same review. The Uni's inputs update, battery sensors use the right settings and stop showing offline between their reports, a Shelly that is away is checked less often, the settings in the shared settings file are no longer forgotten when you save the dialog, and discovery handles replaced and unknown Shellys more carefully.

## 3.12 — 16 July 2026

Fixes from a thorough review of the plugin.

- Shellys with several outputs no longer have their outputs remove each other's webhooks, and discovery makes a device for every output of a multi-output dimmer or meter.
- A Shelly that is away at midnight no longer spoils the next day's energy figures.
- Energy meters and RGBW colour commands use the right commands for these Shellys.
- **Set Light Effect** says in the log that these Shellys have no effects, rather than doing nothing silently.

## 3.11 — 19 June 2026

Stops a Shelly repeatedly logging that its webhooks were missing. Two Indigo devices pointed at the same plug had been removing each other's webhooks. The plugin now spots two devices on one Shelly, says in the log which to delete, and stops retrying a repair that does not hold.

## 3.10 — 13 June 2026

A quieter start. Several sensor device types declared a state Indigo already provides, and Indigo complained about it each time the plugin loaded.

## 3.9 — 13 June 2026

Discovery handles models it does not know. Instead of assuming a plain relay, it asks the Shelly what it has and creates the right kind of device with the right number of outputs.

## 3.8 — 10 June 2026

No change to what the plugin does. The code is now checked automatically each time it changes.

## 3.7 — 6 June 2026

The midnight energy reset still happens when a restart spans midnight, energy figures are safe when two readings arrive at once, and the **High Power Alert** trigger only offers devices that can raise it.

## 3.6 — 6 June 2026

A reading that arrives without its energy total keeps the last good figure, rather than counting as zero and giving a false spike. One misbehaving Shelly can no longer stop the plugin checking the others.

## 3.5 — 5 June 2026

The sensor devices answer **Send Status Request**, and the daily firmware notice reaches Pushover.

## 3.4 — 23 May 2026

Every log line starts with the time to the thousandth of a second, with a menu item to turn that off.

## 3.3 — 23 May 2026

The Shelly username, password and discovery ranges can be kept in the shared settings file, like the Indigo server's address.

## 3.2 — 16 May 2026

Log lines have a consistent form.

## 3.1 — 15 May 2026

A switch changed at the wall is logged once, not twice.

## 3.0 — 13 May 2026

The names of the device states changed to the form Indigo expects, such as **powerWatts** in place of **power_watts**. Triggers and control pages that used the old names needed updating. The Indigo server's address can be kept in the shared settings file.

## 2.7 — 10 May 2026

Every reading a Shelly reports that has no state of its own — power factor, frequency, Wi-Fi signal and so on — is added to the device as an extra state.

## 2.6 — 26 April 2026

Discovery recognises a Shelly that has moved to a new address by its MAC address, and updates its device rather than making a second one.

## 2.5 — 24 April 2026

Support for the Shelly BLU Button and BLU RC Button 4, through a mains Shelly acting as a Bluetooth gateway, with a new **BLU Button Pressed** trigger.

## 2.3 — 12 April 2026

Energy is counted in kWh only. The cost figures, and the settings for rates and currency, are gone.

## 2.2 — 23 March 2026

First public release: relays, covers, dimmers, RGBW, energy meters, the Uni, the i4, the H&T, Smoke and Flood, with webhooks, discovery, energy tracking, variable copies, triggers and firmware notices.
