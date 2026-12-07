---
title: The plugin menu
nav_order: 13
---

# The plugin menu

These are under **Plugins → Shelly Direct**. The ones that talk to every Shelly run in the background and write their results to the Event Log, so Indigo stays usable while they work.

| Menu item | What it does |
|---|---|
| **Create Indigo Devices...** | Opens a dialog listing the Shellys the plugin has found on your network, with how many of each one's channels are not yet Indigo devices. Pick one Shelly or **All discovered Shellys**, tick the kinds of device you want, and click **Create Devices**. Only missing channels are created, with the same names and settings **Discover Shelly Devices** would give them, and nothing you already have is changed. **Refresh List** asks the Shellys again. **Scan Subnets** checks every address in **Discovery Subnets** without creating anything, which helps with a Shelly mDNS has not announced. |
| **Discover Shelly Devices** | Scans the ranges in **Discovery Subnets** and creates an Indigo device for each new Shelly it finds, in the **ShellyDirect** device folder. A Shelly that has moved to a new address has its devices updated (every channel of it) rather than a second one made. Only one scan runs at a time, and it stops when the plugin stops. If a Shelly it found could not be set up, the Event Log says why, once a scan. At the end it names any of your devices in that range that did not answer. See [Getting started](getting-started.md). |
| **Show mDNS Discovered Shellys** | Lists every Shelly announcing itself on your network, with its MAC address, its current address and the Indigo device it matches. A device whose stored address is out of date is marked as such. |
| **Accept Replaced Shellys** | For a Shelly you have swapped for a new one at the same address. Each device showing "wrong device at" in the log takes on the new Shelly, keeping its name, triggers and control pages. It will not do so if the new Shelly is not answering, or if the old one is still on the network at another address, or if another of your devices already is that Shelly, which usually means two Shellys have swapped addresses. The log names that other device. The device's energy figures for today and this month start again from the new Shelly, because its energy counter starts from a different total. Earlier days are kept. See [Troubleshooting](troubleshooting.md). |
| **Device Health Summary** | Writes a table of every device — its address, kind, whether it is online, whether Indigo's live connection to it is up (a dash for a device that never has one), its firmware version, and when it was last heard from. |
| **Check Firmware Versions** | Asks every Shelly to look for a stable firmware update now, and says for each whether one is waiting, none is, or the check failed. |
| **Update Firmware on All Devices** | Updates every Shelly in turn, skipping any that has **Hold Firmware** ticked on one of its devices. See [Firmware updates](firmware.md). |
| **Show BLU Devices on Gateways** | Lists every BLU device paired with each of your gateway Shellys, with the number to put in **BTHome Device ID** and what it reports. See [BLU buttons and sensors](blu-devices.md). |
| **Show Electricity Price on All Plugs** | Ticks **Show Electricity Price on LED Ring** on every plug that has an LED ring. See [The price light](price-light.md). |
| **Stop Showing Electricity Price on Plugs** | Unticks it on every plug and puts the rings back as they were. |
| **Reconfigure Webhooks (All Devices)** | Sets up the webhooks on every Shelly again, which helps after a change to your network. It says how many it did. |
| **Export Energy History to CSV** | Writes the last 30 days of energy use for each device to a spreadsheet file. See [Energy tracking](energy.md). |
| **Toggle Timestamps in Log (on/off)** | Every line the plugin writes to the log starts with the time to the thousandth of a second, which helps when lining events up. This turns that on or off. It stays as you leave it. |
| **Test Shelly Connection** | Writes the plugin's details to the Event Log, then checks the Indigo server address, the webhook listener, the discovery ranges, tries every mains Shelly, and ends with **Connection test PASSED** or a list of what is wrong. This is the one to run before asking for help. |
| **Show Plugin Info** | Writes the plugin's version, details of your Mac and Indigo, and a summary of the plugin's state — how many devices and how many online, how many live connections are up and which devices have none, and whether the webhook listener is running — to the Event Log. |
