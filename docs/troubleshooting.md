---
title: When something goes wrong
nav_order: 14
---

# When something goes wrong

Each section starts with what you see, then what it means and what to do.

## A device is red and says unreachable, or shows Device Online false

The Shelly has missed three checks in a row, or nothing has been heard from it for the **Offline Detection Threshold**. Indigo's device list shows it in red with the word `unreachable`, and its **Device Online** state is false. A Shelly that has not answered once since the plugin started goes offline on its first missed check, so a plug switched off at the wall shows False at once after a restart.

- Check it has power, and that the Shelly app can see it.
- Choose **Plugins → Shelly Direct → Show mDNS Discovered Shellys**. If the list says the device's stored address is out of date, the plugin moves the device to the new address by itself. **Discover Shelly Devices** does it at once.
- If the plug is switched off at the wall on purpose between uses, tick **Suppress Offline Alerts** in its settings, so it goes offline quietly and is not shown in red. The same box is in the settings of a blind, dimmer, RGBW, energy meter, Uni, i4 and every battery sensor.

When it answers again, the red goes and **Device Online** goes back to true by itself.

A battery sensor you have just added shows `unreachable` until its first message arrives. Press its button to wake it.

## The log says several Shelly devices stopped answering together

Three or more Shellys dropped off within three minutes of each other. That is almost always the Wi-Fi or the router rather than the Shellys. Check your access points and router, and the Shellys come back by themselves when the network does.

## A device is red and says wrong device, or the log says "wrong device at" an address

A different Shelly is answering at this device's address. The device is shown in red with the words `wrong device` until the right Shelly is found again or you accept the new one. Nothing from it is recorded, so its readings cannot end up on the wrong device, and no command is sent to it, so switching the device in Indigo cannot switch the other Shelly. The log says "not sent: a different Shelly ... answers at" each time a command is held back. Its webhooks are ignored too, and none are set up on the other Shelly.

- If your router has moved the Shelly to a new address, the plugin looks for it and updates the device itself — give it a few minutes, or run **Discover Shelly Devices**.
- If you have replaced the Shelly with a new one at the same address, the new one has a different MAC address, so the plugin will not take it as the old one until you tell it to. Choose **Plugins → Shelly Direct → Accept Replaced Shellys**. The device keeps its name, triggers, schedules and control pages, and takes on the new Shelly. The plugin checks first that the new Shelly is answering and that the old one has not simply moved to another address, and says in the Event Log what it did. It counts the old Shelly as moved only when it has heard from it at another address in the last half hour, or when the old Shelly answers there when asked. The device's energy figures for today and this month start again from the new Shelly. Earlier days are kept.
- If **Accept Replaced Shellys** says "Not accepted" and names another device, the Shelly at this address is the one that device already has. Two Shellys have probably swapped addresses. Check the address of each.
- If you have corrected the device's address yourself, the plugin checks the Shelly at the new address on its next check and carries on there.

## The log says "no reply came back" to a command

The plugin reached the Shelly and sent the command, but no answer came back in time. That usually means a weak or busy Wi-Fi link. The Shelly may or may not have acted.

The plugin never sends such a command a second time. If the first one did arrive, a relay that switches itself back, such as one that pulses a garage door or a gate, would act twice. It reads the relay once instead and says what it found:

- "the Shelly reads on, which is what was asked for" (or off) means the relay is as you wanted it and nothing more is needed.
- A warning that the command "was not sent again" means the plugin could not tell. Look at the device, or at whatever it controls, and send the command again yourself if it did not act. The device's state in Indigo is put right at the next check.

If you see this often for one Shelly, look at its Wi-Fi signal, and try a longer **HTTP Request Timeout** in the plugin's settings.

## A switch at the wall takes a while to show in Indigo

Neither the live connection nor the webhooks are reaching Indigo, so the change waited for the next check.

- Check **Indigo Server IP** in **Plugins → Shelly Direct → Configure** is the address of the Mac that runs Indigo.
- Run **Plugins → Shelly Direct → Test Shelly Connection** and read what it says about the webhook listener.
- Check nothing between your Shellys and the Indigo Mac, such as a firewall, blocks port 8178.
- Run **Plugins → Shelly Direct → Reconfigure Webhooks (All Devices)**.
- Choose **Show Plugin Info** and look at the **Live Connections** line. If it says none are up, check **Live Connection to Each Shelly** is ticked. A Shelly with a password needs that password set in Indigo, in the device's **Password for this Shelly** field or the plugin's **Shelly Password**; the Event Log says so once if it is missing or refused.

## wsConnected says false on every Shelly

That is correct, and nothing is wrong. `wsConnected` says whether the Shelly has connected outwards to a websocket server set in the Shelly's own settings, which few people use. It does not describe Indigo's connection to the Shelly. Look at the **Live Connection to Indigo** state on the device instead. `cloudConnected` and `mqttConnected` are the same kind of thing: the Shelly's own links to Shelly's cloud and to an MQTT broker.

## Live Connection to Indigo says not connected

