# Power-loss recovery and the falling bed (or gantry)

## The problem

When the power goes, the stepper motors stop holding. What happens next depends on the machine:

| Machine | What moves | Danger |
|---|---|---|
| CoreXY with a moving bed (Voron Trident, V0, RatRig V-Core, VZBot, most enclosed CoreXY) | The heavy bed slides **down** on its lead screws | The gap to the print grows. If the old height is trusted, the resumed print starts in mid-air |
| Flying gantry (Voron 2.4) | The gantry can sink **down** onto the print | Nozzle rests on the part; homing Z on the print would crash |
| Bed slinger / i3 (Prusa, Ender) | The X gantry can sink on its Z screws | Same as above, usually small |
| Delta | Carriages can slide down the towers | Effector drops onto the print |

How far it moves depends on the screw lead and the weight. Single-start T8×2 screws (2 mm lead) hold on their own. The common 4-start T8×8 screws (8 mm lead) backdrive easily, and a 300 mm bed with a heater, a magnet and a steel sheet will slide down them.

## What Fused OS does (software)

Set this in **Fused OS → Recovery → Z after a power cut**, or with `FUSED_PLR_SET Z_RECOVER=...`. The setting is saved, so it survives the restart that a power cut causes.

* **Automatic (default).** If the printer has a probe (BLTouch, Klicky/Euclid, TAP, Beacon, Cartographer or an eddy probe), the resume works like this:
  1. Heat the bed.
  2. Lift and home X/Y.
  3. Probe at the point on the bed that is **farthest from every printed part**. The part outlines are saved during the print from `exclude_object`. Both the nozzle and the probe stay at least *Keep away* mm (default 25) from any part.
  4. Set the true Z from the probe offset plus the bed-mesh height at that spot.
  5. Report how far Z had moved and continue.

  Without a probe, it uses the Z endstop if you said it is off the print. Otherwise it trusts the saved height and warns you.
* **Probe beside the print.** The probe method above. If no clear spot exists, the resume stops before anything prints.
* **Home on the Z endstop.** For machines whose Z switch is not under the print, such as the Voron 2.4 pin behind the bed.
* **Trust the saved height.** For machines whose Z cannot move unpowered (see the hardware below).

The slicer must have **Label objects** turned on (Orca/Prusa/SuperSlicer: Others → Label objects; Cura: enabled by default with Klipper firmware). `fused.cfg` enables `[exclude_object]` for you. For files without outlines you can set a fixed probe spot (`PROBE_XY=x,y`), for example a back corner.

### Optional: a power-sense input + UPS (the best result)

With a small DC UPS or a buffer capacitor bank, and a wire that tells the board the mains is gone, the printer never loses its position:

1. The mains drops and the `[gcode_button fused_power]` input releases.
2. `_FUSED_POWER_LOST` runs: **PAUSE** (motors keep holding, so nothing drops), heaters off to save the battery, part fan off, and the Z brake is engaged if you have one.
3. The mains returns and `_FUSED_POWER_BACK` runs: the printer reheats, waits, and **RESUME**s exactly where it stopped. Nothing re-homes and nothing is re-printed.
4. If the UPS runs out first, the normal layer recovery above is used.

Signal sources: the PSU's *power-good* (PG) pin, an opto-isolated 230 V/110 V AC-detect module, or the UPS's "on battery" output. Uncomment the template at the bottom of `fused_plr.cfg` and set the pin.

## Hardware that stops the drop (recommended for heavy beds)

Choose one; they are listed from cheapest to most robust.

1. **2 mm-lead Z screws (T8×2, single start).** These don't backdrive under normal bed weight. They are cheap and need no wiring; Z gets slower but finer. Afterwards set `rotation_distance: 2` on the Z steppers.
2. **24 V fail-safe (power-off) brake on the Z motor.** Use a NEMA17 with an integrated electromagnetic brake, or a separate brake on one Z motor (with a belt-synced Z, one brake holds all screws). Wire the brake straight to the 24 V supply: it **releases while powered and locks the instant power is lost**, so no firmware is needed. If you want Klipper to control it, connect it through a MOSFET output, declare it as `[output_pin z_brake]` and set `FUSED_PLR_SET Z_BRAKE_PIN=z_brake`. Fused OS then releases it before any Z move on resume and engages it on a power cut.
3. **Worm-gear Z drive.** A worm drive is self-locking and never backdrives. It is common on large industrial machines.
4. **Counter-balance** (gas springs or constant-force springs that carry the bed weight). This reduces the drift but does not lock.
5. **DC UPS / supercapacitor buffer + power-sense** (above). This keeps everything powered long enough to pause and hold, and works on any machine.

Keep motors enabled while idle on heavy-bed machines (raise `[idle_timeout] timeout`, or don't `M84` at the end of prints). An idle timeout also drops the bed.

## Checklist after a power cut

1. Power returns, Klipper starts, and Fused OS shows **Interrupted print found**.
2. Open Recovery, check the layer and Z, and tap **Heat and resume** (in the app: Resume).
3. The console reports *"Z had moved X mm while the power was off – corrected"* or *"Z checked, it had not moved"*.
4. Watch the first layer back. If the height is off, cancel, then resume again with *Z adjust*.
