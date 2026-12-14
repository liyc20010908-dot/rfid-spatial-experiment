# RFID Spatial Experiment — quick start

1. Extract the whole folder. Double-click `2-Demo-Spatial-Test.command` to try the program without a reader. Python with Tk is required. The first launch creates a local virtual environment.
2. Use **Language / 语言 / 言語** at the top to choose English, Chinese or Japanese. The selection is remembered. You can also run `python3 app.py --demo --language en`.
3. On page 1, set sampling duration, repeats, RSSI thresholds and the read-gap threshold. Pilot defaults are 10 s, 3 repeats, RSSI 10, static standard deviation limit 3 and read-gap threshold 0.5 s. These are starting values, not validated operating limits.
4. On page 2, the default grid is 3 columns × 5 rows (15 tags), with 30 cm horizontal and 20 cm vertical center spacing. Planes start at 150 cm, with 5 planes at 25 cm steps. Apply geometry before binding.
5. Viewed from the antenna: bind left to right, top to bottom — A1, B1, C1, A2, B2, C2… Keep tags fixed to their marked positions. In demo mode, use the simulated-tag button.
6. On page 5, save an antenna configuration with the enabled ports, positions, heights, yaw and pitch. Select it and confirm the physical installation before sampling.
7. On page 3, select a plane and tag angle, enter the measured perpendicular distance, confirm placement and repeat timed sampling. Change each tag's orientation about its own center. Move the whole board to the next plane; keep the same bindings.
8. On page 4, enter the current ambient temperature, acquire baselines, manually mark spray start and spray end, then observe. Spray manually. Tags without a valid baseline are marked separately and retain all raw readings. At least one valid baseline is required to start spraying.
9. On page 6, adjust vehicle speed manually. Mark the same vehicle reference point crossing the start and end lines. Average speed = zone length / timed duration. Repeat each target speed; invalid-speed passes are excluded from the valid pass rate but kept in raw data.
10. On page 7, open the offline HTML report. Its language selector works independently. Rotate/select points and export PNGs. Optional 2D interpolation is explicitly estimated, stays within a single plane's valid convex hull, and leaves missing cells blank.

Experiment names, notes, configuration names, EPCs and data fields are not translated. The language preference is separate from experiment data. After restoring an older experiment, update its HTML report to add the language selector.

Raw data are committed to `session.sqlite3` during acquisition. CSV/JSON exports and the HTML report are updated after each run. Back up the entire experiment folder after closing the program. Use **Restore Experiment** to continue completed progress; an interrupted physical run must be repeated.

OnChipRSSI is a raw code from 0 to 31, not dBm. No independent temperature reference is currently required; without one, temperature accuracy is not evaluated. The optional reference CSV is for curve comparison only (`time_s,temperature_c,node`, with spray start at time zero).

Real hardware: `1-Start-Spatial-Test.command` installs pyserial if needed. The reader protocol is inherited from the original program. Offline tests do not verify the reader, antenna ports, tags, vehicle or spraying hardware. The program does not control the vehicle or pump.
