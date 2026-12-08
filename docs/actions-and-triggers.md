---
title: Actions and triggers
nav_order: 11
---

# Actions and triggers

## Switching and dimming

Every Shelly device that switches or dims answers Indigo's standard actions, wherever you use them — a control page, a schedule, a trigger or an action group:

- **Turn On**, **Turn Off** and **Toggle** on a relay, a Uni, a dimmer or an RGBW. On a cover, Turn On opens it and Turn Off closes it.
- **Set Brightness**, **Brighten By** and **Dim By** on a dimmer or an RGBW.
- **Send Status Request** on any device that can be asked, which reads it there and then rather than waiting for the next check.

If the plugin cannot connect to the Shelly, it tries once more a second later, and if that fails too, the Event Log says the command failed. A Shelly that Indigo already shows as offline gets one try and no second one, so a plug switched off at the wall does not hold up your other commands for longer than it must. If the Shelly was reached but no reply came back, the command is not sent a second time, because it may already have arrived and a relay that pulses a door or a gate would act twice. [How it works](how-it-works.md) says what the plugin does instead.

If **Lock Off** is ticked on a relay, Indigo will not switch it off. A setting the plugin cannot read as plainly off counts as locked. Turn Off and a Toggle that would turn it off are refused, with a warning in the Event Log, and All Off does not switch it off either. **Turn On For N Seconds** is refused too, because it turns the relay off again, and so is a brightness of 0. Turn On still works. It is meant for anything that must stay on.

The lock covers what Indigo sends and nothing else. It cannot stop the button on the plug itself, the Shelly app or a schedule set on the Shelly.

If a device has no IP address, nothing can be sent to it, and the Event Log has one error naming the device and the command that was not sent.

## The plugin's own actions

These are under **Device Actions → Advanced** when you add an action.

| Action | For | What it does |
|---|---|---|
| **Turn On For N Seconds** | Relay | Turns the relay on and off again after the number of **Seconds** you set, 1 to start with. Seconds must be a number above zero and can be a decimal such as 0.5 or 2.5. The dialog will not save anything else, and if the action runs with anything else it is refused, with an error in the Event Log, and nothing is sent. The Shelly does the timing, so it turns off on time even if Indigo is busy. One second suits most garage door openers. The pulse is never sent twice, and the action is refused on a relay with **Lock Off** ticked. |
| **Open Cover**, **Close Cover**, **Stop Cover** | Cover | Drive the blind or shutter. |
| **Go To Position** | Cover | Moves it to a **Position** from 0 (fully closed) to 100 (fully open), as a whole number. |
| **Set Tilt Angle** | Cover | Sets the slats of a venetian blind, from 0 (closed) to 100 (open), as a whole number. |
| **Set Brightness** | Dimmer | Sets the brightness, from 0 to 100, as a whole number. |
| **Set RGBW Color** | RGBW | Sets **Red**, **Green**, **Blue** and **White**, each from 0 to 255, and **Brightness** from 0 to 100, and turns the light on. If the RGBW is set up in the Shelly app to drive plain white lights, it has no colour to set, and the Event Log says so. |
| **Set Light Effect (not supported)** | RGBW | Does nothing, and says so in the Event Log and in its own dialog, because these Shellys have no equivalent of the effects on the older models. It is kept so older actions do not break. |
| **Update Firmware** | Any mains Shelly | Installs the latest firmware — see [Firmware updates](firmware.md). |
| **Set Firmware Hold** | Any mains Shelly | Ticks or unticks **Hold Firmware** on the device. |

Every blind or shutter movement goes in the Event Log, because it is something done to the house.

The dialog for each of these checks the numbers when you save it, and tells you which field is wrong. If an action runs with a value that is not a number, nothing is sent, and the Event Log has one error naming the device and the field.

A number field can take its value from an Indigo variable or a device state. Type Indigo's own markup in the field, such as `%%v:123456%%` for the variable with that ID, and the plugin fills it in each time the action runs. A field with a plain number in it is sent exactly as before.

## Triggers

Create a new trigger and set its type to one of these under **Shelly Direct**.

| Trigger | Runs when | You can choose |
|---|---|---|
| **Button Input Pressed** | A button wired to a relay, a Uni or an i4 is pressed | The device or **Any Device**, the input (0 to 3, or any), and the kind of press — single, double or long, or any |
| **BLU Button Pressed** | A BLU Button or BLU RC Button 4 is pressed | The device or **Any BLU Device**, the kind of press — single, double, triple or long, or any — and on the RC Button 4, which button |
| **Switched Outside Indigo** | A relay switches and Indigo did not switch it — its button, the Shelly app, its own timer, or coming back after a power cut | The relay or **Any Relay** |
| **Device Went Offline** | A Shelly stops answering | The device or **Any Device** |
| **Device Came Back Online** | A Shelly that **Device Went Offline** ran for answers again | The device or **Any Device** |
| **High Power Alert** | A relay's power goes above its **Alert Threshold** — see [Energy tracking](energy.md) | The relay or **Any Device** |
| **Power Back Within Limit** | A relay's power, after a **High Power Alert**, falls back to its **Alert Threshold** or below | The relay or **Any Device** |
| **Several Devices Offline Together** | Three or more Shellys stop answering within three minutes of each other — usually the Wi-Fi or the router rather than the devices | Nothing to choose |

A few notes:

- On a relay, only a button wired to input 0 counts. On a Shelly with several outputs, it runs the trigger for the first output's device.
- **Device Went Offline** does not run for a device with **Suppress Offline Alerts** ticked. Nor is that device shown in red while it is offline.
- **Several Devices Offline Together** runs once for the group. **Device Went Offline** still runs for each of them.
- **Device Came Back Online** runs once each time a device comes back. It runs only for a device **Device Went Offline** ran for since the plugin started, so it does not run as every device answers after a restart, nor for a device with **Suppress Offline Alerts** ticked.
- **Power Back Within Limit** runs once each time the power comes back down, so each **High Power Alert** has one to match it.
- To act on a fault the Shelly reports itself, such as running too hot, use Indigo's own **Device State Changed** trigger on the device's **Shelly Reports a Fault** state. See [Your devices](devices.md).
- The relay's **Last Switched By** state says what switched it, if your trigger's actions need to know.
- A relay that turns itself off on a timer counts as switched outside Indigo, even when Indigo switched it on. That includes the switch-off at the end of **On For Seconds** and of **Turn Off After**.
- **Switched Outside Indigo** also runs when the plugin finds a change on the first reading after a gap: the first after the plugin starts, or after the Shelly or the Mac has been away. The change may have happened at any time in that gap, such as a plug coming back on after a power cut, and the line in the plugin's own log says so.
- One change runs the trigger once, even when the live connection and a check both see it.

For example, if someone switches the garage lights on at the wall, **Switched Outside Indigo** could have Indigo switch them off again after half an hour.
