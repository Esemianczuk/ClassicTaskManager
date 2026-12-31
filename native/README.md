# Classic Task Manager and wintop · Native preview

Run the desktop with `taskmgr --logical` for a graph per CPU. Run `wintop --logical` for the matching terminal view. Both read the same Rust monitor. Qt 6 Widgets draws the desktop in C++ and Ratatui draws the terminal. Neither executable starts a Python interpreter.

The reference applications at the repository root are still the installed release. This branch keeps their source, tests and installers intact. See the [comparison and release criteria](benchmarks/README.md) before promoting the native clients.

## Try a local build

Extract the package into a folder where you can run executables. Keep all the libraries and plug-ins in their original positions. The Linux archive includes the Qt XCB plug-in and needs X11 or XWayland, the usual XCB system libraries and a suitable font. The desktop uses Tahoma when present and falls back to installed sans-serif fonts. No proprietary fonts are bundled.

| System | Desktop | Terminal |
| --- | --- | --- |
| Linux x86-64 | `./taskmgr --isolated --logical` | `./wintop --logical` |
| Windows x64 | `.\ClassicTaskManager.exe --isolated --logical` | `.\wintop.exe --logical` |
| Apple Silicon | Open **Classic Task Manager.app** | `./wintop --logical` |

The Mac build targets macOS 14.4 or later. It is ad hoc signed for testing and has no Apple notarization. Windows binaries are unsigned. The packages are for private evaluation.

The desktop saves its own preferences. Add `--isolated` to use temporary preferences, skip tray integration and allow parallel instances. Process, window and service commands remain real in this mode. Run as a regular user. On Linux the optional, single-request `ctm-control` helper is inactive in the extracted directory. Qt can request authorization through polkit if an administrator places it under `/usr/local/libexec/classic-task-manager/` or `/usr/libexec/classic-task-manager/` with the file and all parent directories root-owned, free of symlinks and writable only by the owner. The monitor itself never needs to be installed setuid.

## Everyday controls

- **Applications** groups verified window owners and their workers. Click CPU, memory, GPU or GPU memory to sort. Hover for coverage and grouping details. Double-click to activate a window.
- **Processes** supports text, PID, parent and user filters, tree inspection, properties, priority and process controls. Tree termination includes new children found during the final check. Verify the preview before confirming. GPU actions affect the whole process.
- **Performance** offers combined and per-logical-CPU histories on right-click, a kernel trace, clock information and color-coded temperatures. Double-click a graph to toggle compact mode. Graphs preserve fractional samples and leave gaps when counters disappear.
- **Networking** opens on Applications. Use Adapters for interface totals. Application rates use available TCP byte deltas. UDP counts and missing ownership are handled separately. Listener counts do not imply throughput.
- **GPU** uses NVIDIA NVML on Linux and Windows. Driver support determines per-process readings. Apple Silicon shows reported device utilization and allocated unified memory. Per-core GPU activity is omitted. A memory graph scale on Apple Silicon is a display range.
- **Drives** shows physical-device throughput, IOPS and supported timing measurements. Linux also exposes system I/O pressure. Sensor values are shown only when available. A temperature is attributed to a drive only with a device match.
- **Services** and **Users** follow the operating system's control and permission model. The app verifies process start identity before dispatching control requests. A rejected action may mean the selected process or owner changed.

In wintop press **?** for keys, **1–8** for tabs, **F9** for actions, **F6** to sort, **c** to switch CPU history mode, **h** for temperatures and **n** in Networking to switch between Applications and Adapters. Use **q** to exit. For plain text use `wintop --tab drives --once --ascii --width 120 --height 36`. Review any output before sharing it. It may contain local paths, process names, titles or network addresses.

## What varies by operating system

