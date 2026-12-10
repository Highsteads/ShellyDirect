---
title: Energy tracking
nav_order: 6
---

# Energy tracking

A Shelly Relay with **Has Power Monitoring (PM)** ticked, and every Shelly Energy Meter and Power Meter, shows how much energy has passed through it today and this month.

## How it is counted

Each Shelly keeps a running total of all the energy it has ever measured. At midnight the plugin notes that total, sets **Energy Today** to 0 straight away, and from then on shows how far the total has gone up since. **Energy This Month** works the same way from the first of the month. Energy Today never steps back during the day: a reading a few watt-hours behind the last one is an older reading arriving late, and the figure stays where it was.

The plugin takes care of the awkward cases:

- **A power cut can set a Shelly's total back to zero.** When the total goes down, the plugin waits for a second reading before it believes it, because a single low reading is more often a glitch than a real reset. Meanwhile it keeps the last good figures.
- **When the second reading is low too, the figures carry on.** The plugin starts counting from the Shelly's new total and adds what Energy Today and Energy This Month had already reached, so neither goes back to 0. The Event Log says once that the counter has started again and gives the two figures it carries on from. What the day carried over is part of that day's figure in the history, and is dropped at midnight. What the month carried over is dropped on the first of the next month. The little the Shelly measured between its reset and that second reading is not counted. Built, not yet proven on a real counter reset: nobody has cleared a real Shelly's counter to try it, so the sums are tested and the Shelly's own behaviour is not.
- **If the old total comes back in one reading**, that day or the next, the plugin decides the reset was a glitch after all, puts the old starting totals back, takes away what it had carried over so nothing is counted twice, and says so in the Event Log. If midnight came in between, the day before goes into the history with its own figure and Energy Today starts from the reading that came back, as for a plug that was away over midnight.
- **A new counter that climbs past the old figure is left alone.** The plugin tells the two apart by how fast the total got there. A glitch comes back in one reading, with far more than the device could have used since the reading before. A new counter gets there no faster than the device can draw power. The plugin allows 10 kW for a plug or relay and 300 kW for an energy meter, and never takes the time between two readings as less than two minutes. When a new counter passes the old figure nothing is changed and nothing is logged, and the plugin stops looking. It stops looking in any case after the day following the reset. Built, not yet proven on a real counter reset, like the rest of this.
- **What can still go wrong after a reset or a glitch.** If no readings reach the plugin for a while after a glitch (the Shelly out of reach, or the plugin stopped) and the old total is small enough to have been used in that gap, the total coming back is taken for a new counter and is added to Energy Today and Energy This Month. For a plug or relay that takes a gap of six minutes for each kWh of its lifetime total, and for an energy meter twelve seconds. With readings arriving as normal it can only happen when the low readings were within about a third of a kWh of the total that came back, or about 10 kWh for an energy meter (25 kWh while its live link is quiet). For a glitch that reads nought, which is the usual kind, that means a Shelly that has measured less than that in its whole life. The other way round, a real reset on an energy meter that measures more than 300 kW would be taken for a glitch.
- **While it waits after midnight**, a low reading shows only today's figure, never yesterday's. If the plug has not yet given a good reading today, Energy Today keeps what it showed until it does.
- **A reading that arrives without its total**, or with a total that makes no sense (below zero, or not a number at all), keeps the last good figures rather than counting it as zero.
- **A new device whose very first reading is 0** waits for a second reading before it starts counting, so a Shelly that reports 0 once by mistake cannot make its whole lifetime total show as today's energy.
- **If a Shelly's counter is cleared after midnight and before the plugin has read it that day**, yesterday's figure is not carried into today. Energy Today starts from 0 and Energy This Month carries on.
- **A Shelly that is away at midnight**, such as a plug switched off at the wall, keeps its old figures until it answers again. The plugin then starts the new day from that reading, and adds the time it missed to the history as one day. If it was away for more than two days, that energy is left out of the history, rather than written down as one very large day. The same rule applies when the plugin itself was stopped over midnight for more than two days, and the Event Log names the devices once.
- **If the Mac's clock goes back past midnight**, the plugin does not start a new day. It says so once in the Event Log and carries on with the day it had until the clock catches up.
- **If the Mac's clock was set wrong, days or months ahead,** and the plugin took a reading meanwhile, the date it noted is more than a day after the real one when the clock comes right. The plugin does not wait for that date. It says so once in the Event Log, and today's figure counts afresh from the next reading, with nothing added to the history for the days in between.

## Where the figures are kept

The plugin keeps each device's starting totals and history in `energy_data.json`, in the plugin's folder under Indigo's **Preferences/Plugins**. It saves the file at midnight, when it stops, and within five minutes of any starting total changing, so a crash loses minutes at most. If the file holds something that is not energy figures when the plugin starts, the Event Log says so, the old file is kept beside the new one under a name such as `energy_data.json.corrupt-2026-12-07`, the new one takes its permissions, and the figures count afresh from the next reading. If the file cannot be opened at all (its permissions, say), or the plugin cannot move a bad file out of the way, the plugin leaves it untouched, says so, and saves nothing until it is restarted.

## Thirty days of history

The plugin keeps one figure a day for each device for the last 30 days. **Plugins → Shelly Direct → Export Energy History to CSV** writes them to a spreadsheet file with three columns, **Date**, **Device** and **kWh**. The file goes in the **Documents/Indigo/ShellyDirect** folder in the home folder of the Mac user that runs Indigo, named after today's date, such as `energy_history_2026-09-27.csv`. The Event Log says where it went and how many rows it wrote. A row the plugin cannot read, which can only come from a hand-edited energy file, is left out, and the Event Log says how many.

## High Power Alert

A Shelly Relay can warn you when its load draws more than you expect — a heater left on, or an appliance with a fault.

1. Double-click the relay in Indigo, tick **High Power Alert**, and set **Alert Threshold (W)**. It is 2000 watts to start with.
2. Create a trigger of type **Shelly Direct → High Power Alert**, choose the relay or **Any Device**, and add whatever you want to happen.

When the power goes above the threshold, the Event Log has a warning and the trigger runs, once. When the power drops back to the threshold or below, the log notes it, and the next rise runs the trigger again.

## Keeping SQL Logger's history small

If you use SQL Logger to keep a history of your devices, the plugin asks it to skip three readings that change on nearly every check and that nobody charts: the Shelly's running on-time counter, how long since it last restarted, and its Wi-Fi signal. It adds them to each device's SQL Logger skip list and keeps anything you have put there yourself. Power, voltage, current, energy and temperature are logged as normal.

On the live connection, power and energy are written at most every 30 seconds, so SQL Logger gets no more rows than it did when the plugin only checked every 30 seconds.
