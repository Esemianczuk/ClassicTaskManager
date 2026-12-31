# Classic Task Manager 0.1.0 measurements

On this Linux workstation the new monitor sampled faster and both interfaces used less CPU and memory. Matching every desktop interaction across all three operating systems remains unverified.

## Repeat run on the final build

Reference commit `177a996d4b6c53ffa276c14eb065367fefad52f1` ran alongside the release-build artifacts on Ubuntu 22.04 x86-64, with a Ryzen Threadripper 7970X, 64 logical CPUs, an RTX 4090 and four physical drives. Implementations within each comparison ran sequentially. The workstation's normal workloads continued.

| Measurement | Python | Native | Change |
| --- | ---: | ---: | ---: |
| Median sampler wall time | 172.41 ms | 61.63 ms | 64.3% lower |
| 95th percentile sampler wall time | 226.20 ms | 82.91 ms | 63.3% lower |
| Mean sampler CPU time | 176.43 ms | 138.63 ms | 21.4% lower |
| Desktop CPU time per 15 s | 2.675 s | 2.150 s | 19.6% lower |
| Desktop peak resident memory | 159.3 MiB | 85.5 MiB | 46.3% lower |
| Terminal CPU time per 20 s | 3.425 s | 2.825 s | 17.5% lower |
| Terminal peak resident memory | 48.5 MiB | 36.5 MiB | 24.7% lower |
| Terminal output per 20 s | 29,088 bytes | 34,286 bytes | 17.9% higher |

In the first run the sampler median went from 184.61 to 55.67 ms. Desktop CPU and peak memory dropped 30.0% and 31.8%. Terminal CPU and memory dropped 23.3% and 20.0%. Output traffic was nearly equal then. Refresh counts and live chart activity affect terminal bytes, which may matter on a slow SSH link. The [measurement file](linux.json) includes both runs, individual sample timings, coverage counts and unrounded round results. No process names, command lines, addresses or titles are included.

## What the numbers mean

- Each comparison used the order Python, native, native, Python. The interval was one second with two warm-up samples or seconds before measurement. Each sampler round collected 15 measured samples, giving 30 measurements per implementation in each run. The 95th percentile uses inclusive interpolation.
- Sampler wall time includes inventory, icons, grouping, sensors and ownership attribution. Rust timing includes serialization and copying through the C interface. JSON decoding and painting occur outside that timing. CPU time includes the monitor's worker threads and may exceed elapsed time. A 2.8× sampler speedup describes this measured operation. Both interfaces still honor the selected refresh interval.
- The final samples averaged 1,211 vs 1,203 processes on a changing system. Both found 37 verified windows, 382 services, 12 interfaces, 64 CPUs, four drives, 11 temperature readings and one GPU. Process-level values were sampled at different instants.
- The desktop comparison ran in private Xvfb and D-Bus sessions with Budgie, the same 823 × 603 window geometry, logical CPU graphs, 100% scale, no tray and no saved personal settings. The private session lacks a normal user service manager. The terminal ran in 125 × 44 UTF-8 pseudo-terminals on the logical CPU page. The final desktop and terminal runs used staged portable files.
- CPU figures use the application's own user and system time. Peak resident memory is the average of the two process high-water marks, including startup and shared mappings. External services and display-server work are excluded. These short, live runs describe this host. The original clients are Linux-specific, so no Mac or Windows speed comparison is claimed.

## Validation and gaps

| Host | Checks completed | What remains |
| --- | --- | --- |
| Linux | 117 original tests, 22 native core tests, 12 native terminal tests, 100 reference screens, ASCII and UTF-8 interaction suites. X11 application totals, stale identity rejection, minimize, restore and close. Disposable process trees, thread controls and a CUDA child with reported VRAM, suspend, resume and end. | Mixed-monitor moves, extended idle and load behavior, elevated controls and session-changing commands. |
| Windows 10 x64 | Nine native core tests. All nine terminal views. Twelve CPU kernel histories and two physical disks. Drive rates, operation counts and activity compared to Windows counters. Packaged Qt window ownership, stale identity rejection, minimize, restore and close in the SSH desktop. | SSH hid top-level windows. A normal signed-in Applications list, foreground switching, interactive console and physical monitor transitions still need testing. No open-file inventory. |
| Apple M3 | Four native core tests. Eight CPU kernel histories, 51 verified windows, device GPU utilization, unified memory and SSD throughput. Nine terminal views, ASCII and UTF-8 PTYs, strict ad hoc signature checks, launches from an extracted bundle. | Physical Retina display inspection, Accessibility actions, session control and per-process GPU attribution. No CPU affinity, thread list or disk active-time counter. |

Qt interaction tests ran at 100%, 125%, 150% and 200% on each OS with the offscreen platform plug-in. They exercised tab navigation, table and process behavior, delayed refresh while a popup is open, properties switching, sensor availability and graph rendering. The Windows native platform plug-in was also exercised in the noninteractive session. Reference terminal comparisons used the original synthetic fixtures, excluding running clock digits, with zero text or style differences across 474,640 cells. No tests were run against unrelated processes or active user services.

These results describe the native implementation before release packaging. The released binaries were rebuilt with local build paths removed and smoke-tested again. Windows binaries are unsigned and the Mac app has an ad hoc signature without notarization.

## Reproduce on Linux

Use a full Git clone containing the baseline commit. The comparison scripts load that commit from the local object database into a temporary folder and clean it up on exit. A source ZIP lacks this history.

Build the release workspace and desktop as described in the [native guide](../README.md). Run the following from the repository root using the original Python dependencies (PyQt5, psutil and dbus-python), a live X11 session, Xvfb, xdotool, wmctrl, dbus-run-session and budgie-wm. Set the paths to match the chosen build directories. All destructive tests use their own disposable children.

```sh
export CARGO_TARGET_DIR="$PWD/native/target"
bin="$CARGO_TARGET_DIR/release"
ui="$PWD/native/build/taskmgr"
/usr/bin/python3 -B native/tests/compare.py --seconds 15
bash native/tests/desktop.sh "$ui" 15
/usr/bin/python3 -B native/wintop/tests/benchmark_pty.py "$bin/wintop" --seconds 20
/usr/bin/python3 -B native/wintop/tests/layout_parity.py
/usr/bin/python3 -B native/wintop/tests/pty_parity.py "$bin/wintop"
/usr/bin/python3 -B native/tests/smoke.py "$bin/libctm_core.so" "$bin/wintop"
bash native/tests/desktop.sh "$ui" --window "$bin/libctm_core.so"
```

For the optional Linux GPU check, use `CTM_GPU_ACTION_TEST=1 /usr/bin/python3 -B native/tests/gpu.py "$bin/libctm_core.so"`. It creates an idle CUDA context and launches no kernels. For a noninteractive Windows SSH desktop, set `CTM_TEST_HIDDEN_DESKTOP=1` and pass the DLL and desktop executable to `native/tests/window.py`. This mode checks the test child's own window handle and skips the visible Applications list.
