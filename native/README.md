# Classic Task Manager and wintop · Build and platform guide

Run the desktop with `taskmgr --logical` for a graph per CPU. Run `wintop --logical` for the matching terminal view. Both read the same Rust monitor. Qt 6 Widgets draws the desktop in C++ and Ratatui draws the terminal. Neither executable starts a Python interpreter.

This directory contains the maintained applications. See the [release downloads and Linux installer](../README.md#download-and-run) and the [measurements and test coverage](benchmarks/README.md).

## Run a release

Extract the package into a folder where you can run executables. Keep all the libraries and plug-ins in their original positions. The Linux archive includes the Qt XCB plug-in and needs X11 or XWayland, the usual XCB system libraries and a suitable font. The desktop uses Tahoma when present and falls back to installed sans-serif fonts. No proprietary fonts are bundled.

| System | Desktop | Terminal |
| --- | --- | --- |
| Linux x86-64 | `./taskmgr --isolated --logical` | `./wintop --logical` |
| Windows x64 | `.\ClassicTaskManager.exe --isolated --logical` | `.\wintop.exe --logical` |
| Apple Silicon | Open **Classic Task Manager.app** | `./wintop --logical` |

The Mac build targets macOS 14.4 or later. It is ad hoc signed for testing and has no Apple notarization. Windows binaries are unsigned.

The desktop saves its own preferences. Add `--isolated` to use temporary preferences, skip tray integration and allow parallel instances. Process, window and service commands remain real in this mode. Run as a regular user. On Linux the optional, single-request `ctm-control` helper is inactive in the extracted directory. Qt can request authorization through polkit if an administrator places it under `/usr/local/libexec/classic-task-manager/` or `/usr/libexec/classic-task-manager/` with the file and all parent directories root-owned, free of symlinks and writable only by the owner. The monitor itself never needs to be installed setuid.

## Performance and GPU

Click **+** between the two tabs to see layout previews. Click a preview or use the arrow keys and press **Enter**. **Esc** cancels. Choose **Side by side** for columns or **Stacked** for rows. Resize either pair by dragging the grip. Click **▾** to choose again, or **−** to separate. The desktop remembers both divider positions and the last layout. Use **System** and **GPU Processes** below the graphs for details. **Go To GPU** opens the matching client in the combined view.

For the terminal, click the tab controls or press **+**, choose a preview and press **Enter**. **Esc** cancels and **−** separates. The terminal uses the layout for the current session. For a repeatable startup, use one of these commands.

```sh
taskmgr --logical --merge side-by-side
wintop --logical --merge stacked
```

Both programs use display order for numeric tabs. **4** is Performance, **5** GPU, **6** Networking and **7** Users. When combined, either 4 or 5 opens the same view. Named tabs such as `--tab gpu` and `--tab network` still work.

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

Use a current stable Rust toolchain with Cargo, CMake 3.21 or later, C++17, Ninja and the Qt 6 development SDK with Widgets, Network, Concurrent and Test. Release builds were tested with Qt 6.8.3 on Linux and Windows and Qt 6.12.1 on Apple Silicon. Use a toolchain matching your Qt SDK. The commands below run from this directory, with a local target directory. On a no-exec mount place both build directories on an executable filesystem.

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

For Linux, `bash packaging/linux.sh build "$CARGO_TARGET_DIR/release" "$QT_PREFIX" /path/to/new-folder` stages a portable directory with the Qt 6.8.3 gcc_64 SDK, patchelf and Debian license files. The packaging scripts use Python 3 to collect crate licenses offline. Run `cargo fetch --locked` first to make all targets available locally. Linux and Windows scripts use Bash on Linux. Copy the matching ICU license into the staged Linux package. For a development build use `build/taskmgr` and `target/release/wintop`.

On macOS, use `CARGO_PROFILE_RELEASE_STRIP=none` for the Rust build if Xcode rejects stripped build-time plugins. The packaging script strips the distributed Rust binaries. Set `-DCMAKE_OSX_DEPLOYMENT_TARGET=14.4` when configuring CMake. For distribution, set Rust compiler path remapping for your Cargo home and build directory and check the release files for local paths. Run `bash desktop/package-macos.sh build "$CARGO_TARGET_DIR/release" "$QT_PREFIX" /path/to/ClassicTaskManager-0.2.1-macOS-arm64.zip` on the Mac. This uses macdeployqt, iconutil, install_name_tool and ad hoc codesigning.

On Windows use PowerShell with Rust, Ninja and Qt on PATH. Match the Qt MinGW distribution to the Rust GNU target or use the corresponding MSVC tools. The tested Windows package used MinGW. Use windeployqt beside the built executable or stage the MinGW package with `packaging/windows.sh` on a POSIX cross-build host. The optional CMake target `ctm_windows_icon` regenerates the Explorer icon from the same drawing as the caption.

```powershell
cargo build --release --locked --workspace
cmake -S desktop -B build -G Ninja -DCMAKE_BUILD_TYPE=Release "-DCMAKE_PREFIX_PATH=$env:QT_PREFIX" "-DCTM_CORE_DIR=$PWD/target/release" -DCTM_DESKTOP_TESTS=ON
cmake --build build
windeployqt --release build/taskmgr.exe
cargo test --release --locked --workspace
ctest --test-dir build --output-on-failure
```

The historical rendering tests use Python and read a pinned revision from local Git history. See the [benchmark guide](benchmarks/README.md#reproduce-on-linux) for exact commands.

The project is licensed under [GPLv3](../LICENSE). The supplied Qt libraries remain dynamically linked. Keep the corresponding dependency notices with any redistributed build.