| Area | Linux | Windows | macOS |
| --- | --- | --- | --- |
| Desktop ownership | X11 EWMH with XRes. Native Wayland windows are outside this view. | Top-level windows in the current desktop session | Core Graphics inventory. Accessibility permission is needed for window control. |
| Processes | pidfd controls, per-thread nice and affinity, files and threads | Native handles, priority classes, affinity and threads. No open-file inventory. | Process controls, nice levels and files. No CPU affinity or thread detail list. |
| Services and users | systemd and logind via D-Bus | Service Control Manager and WTS. User switching remains with Windows. | User launchd jobs and login inventory. Session actions remain with macOS. |
| Network | Kernel socket diagnostics, TCP counters and verified owners | IP Helper ownership. Rates require available IPv4 TCP EStats. The monitor never enables counters. | nettop TCP counters and socket inventory |
| Drives | Kernel block statistics, pressure, hwmon and fresh cached SMART values | PhysicalDisk counters and supported storage properties | IORegistry throughput, IOPS and latency. No fabricated active-time percentage. |
| Clocks and sensors | Per-CPU clocks, hwmon, thermal zones and NVML | Reported frequencies and available readings | Reported frequencies, labeled sensors and Apple GPU counters |

The classic title bar, controls, icon and graph grid use Qt logical coordinates. Text uses font rendering at the target resolution. Trace vertices retain subpixel values. The desktop accepts fractional scale factors, includes a Windows per-monitor DPI manifest and uses a high-resolution Mac app bundle. The terminal inherits its font and rasterization from the terminal emulator.

## Build

Use a current stable Rust toolchain with Cargo, CMake 3.21 or later, C++17, Ninja and the Qt 6 development SDK with Widgets, Network, Concurrent and Test. Release builds were tested with Qt 6.8.3 on Linux and Windows. Use a toolchain matching your Qt SDK. The commands below run from this directory, with a local target directory. On a no-exec mount place both build directories on an executable filesystem.

```sh
export CARGO_TARGET_DIR="$PWD/target"
cargo build --release --locked --workspace
cmake -S desktop -B build -G Ninja -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_PREFIX_PATH="$QT_PREFIX" -DCTM_CORE_DIR="$CARGO_TARGET_DIR/release" \
  -DCTM_DESKTOP_TESTS=ON
cmake --build build
cargo test --release --locked --workspace
ctest --test-dir build --output-on-failure
```

For Linux, `bash packaging/linux.sh build "$CARGO_TARGET_DIR/release" "$QT_PREFIX" /path/to/new-folder` stages a portable directory with the Qt 6.8.3 gcc_64 SDK, patchelf and Debian license files. Copy in the matching ICU license. Generate the Cargo license inventory with `python3 packaging/notices.py /path/to/new-folder/licenses/Rust-licenses.txt` after fetching the locked dependencies. For a development build use `build/taskmgr` and `target/release/wintop`.

On macOS set `CMAKE_OSX_DEPLOYMENT_TARGET` to match the SDK when configuring CMake. Run `bash desktop/package-macos.sh build "$CARGO_TARGET_DIR/release" "$QT_PREFIX" /path/to/preview.zip` on the Mac. This uses macdeployqt, iconutil, install_name_tool and ad hoc codesigning.

On Windows use PowerShell with Rust, Ninja and Qt on PATH. Match the Qt MinGW distribution to the Rust GNU target or use the corresponding MSVC tools. The tested Windows package used MinGW. Use windeployqt beside the built executable or stage the MinGW package with `packaging/windows.sh` on a POSIX cross-build host. The optional CMake target `ctm_windows_icon` regenerates the Explorer icon from the same drawing as the caption.

```powershell
cargo build --release --locked --workspace
cmake -S desktop -B build -G Ninja -DCMAKE_BUILD_TYPE=Release "-DCMAKE_PREFIX_PATH=$env:QT_PREFIX" "-DCTM_CORE_DIR=$PWD/target/release" -DCTM_DESKTOP_TESTS=ON
cmake --build build
windeployqt --release build/taskmgr.exe
cargo test --release --locked --workspace
ctest --test-dir build --output-on-failure
```

The project is licensed under [GPLv3](../LICENSE). The supplied Qt libraries remain dynamically linked. Keep the corresponding dependency notices with any redistributed build.
