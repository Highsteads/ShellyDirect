---
title: Your devices
nav_order: 3
---

# Your devices

Each Shelly you add becomes one Indigo device, or one for each output on a Shelly with several. This page says which kind to choose for each Shelly and what each one shows.

Every device also has a **Device Online** state, which is true while the Shelly is answering and false once it has stopped.

A device whose Shelly has stopped answering is also shown in red in Indigo's device list, with the word `unreachable` in place of its usual state. A device whose address is being answered by a different Shelly is shown in red with the words `wrong device`. Both go by themselves when the device is itself again. This is Indigo's own error state, not a state of the plugin's, so there is nothing new to put in a trigger: use **Device Online**, or the **Device Went Offline** trigger, as before. A device with **Suppress Offline Alerts** ticked is not shown in red when it goes offline, and a BLU button or remote never is, because it sleeps between presses.

A relay, blind, dimmer, RGBW or energy meter also has a **Shelly Reports a Fault** state (state name `deviceErrors`). It holds any fault the Shelly itself reports, in plain words, such as "too hot" or "over its power limit and voltage too high", and is blank when there is none. It changes only when the fault does, from the plugin's regular check of the Shelly, and the Event Log has one warning when a fault appears and one line when it clears. A trigger of Indigo's own type **Device State Changed** can watch it.

## Live Connection to Indigo

Every mains Shelly device — relays and plugs, the Uni, covers, dimmers, the RGBW, the i4, energy meters and power meters — has a **Live Connection to Indigo** state, called `liveConnection` in scripts. It is true while the plugin's [live connection](live-connection.md) to that Shelly is up, and false when it is not. In the device's state list it reads **connected** or **not connected**.

| The device is | Live Connection to Indigo |
|---|---|
| A mains Shelly with the connection up | True |
| A mains Shelly that is off the network, or whose connection has dropped | False, until the plugin has reconnected |
| One output of a Shelly with several | The same as its other outputs: they share one connection |
| Disabled in Indigo | False. A device that was already disabled when you updated to 4.5.0 gains the state the first time you enable it |
| Any mains Shelly while **Live Connection to Each Shelly** is unticked | False, because the plugin does not use the connection then |
| A Shelly whose password is not set in Indigo, or was refused | False. The Event Log says so once, and the connection is tried again when the password is changed, or after an hour |
| An H&T, Smoke or Flood sensor | Does not have the state. Battery sensors sleep and never hold a connection |
| A BLU button or BLU sensor | Does not have the state. It reaches Indigo through another Shelly, and that Shelly's own device shows the connection |

The state follows the connection within about ten seconds. A connection that drops and comes straight back is not recorded. It is set false when the plugin stops or is disabled, and starts false each time the plugin starts, so a device never says connected while the plugin is not running. The one exception is a plugin that Indigo had to force to quit: the state then keeps its last value until the plugin next starts.

**Device Online** and **Live Connection to Indigo** are different things. A Shelly can be online, answering the plugin's checks, with no live connection. It is then read every 30 seconds or so instead of reporting each change as it happens.

## Which kind for which Shelly

Discovery picks the kind for you. This table is for adding a Shelly by hand, or for checking what discovery chose.

| In Indigo | Your Shelly |
|---|---|
| **Shelly Relay** | Plus Plug UK, S, IT or US, Plug S Gen 3, Outdoor Plug S Gen 3, Plus 1 and 1PM (and the Mini versions), Pro 1 and 1PM, the 1, 1PM and 1L Gen 3 and Gen 4, the 1 Mini and 1PM Mini Gen 3 and Gen 4 |
| **Shelly Relay**, one per output | Plus 2PM, Pro 2 and 2PM, 2PM and 2L Gen 3 and Gen 4 (two outputs), Pro 3 (three), Pro 4PM and Power Strip Gen 4 (four) |
| **Shelly Cover / Roller** | Any two-output Shelly set up in the Shelly app to drive a blind, shutter or gate |
| **Shelly Dimmer** | Plus 0-10V Dimmer, Plus Wall Dimmer, Dimmer Gen 3 and Gen 4, Dimmer 0/1-10V PM Gen 3 and Gen 4, and the Pro Dimmer 1PM and 2PM (one device per output) |
| **Shelly RGBW** | Plus RGBW PM |
| **Shelly Energy Meter** | Pro EM and EM Gen 3 (one device per clamp), Pro 3EM, Pro 3EM-400 and 3EM Gen 3 |
| **Shelly Power Meter** | Plus PM Mini, PM Mini Gen 3, Plug PM Gen 3 (built from the documents, not yet proven) |
| **Shelly Plus Uni** | Plus Uni |
| **Shelly Plus i4** | Plus i4, Plus i4 DC, i4 Gen 3 |
| **Shelly H&T Sensor** | Plus H&T, H&T Gen 3 |
| **Shelly Smoke Detector** | Plus Smoke |
| **Shelly Flood Sensor** | Flood Gen 4 |
| **Shelly BLU Button** | Shelly BLU Button |
| **Shelly BLU RC Button 4** | Shelly BLU RC Button 4 |
| **Shelly BLU Sensor (via BTHome gateway)** | Shelly BLU H&T, Door/Window, Motion, Distance and other BLU sensors |