- If every device says so, check **Live Connection to Each Shelly** is ticked in **Plugins → Shelly Direct → Configure**. If your Shellys have a password, look in the Event Log for a line saying a Shelly refused the password or asked for one.
- If one device says so, check its **Device Online** state. A Shelly that is switched off at the wall or has lost its Wi-Fi has no connection, and the plugin reconnects by itself when it comes back, within two minutes.
- Just after the plugin starts, every device says not connected for a few seconds until its connection is up.

## The log says "Could not start webhook listener on port 8178"

Something else on the Mac is already using that port. Choose another number, such as 8180, in **Webhook Listener Port**, click **Save**, and restart the plugin with **Plugins → Shelly Direct → Reload**. Your Shellys are pointed at the new number by themselves.

Until it can listen, the plugin sets up no webhooks, and **Reconfigure Webhooks** says why it did nothing. It tries the port again by itself every few minutes, and once the port is free the log says "Webhook listener started on port 8178 at last" and your Shellys' webhooks are set up then.

## The log says "ignored a request" or "could not handle a request" (said at most once an hour)

Something sent the webhook port a request the plugin could not use: a body that is not a button press it can read, or a button number that is not a whole number. The plugin answers it with an error and records nothing. A caller that goes quiet part way through is dropped after ten seconds without a word in the log, and so is one that takes more than 20 seconds in all to send its request, however slowly it trickles in. It says so at most once an hour for each kind, so a chatty device cannot fill the log. A device that sends it steadily is worth a look, and **Reconfigure Webhooks (All Devices)** puts the plugin's own webhooks back as they should be.

## The log says "Webhooks skipped - no Indigo server IP configured"

Fill in **Indigo Server IP** in **Plugins → Shelly Direct → Configure**, or in the shared settings file described on the [Settings](settings.md) page.

## Discovery finds nothing

- Check **Discovery Subnets** holds only the first three numbers, such as `192.168.1`, not `192.168.1.0`.
- Check your Shellys really are in that range — the Shelly app shows each one's address.
- Discovery only finds Plus, Pro, Gen 3 and Gen 4 Shellys. The older Gen 1 models need my [Shelly Gen 1](https://github.com/Highsteads/ShellyGen1) plugin.
- Battery sensors are usually asleep. Add them by hand.

## A battery sensor says "Sensor webhook not configured (device likely asleep)"

The sensor was asleep when the plugin tried to set it up. Press the sensor's button to wake it, then straight away choose **Plugins → Shelly Direct → Reconfigure Webhooks (All Devices)**. The log line also gives the web address, if you would rather put it into the sensor's own settings by hand.

## A plug's price light does not change

- Check **Show Electricity Price on Plug LED Rings** is ticked in the plugin's settings, and that at least one price variable is chosen.
- Check the variable holds a price — a number of pence, or a list of rates that covers the present moment.
- Only the Plus Plug UK and the Plug S have a ring. The menu item says which plugs have none.

## Energy Today looks wrong

- After a power cut, the plugin waits for a second reading before it believes a Shelly's total has gone back to zero, so the figure holds still for one check.
- If the log says an earlier counter reset was a glitch and the baselines are restored, the plugin has already put it right. This works when the low readings fell either side of midnight too.
- If the log says the Shelly's energy counter has started again, the Shelly's own total went back to zero and stayed there. Energy Today and Energy This Month carry on from the figures the line gives. Built, not yet proven on a real counter reset.
- If Energy Today jumps by about the Shelly's whole lifetime total some time after that line, the low readings were a glitch and the true total came back after a gap with no readings, so it was taken for a new counter climbing. Energy Today puts itself right at midnight and Energy This Month on the first of the next month, and that day's row in the history stays too high. [Energy tracking](energy.md) says when this can happen.
- A plug that was away over midnight starts its new day when it next answers.
- If the Event Log says the energy file could not be read, the figures count afresh from that start, and the old file is kept beside the new one, so nothing is thrown away.
- If the Event Log says the energy file could not be opened, it is left exactly where it was and nothing is saved over it. Put its permissions right and restart the plugin, and the figures carry on from where they were.

The [Energy tracking](energy.md) page explains how the figures are worked out.

## The log says "The live connection needs the websockets package"

Indigo has not finished installing the extra the live connection uses. The plugin keeps checking your Shellys meanwhile. Restart the plugin with **Plugins → Shelly Direct → Reload** once Indigo has finished.

## The log says "The live connection needs version 15.0 or newer of the websockets Python package"

Python found an older copy of the extra the live connection uses, and the connection would not work with it, so the plugin checks your Shellys instead. Indigo installs the extra only once, so a new version of the plugin does not replace an older copy by itself. The warning names the folder the old copy is in. If that is the plugin's own **Contents/Packages** folder, delete the file in it whose name ends `-pip-install-log-success.txt` and restart the plugin, and Indigo installs the newer version. If it is somewhere else, update websockets there.

## Still stuck?

Choose **Plugins → Shelly Direct → Test Shelly Connection**, copy the lines it writes to the Event Log, and post them on the [Indigo forum](https://forums.indigodomo.com) with a description of what you see. You can also [raise an issue on GitHub](https://github.com/Highsteads/ShellyDirect/issues).
