# Shelly Direct for Indigo

**Control and watch the Shelly Plus, Pro, Gen 3 and Gen 4 range from Indigo, straight over your home network.**

**Version:** 4.8.1 | **Author:** CliveS & Claude | **Needs:** Indigo 2022.1 or later

**[Read the full guide](https://highsteads.github.io/ShellyDirect/)** — setting up, what everything means, and what to do when something goes wrong.

---

## What it does

This plugin lets [Indigo](https://www.indigodomo.com) control the newer Shelly devices. It talks to each one directly over your home network, so there is no Shelly account involved and nothing goes out to the internet.

- **Switches, dims and colours** your Shellys from Indigo, a control page, a schedule or a trigger, the same as any other Indigo device, and drives blinds and shutters.
- **Finds your Shellys for you.** One menu item scans your network and creates a device of the right kind for each Shelly, one per output on a Shelly with several.
- **Shows each change the moment it happens,** because the plugin keeps a live connection open to every Shelly — a switch at the wall, a button press or a change in power.
- **Says whether Indigo is connected to each Shelly,** in a state you can put on a control page or use in a trigger.
- **Shows a Shelly that has stopped answering in red,** with the word `unreachable`, the way Indigo marks any device in trouble.
- **Tells you who switched it** — Indigo, the button on the plug, the Shelly app, its own timer, or starting up after a power cut — and can run a trigger when anything other than Indigo switches it.
- **Counts the energy each plug uses,** today and this month, keeps 30 days of history, and can warn you when a plug draws more than you expect.
- **Shows the electricity price on your plugs' LED rings** — green at the cheap rate, amber at the standard rate, red at the peak rate.
- **Keeps safety settings on the plug itself,** such as turning off after so many minutes or cutting the power above a set load, so they keep working when Indigo is down.
- **Updates your Shellys' firmware** from Indigo, one at a time, leaving alone any you have told it to hold.
- **Knows each Shelly by the number it was made with,** so if your router gives a Shelly a new address the plugin finds it again, and never records one Shelly's readings against another.
- **Works with Shellys that have a password,** live connection included, and a Shelly can have a password of its own.
- **Keeps the log tidy.** When several Shellys drop off the network together, you get one line saying so rather than a warning for each.

## Which Shellys it works with

| In Indigo | Your Shelly |
|---|---|
| **Shelly Relay** | Plugs and relays — Plus Plug UK, S, IT and US, Plug S Gen 3, the 1 and 1PM families, and multi-output Shellys such as the Plus 2PM and Pro 4PM (one device per output) |
| **Shelly Cover / Roller** | A two-output Shelly set up to drive a blind, shutter or gate |
| **Shelly Dimmer** and **Shelly RGBW** | The Plus, Gen 3 and Gen 4 dimmers, the Pro Dimmer, and the Plus RGBW PM |
| **Shelly Energy Meter** | Pro EM, EM Gen 3, Pro 3EM, Pro 3EM-400, 3EM Gen 3 |
| **Shelly Power Meter** | Plus PM Mini, PM Mini Gen 3, Plug PM Gen 3 (built from the documents, not yet proven) |
| **Shelly Plus Uni** and **Shelly Plus i4** | The Plus Uni, and the Plus i4, i4 DC and i4 Gen 3 |
| **Shelly H&T Sensor**, **Shelly Smoke Detector**, **Shelly Flood Sensor** | Plus H&T and H&T Gen 3, Plus Smoke, Flood Gen 4 |
| **Shelly BLU Button**, **BLU RC Button 4** and **BLU Sensor** | Shelly BLU buttons and sensors, through a mains Shelly nearby |

A newer model that is not in the list is set up from what it reports it can do. The [guide](https://highsteads.github.io/ShellyDirect/devices.html) has the full list.

For the older Gen 1 Shellys, such as the original Shelly 1, use my other plugin, [Shelly Gen 1](https://github.com/Highsteads/ShellyGen1).

## Installing

1. Go to the [Releases page](https://github.com/Highsteads/ShellyDirect/releases/latest) and download `ShellyDirect.indigoPlugin.zip`
2. Unzip the downloaded file — you will get `ShellyDirect.indigoPlugin`
3. Double-click `ShellyDirect.indigoPlugin` — Indigo will install it automatically

## Setting it up

1. Open **Plugins → Shelly Direct → Configure**, fill in **Indigo Server IP** with the network address of the Mac that runs Indigo, and **Discovery Subnets** with the first three numbers of your Shellys' addresses, such as `192.168.1`. Click **Save**.
2. Choose **Plugins → Shelly Direct → Discover Shelly Devices**. The plugin scans your network and creates a device for each Shelly it finds, in a device folder called **ShellyDirect**. To choose which Shellys to add instead, use **Plugins → Shelly Direct → Create Indigo Devices...**.
3. Switch a plug with its own button or the Shelly app, and Indigo should show the change straight away.

Battery sensors sleep, so discovery usually misses them. Add those by hand with **New Device**. The [full guide](https://highsteads.github.io/ShellyDirect/) goes through each step, explains every setting, and covers what to do if something does not work.

## What's new

**v4.8.1** — A patch with comments in the code only. Five functions that look alike now say how they differ. Nothing the plugin does changes. The full list is in the changelog.

**v4.8.0** — A new **Shelly Power Meter** device for the Plus PM Mini, PM Mini Gen 3 and Plug PM Gen 3, built from Shelly's documents and not yet proven on a real one. The live connection now works with a Shelly that has a password, and a Shelly can have its own password in its device settings. The energy history export skips a damaged row instead of stopping.

**v4.7.7** — A hand-edited energy file holding a history that is not a list could stop that device's midnight reset and the history export. Such a history is now left alone.

**v4.7.6** — An energy file holding something other than a set of figures for a device (empty, a number or text) could stop that device's readings, the midnight reset and the history export. It now counts as an empty record.

**v4.7.5** — Such a number in a device's own starting totals or last reading in the energy file could still stop that device's readings. Anything unreadable there now counts as not there.

**v4.7.4** — A hand-edited energy file holding a whole number too large to use in a carried-over amount could still stop every reading for one device. Such an amount now counts as nothing.

**v4.7.3** — A hand-edited energy file holding an absurdly long number in the plugin's note of a counter reset could stop every reading for one device. The starting totals and the last reading in that note are now read safely. The Energy tracking page says more exactly when a glitch can still be taken for a new counter.

**v4.7.2** — After a real counter reset, a new counter that climbed past the old figure within two days could be taken for a glitch coming back, which left Energy Today and Energy This Month too low. The plugin now tells a glitch from a new counter by how fast the total got there.

**v4.7.1** — **Suppress Offline Alerts** is now on every kind of device except BLU buttons and remotes, so a blind on an isolator or a battery sensor that has been put away can be kept out of the red. A counter glitch either side of midnight is now undone, where the true total coming back could be shown whole as today's energy.

**v4.7.0** — A Shelly that has stopped answering is now shown in red in Indigo's device list with the word `unreachable`, and one whose address is answered by a different Shelly shows `wrong device`. Tick **Suppress Offline Alerts** for a plug you switch off at the wall. Energy Today and Energy This Month now carry on when a Shelly's own counter restarts, where they used to go back to 0.

**v4.6.3** — **Check Firmware Versions** reads the version each Shelly runs afresh, and says so plainly when it cannot be read.

**v4.6.2** — Firmware follow-ups. **Update Firmware on All Devices** reads each Shelly's version again just before it installs. Versions are compared by their numbers, so a Shelly on a beta can take the release, and **Check Firmware Versions** no longer calls a version that is not newer an update. A Shelly that has moved is followed when its old address no longer answers as that Shelly.

**v4.6.1** — The last fixes from the review. A Shelly is moved to a new address only when its old address no longer answers as that Shelly. **Update Firmware on All Devices** lists a Shelly that is already up to date as up to date. Energy Date always matches its figure at midnight. The Webhook Listener Port takes 1 to 65535 again.

**v4.6.0** — Two new states: **Energy Date** says which day today's energy figure belongs to, and **Device Errors** lists the faults a Shelly reports about itself. Two new triggers: **Device Came Back Online** and **Power Back Within Limit**. **Update Firmware on All Devices** asks first and then says which Shellys it will update. Nothing adds a request to a Shelly on a timer.

**v4.5.14** — A Mac sleep in the middle of a round of polling no longer marks plugs offline. A Bluetooth gateway that refuses a webhook gets one warning, not a false "created" line. If the listener cannot start, the Event Log gives the real reason.

**v4.5.13** — The Configure dialog checks the server address, the webhook port, the battery silence limit and the price limits before it saves. Saving a device's settings unchanged no longer restarts the device. The price light puts a ring back after ten minutes without a known price. **Discover Shelly Devices** lists a Shelly that has a password and asks you to add it by its address, where it used to guess the type.

**v4.5.12** — After a live connection drops, the plugin reconnects in about five seconds and polls the device on the next round, and your Shellys no longer all reconnect in the same second after a Wi-Fi outage. Device settings are written only when something changed, so a device is not restarted for no reason. A clock set days ahead no longer freezes the energy figures.

**v4.5.11** — The listener drops a silent connection after ten seconds and answers nonsense with a plain refusal. If its port is in use at start the plugin retries by itself and sets up the webhooks when the port is free. Webhooks follow a changed Indigo address a moment after Save. A blind gets a webhook for each of opening, closing and stopping. **Dim By** on a light that is off does nothing.

**v4.5.10** — The Shelly username and password now go only to your own devices, never to a scanned address or a host that merely announces itself. Webhooks are created, changed or removed only on a Shelly the plugin has confirmed is the right one. **Accept Replaced Shellys** refuses a Shelly that already belongs to another of your devices.

**v4.5.9** — The energy figures no longer take a bad reading as a starting point, so a new device's first day cannot show its lifetime total and today's figure does not step back. Today's energy reads 0 at midnight straight away. The energy file is saved within five minutes of a change, and an unreadable one is kept aside under a dated name, not overwritten. A stop of more than two days is no longer written to the history as one large day.

**v4.5.8** — A reading the Shelly did not send is no longer made up, so a reply with no on/off state leaves the device as it was. **Set Brightness**, **Brighten By** and **Dim By** now reach a Shelly dimmer or RGBW. **Lock Off** counts an unrecognised setting as locked. A Shelly that answers with an error warns once, and a Mac sleep no longer marks every device offline at once.

**v4.5.7** — A plug that comes back after missing three or more polls is checked before its first reading is used, so a different Shelly that has taken its address does not write to your device. Correcting a device's address clears an old "wrong device" refusal at once. **Accept Replaced Shellys** trusts only a recent sighting of the old Shelly and restarts the energy figures from the new one. **Discover Shelly Devices** moves every output of a multi-output Shelly together. A firmware notice that could not be sent is tried again the next day.

**v4.5.6** — A command to a Shelly that already shows as offline is tried once, so Indigo waits about three seconds, not seven. **Turn Off After** left blank now leaves the Shelly's own timer alone, which matters for a relay that pulses a garage door or gate, and the device dialog refuses values it cannot use. **Lock Off** is read the same way everywhere it is checked. The position, tilt, brightness and colour action dialogs check what you type and accept a variable.

**v4.5.5** — **Update available** now means a stable version newer than the one the Shelly runs. A beta on offer no longer counts, and the version state goes blank when nothing is waiting, so expect that state to change from true to false on the first check. The daily firmware notice mentions each Shelly and version once and leaves out held Shellys. After a hand-started update an output is switched back only when that is plainly safe, never a relay with its own timer or auto-off and never a **Lock Off** output to off.

**v4.5.4** — A command is never sent twice after a lost reply. Before, a command with no answer was sent again a second later, and on a relay that switches itself back (a garage door or gate pulse) that could turn one press into two. Now the plugin resends only when the first command provably never left, and after a lost reply it reads the relay back and says in the Event Log what it found. **Turn On For N Seconds** now respects **Lock Off**, ignores a disabled device and checks its Seconds value.

**v4.5.3** — Housekeeping only: nothing changes in how the plugin works. The long version history at the top of plugin.py now lives only in the changelog.

**v4.5.2** — A relay that its own timer switches off is now reported as switched by **the device's own timer**. Before, if Indigo had switched it on, **Last Switched By** went on saying Indigo and **Switched Outside Indigo** did not fire. The same now applies when **On For Seconds** runs out. The three timer readings (**TimerDuration**, **TimerStartedAt** and **TimerType**) also go back to zero and blank once a timer has finished; before, they kept the last timer's values.

**v4.5.1** — Deleting a Shelly device from Indigo now removes its stored energy history straight away. Before, it stayed in the plugin's energy file until the plugin was next restarted.

**v4.5.0** — Each device now says whether Indigo is connected to it. Every mains Shelly device has a new **Live Connection to Indigo** state (`liveConnection`), true while the plugin's live connection to that Shelly is up. The older `wsConnected`, `cloudConnected` and `mqttConnected` states are the Shelly's own outward links (to a websocket server, Shelly's cloud and an MQTT broker), never Indigo's connection, and their labels now say so. **Show Plugin Info** names any device without a live connection, and **Device Health Summary** has a **Live** column.

**v4.4.1** — A scan no longer adds a Shelly twice. If you ran **Create Indigo Devices...** while a scan was still running, the scan could add the same Shelly again. It now checks Indigo again for each Shelly first.

**v4.4.0** — Choose which Shellys become Indigo devices. The plugin now notices Shellys on your network by itself without creating anything. **New Device** has a **Discovered Shelly** menu: pick a Shelly from it and the address and channel are filled in for you. It only lists channels that are not already an Indigo device. A new menu item, **Plugins → Shelly Direct → Create Indigo Devices...**, creates devices for one Shelly or all of them, only for the kinds you tick, and skips anything you already have. **Discover Shelly Devices** works exactly as before. Gen 4 relays and dimmers also gain an **input0** state that shows when the switch or button wired to them is closed, read over Modbus for a button input if you have switched Modbus on in the Shelly's settings.

**v4.3.6** — Readings that look live are live. After Indigo or the Mac restarts, a Shelly that does not answer is now shown as offline straight away, instead of showing its last power reading from before the restart as if it were current for a minute or more. One Shelly that stops answering no longer slows down the polling of all the others. A Shelly Pro EM or 3EM that leaves a figure out of its reply no longer has it recorded as 0 W; the last real reading is kept.

**v4.3.5** — A quieter stop. When Indigo or the server shuts down, a message from a Shelly's live connection that arrives at that moment is now ignored, instead of leaving a "CClientMgr not created" line in the plugin's own log. Nothing changes while the plugin is running.

**v4.3.4** — A command is no longer sent to the wrong Shelly. When a different Shelly answers at a device's address, the plugin now refuses that device's commands and says so in the Event Log, instead of switching whatever plug is there. A Shelly that is merely not answering still gets its commands at once. A disabled device also ignores its Shelly's switch changes and button presses, and the energy history file can no longer be left half-written by a crash.

**v4.3.3** — Shelly Dimmer and RGBW lights work from Indigo again. Turn On, Turn Off, Toggle, Set Brightness, Brighten By and Dim By on them failed every time and logged "actionControlDimmer exception", because the plugin asked Indigo for a list of dimmer actions that does not exist. Relays, covers and the rest were never affected.

**v4.3.2** — Fewer false alarms at midnight. Plugs no longer log "cumulative energy went backwards" when the first reading after midnight comes in a fraction of a watt-hour below the new day's starting point. The energy figures were never wrong, only the warning.

**v4.3.1** — No change to how the plugin works. Two notes in the code now explain why the relay list for the Switched Outside Indigo trigger, and discovery, include disabled devices.

**v4.3.0** — The smoke and flood alarms, the i4's first input and the energy meter's total power now show in Indigo, and the H&T, Smoke and Flood report their battery. A new **Accept Replaced Shellys** menu item lets a device take on a Shelly you have swapped for a new one. A plug with a High Power Alert no longer reports a false problem when a reading comes without a power figure. BLU buttons no longer write a reading that went nowhere on every press.

**v4.2.0** — A new **Set Firmware Hold** action ticks or unticks **Hold Firmware** on a device, so it can be changed from a schedule or a script as well as the device dialog.

Every version is listed in the [version history](https://highsteads.github.io/ShellyDirect/changelog.html).

## Authors & licence

Vibed into existence by **CliveS**, who knew what he wanted, argued until he got it, and tested it on a real house. Typed at inhuman speed by **Claude** (Anthropic), who mostly did as it was told.

© 2026 CliveS · [MIT licence](LICENSE) — copy it, fork it, bend it, break it, fix it, ship it. If it breaks, you get to keep both pieces.