A newer model that is not in the list still works. Discovery asks the Shelly what it has — switches, lights, a cover, meters or inputs — and creates the matching kind of device.

The plugin talks to the energy meters, the RGBW and the three battery sensors the way Shelly's own documentation describes, but I do not have any of them here to test against.

The **Shelly Power Meter** is built from the documents and not yet proven on a real one. When you create one, the Event Log says so once and asks you to report on the plugin's GitHub page whether it works.

## Shelly Relay

For a plug or relay that switches something on and off. You control it with Indigo's usual **Turn On**, **Turn Off** and **Toggle**, from the device list, a control page, a schedule, a trigger or an action group.

| Shown as | What it means |
|---|---|
| **On / Off** | Whether the output is on or off right now. |
| **Power (W)** | The power the load is drawing, in watts. |
| **Voltage (V)** | The mains voltage at the plug. |
| **Current (A)** | The current the load is drawing, in amps. |
| **Energy Today (kWh)** | Energy used since midnight. The [Energy tracking](energy.md) page explains how it is counted. |
| **Energy This Month (kWh)** | Energy used since the first of the month. |
| **Energy Today Date** | The day **Energy Today (kWh)** belongs to, such as 2026-12-07, in the Mac's own time zone. It changes once a day. While a plug is offline its energy figure is kept and so is this date, so a date that is not today shows the figure is an old one. |
| **Device Temperature (C)** | How warm the Shelly itself is. |
| **Add-on Probe Temperature (C)** | The reading from a temperature probe on a Shelly Plus Add-on, if you have ticked **Has Temperature Add-on**. |
| **Last Switched By** | Who or what switched it last — see below. |
| **TimerDuration**, **TimerStartedAt**, **TimerType** (state names `timerDuration`, `timerStartedAt`, `timerType`) | Only on an output that has run a timer. The plugin adds them the first time the Shelly reports a running timer, such as **Turn Off After** or **On For Seconds**. While the timer runs they hold its length, when it started and its kind. When the timer ends, the next report of the output clears them to 0, 0 and blank. A device that has never run a timer does not have them. |

The power, voltage, current, energy and temperature readings only appear when **Has Power Monitoring (PM)** is ticked, which it should be for any Shelly that measures power.

**Last Switched By** shows one of: **Indigo**, **the button on the device**, **the switch wired to the device**, **the Shelly app**, **the device's own timer**, **the device starting up** (after a power cut), **a script on the device**, **a schedule on the device**, **a safety limit on the device**, or **another app on the network** (anything else that sent it a command). If the Shelly ever reports something the plugin does not know, it is shown in quotes, as the Shelly gave it. It only changes when the output actually switches.

### Inputs on Gen 4 relays and dimmers

A Gen 4 Shelly relay or dimmer also has an **input0** state, and **input1** and so on if it has more inputs. It is on while the switch or button wired to that input is closed. On a Shelly with two outputs, each output's device shows its own input. A dimmer shows all of its inputs.

- If the input is set as a **switch** in the Shelly's settings, the Shelly reports it. The state changes straight away over the plugin's live connection, or at the next poll if the live connection is off.
- If the input is set as a **button**, the Shelly does not report whether it is being held. The plugin then reads it over **Modbus**, if you have switched Modbus on in the Shelly's own web page (**Settings → Modbus**). The plugin only reads over Modbus: it never switches Modbus on and never changes anything on the Shelly. Without Modbus, the state follows the button being pressed and released while the plugin's live connection is on.
- An input the plugin cannot read stays blank rather than showing off.
- **inputReadVia** says how the input was read: **Shelly**, **Modbus** or **button presses**.

Before it uses a Modbus reading, the plugin checks that the Shelly answering is the one it expects, by its MAC address. If it is a different Shelly, the plugin says so once in the Event Log and does not use the reading. Gen 2 and Gen 3 Shellys cannot report their inputs over Modbus, so they do not get these states.

## Shelly Cover / Roller

For a blind, shutter or gate driven by a two-output Shelly in cover mode. **Turn On** opens it, **Turn Off** closes it and **Toggle** does whichever is the opposite of now. The [Actions and triggers](actions-and-triggers.md) page lists the actions for stopping it, sending it to a position and tilting the slats.

Its **Channel** setting is 0 for a Shelly that drives one cover. For a Shelly that drives two, make one device for each and set the second to 1.

| Shown as | What it means |
|---|---|
| **On / Off** | On while it is open or opening. |
| **Cover State** | What the Shelly says it is doing, such as open, closed, opening, closing or stopped. |
| **Current Position (0-100)** | How far open it is — 0 is fully closed, 100 fully open. |
| **Target Position (0-100)** | Where it is heading. |
| **Tilt Current Position (0-100)** | The slat angle on a venetian blind. |
| **Tilt Target Position (0-100)** | The last slat angle you asked for. |
| **Obstruction Detected** | True if the Shelly stopped the motor because something was in the way. |

## Shelly Dimmer

A dimmable light. It answers Indigo's usual on, off, brightness, brighten and dim commands.

| Shown as | What it means |
|---|---|
| **On / Off and brightness** | Whether the light is on, and how bright, from 0 to 100. |
| **Power (W)** | The power the light is drawing, if **Has Power Monitoring (PM)** is ticked. |

## Shelly RGBW

A colour light strip or lamp on a Plus RGBW PM. It answers the same commands as a dimmer, and the **Set RGBW Color** action sets its colour.

| Shown as | What it means |
|---|---|
| **On / Off and brightness** | Whether it is on, and how bright. |
| **Red, Green, Blue, White (0-255)** | The level of each colour. |
| **Color Mode** | How the Shelly is set up to drive the lights. |
| **Power (W)** | The power it is drawing. |

## Shelly Energy Meter

A meter that clamps round a cable. It measures, it does not switch. The device list shows the total power it is measuring, in watts.

Its **Channel** setting is 0 for a 3-phase meter and for the first clamp. A Pro EM or EM Gen 3 with two clamps needs one device for each, with the second set to 1. Discovery sets it for you.

| Shown as | What it means |
|---|---|
| **Sensor value** | The total power, in watts — all three phases added together on a 3-phase meter, or the one clamp on a single-phase meter. A trigger can watch it. |
| **Voltage Phase A, B, C (V)** | The voltage on each phase. |
| **Current Phase A, B, C (A)** | The current on each phase. |
| **Active Power Phase A, B, C (W)** | The power on each phase. |
| **Energy Today (kWh)** and **Energy This Month (kWh)** | Energy since midnight and since the first of the month. |
| **Energy Today Date** | The day **Energy Today (kWh)** belongs to. It is kept, with the figure, while the meter is offline, as on a relay. |

Tick **3-Phase Meter** for a Pro 3EM or 3EM Gen 3, and all three phases are shown on one device. On a single-phase meter such as the Pro EM, each clamp is its own device and its readings are in the Phase A states.

## Shelly Power Meter

From 4.8.0. A small meter with no relay, such as the Plus PM Mini, the PM Mini Gen 3 or the Plug PM Gen 3, which measures what goes through it and cannot switch it. The device list shows the power in watts. Built from Shelly's documents and a recorded PM Mini Gen 3 reply, not yet proven on a real one.

| Shown as | What it means |
|---|---|
| **Sensor value** | The power, in watts. A trigger can watch it. |
| **Voltage (V)** and **Current (A)** | The mains voltage and the current through the meter. |
| **Apparent Power (VA)** and **Power Factor** | Shown only if the Shelly reports them. Not every model does. |
| **Mains Frequency (Hz)** | The mains frequency. It moves on nearly every reading, so the plugin keeps it out of SQL Logger's history. |
| **Energy Today (kWh)**, **Energy This Month (kWh)** and **Energy Today Date** | As on a relay, from the Shelly's own energy count. |
| **Energy Returned, Lifetime (kWh)** | Energy that has gone back the other way through the meter, such as from solar panels, since the Shelly was new. |
| **Meter Alarm Limits Passed** | Any alarm limit you set on the Shelly itself that a reading has passed, in words, such as "power above its alarm level". Blank when none. |
| **Shelly Reports a Fault** | The Shelly's own faults, such as "voltage beyond what it can measure". Blank when none. |

## Shelly Plus Uni

The Uni has one output, two inputs and two voltage inputs. The output answers **Turn On**, **Turn Off** and **Toggle**.

| Shown as | What it means |
|---|---|
| **On / Off** | Whether the output is on. |
| **Digital Input 0** and **Digital Input 1** | Whether each input is on. |
| **Analog Input 0 (V)** and **Analog Input 1 (V)** | The voltage on each voltage input. |

A button wired to either input can run a trigger — see [Actions and triggers](actions-and-triggers.md).

## Shelly Plus i4

The i4 has four inputs for switches or buttons, and no outputs.

| Shown as | What it means |
|---|---|
| **On / Off** | Whether the first input, input 0, is on. This is what the device list shows. |
| **Input 1 State**, **Input 2 State**, **Input 3 State** | Whether each of the other three inputs is on. |

A press on any of the four runs the **Button Input Pressed** trigger.

## Shelly H&T Sensor

A battery temperature and humidity sensor. It sleeps between readings and sends each change to Indigo when it wakes, so the plugin never asks it anything. The device list shows the temperature.

| Shown as | What it means |
|---|---|
| **Temperature (C)** | The temperature it last sent. |
| **Humidity (%)** | The humidity it last sent. |
| **Battery (%)** | How much charge is left, sent along with every reading. |

## Shelly Smoke Detector and Shelly Flood Sensor

Battery sensors that tell Indigo when the alarm starts and when it stops. When smoke or water is detected, the Event Log says so.

| Shown as | What it means |
|---|---|
| **On / Off** | On while the alarm is going off, off once it has stopped. This is what the device list shows, and a trigger can watch it. |
| **Battery (%)** | How much charge is left, sent along with every alarm and all-clear. |

If you tick **Mirror States to Variables**, a variable in the **ShellyDirect** folder holds the alarm as True or False as well.

Shelly's flood sensors have no thermometer, so the Flood Sensor has no temperature reading.

## Battery sensors and Device Online

The H&T, Smoke and Flood only speak when something changes, so they are not marked offline, or shown in red as `unreachable`, until nothing has been heard from them for 12 hours. You can change that in the plugin's **Battery Sensor Stale Threshold** setting. A sensor you have just added reads offline, and so shows `unreachable`, until its first message arrives.

Their battery level arrives with each message, so on a Smoke or Flood that has never gone off it stays blank until the first alarm or all-clear. If you set a sensor up before version 4.3.0, press its button to wake it and choose **Plugins → Shelly Direct → Reconfigure Webhooks (All Devices)**, so it starts sending its battery level.

## Shelly BLU buttons and sensors

These have their own page: [BLU buttons and sensors](blu-devices.md).

## Extra readings

Each Shelly reports more than the states above — its Wi-Fi signal, which access point it is connected to, how long since it last restarted, whether a newer firmware is waiting (see [Firmware updates](firmware.md)), and so on. The plugin adds these to the device as extra states the first time it sees them, so they are there for triggers and control pages without a plugin update. The **Detail Sweep** setting on each device says how often the slower ones are read.

Three of these extra states are easy to misread. They describe links the **Shelly** makes outwards by itself, and say nothing about Indigo's connection to it:

| State | What it means |
|---|---|
| `wsConnected` | The Shelly is connected to a websocket server you have told it to call, in its own **Outbound websocket** setting. This is false on almost every Shelly, because few people set one. It is **not** the plugin's live connection: Indigo calls the Shelly, and a Shelly does not report connections made to it. |
| `cloudConnected` | The Shelly is connected to Shelly's cloud. False if you have switched the cloud off on the Shelly. |
| `mqttConnected` | The Shelly is connected to an MQTT broker you have set on it. |

To know whether Indigo is connected to a Shelly, use **Live Connection to Indigo**, above.

## Copying readings into variables

Tick **Mirror States to Variables** on a device, and the plugin writes its main readings — on or off, power, energy today, brightness, temperature and so on — into Indigo variables in a folder called **ShellyDirect**. Each variable is named after the device, such as `shelly_kitchen_plug_watts`.
