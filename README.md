# Classic Task Manager + wintop

**Native preview** · The Rust, Qt 6 and Ratatui build is in [native/](native/README.md). See its [benchmarks and platform coverage](native/benchmarks/README.md). The following instructions apply to the original Linux applications.

Windows Classic–style task management for Linux, on the **desktop** and in the **terminal**. Follow a window to its worker processes, find out what's holding GPU memory, or end an entire process tree.

![Task Manager fades into wintop on matching views of 64 logical CPUs, an RTX 4090, four physical drives and application totals](docs/classic-task-manager.gif)

Both interfaces replay the same measurements at an accelerated pace. Each fade holds one sample so you can compare the readings. Window titles and process names are masked. Usernames and PIDs are omitted.

**Recorded on** a Ryzen Threadripper 7970X, a GeForce RTX 4090, a WD_BLACK SN850X, two Samsung 870 QVO SSDs and a 20 TB hard drive.

[Desktop demo](docs/desktop.gif) · [Terminal demo](docs/wintop.gif) · [Networking and temperatures](#networking-and-temperatures) · [Reading the counters](#reading-the-counters) · [Process controls](#process-controls)

## Quick start

| Interface | Launch after installation | Try it |
| --- | --- | --- |
| [Task Manager](#desktop-installation) | `taskmgr` | Right-click the CPU graph and choose one graph per logical CPU. |
| [wintop](#wintop-in-a-terminal) | `wintop --logical` | Press **7** for the GPU, **8** for drives, and **z** to expand a graph. |

Both versions share eight tabs, Linux counters and process identity checks. You can install either one independently. To get the source on Ubuntu, run

```sh
sudo apt install git
git clone https://github.com/Esemianczuk/ClassicTaskManager.git
cd ClassicTaskManager
```

## Networking and temperatures

**Networking** opens on **Applications**. Sort by TCP send, receive or total speed, then select an app to follow its traffic. Use **Go To Process** to find the owner or **Connections** to inspect endpoints in Resource Monitor. Switch to **Adapters** to compare network interfaces and optionally show virtual devices.

![Matching desktop and terminal views of traffic by app, physical adapters, disk temperatures and the hardware sensor list](docs/networking-and-temperatures.gif)

The two views replay the same samples. Application names are masked and the recording omits IP addresses, usernames and PIDs.

Open **Performance → Temperatures** or press **h** in wintop to see the available sensors and their sources. The desktop graphs the selected sensor and tracks its minimum and maximum while the window is open. **Drives** shows readings alongside activity for each disk with a matching sensor.

| Green | Amber | Red |
| --- | --- | --- |
| Below 60 °C | 60 to under 80 °C | 80 °C and above |

These colors help you scan the readings. Each component has its own operating limits. Missing or stale readings disappear automatically.

## wintop in a terminal

Run in a local terminal or over SSH. The terminal interface uses Python's curses module and runs without Qt.

```sh
sudo apt install python3-psutil python3-dbus libxcb1 libxcb-res0
/usr/bin/python3 -B wintop.py --logical
```

Run `/usr/bin/python3 -B install_wintop.py` to add the `wintop` command for your account. The installer writes to `~/Applications/wintop` and `~/.local/bin/wintop`. Run the same installer to update. It checks previously installed files for local changes. Keep `~/.local/bin` on your PATH.

```sh
wintop
wintop --logical
wintop --tab network
wintop --tab adapters
wintop --tab gpu --interval 0.5
wintop --tab drives --ascii
wintop --tab performance --once --width 120 --height 36
```

Use a UTF-8 terminal with 256 colors for the blue title bar, gray controls and green traces. The layout works at 80×24. Try 125×44 for more history and individual GHz labels on a 64-thread system. Use `--ascii` for fonts without box or Braille characters and `--no-color` for monochrome. A pipe or `TERM=dumb` produces one plain snapshot. Only an interactive session accepts controls.

| Key or mouse action | Result |
| --- | --- |
| **1–8**, **Tab**, **Shift+Tab** | Change tabs. Use the arrows to select rows or pan columns. |
| **F2**, **Ctrl+N** | Start a program with optional quoted arguments. |
| **/**, **F3** | Filter by text, `pid:123`, `ppid:123` or `uid:1000`. Esc clears the filter. |
| **F4**, **t** | Follow parents and descendants in a live tree. Enter opens actions for the selected process. |
| **F5**, **F7** | Refresh now or pause and resume sampling. |
| **F6**, **s**, click a header | Sort. Repeat to reverse direction. |
| **F8**, right-click a header | Choose columns. Space toggles an entry and Enter applies. |
| **F9**, **a**, right-click a row | Open actions, including priority, affinity, suspend and resume on process rows. |
| **Enter**, double-click | Switch to a window or open process properties. Use left and right for detail pages. |
| **Delete**, **K** | Close a window, force-end a process or preview a tree kill with K. Destructive process prompts default to Cancel. |
| **Space** on Applications | Mark windows for group actions, including tile and cascade. |
| **c**, right-click the CPU graph | Switch between total and logical CPU graphs. **k** toggles kernel time. |
| **5**, then **n** | Open Networking and switch between Applications and Adapters. |
| **l**, **j**, **r** on Network Applications | Toggle local traffic, jump to the selected process, or inspect connections. |
| **h** | Open the hardware temperature list. Esc returns to the current view. |
| **g**, right-click the GPU graph | Choose a GPU. The charts use counters exposed by NVML. Individual CUDA cores have no live chart. |
| **z**, double-click a graph | Expand the graph view. Esc restores the table. |
| **i**, **y**, **r** | Inspect all row fields and application accounting notes, copy selected fields with X11 `xclip`, or open Resource Monitor. |
| **?**, **q** | Show help or quit. Esc dismisses a dialog. |

The Processes tab opens without a selection so the busiest entries stay in view. Select a row to follow that process through refreshes. When it exits, the selection clears. Settings and filters last for the current session. Over SSH, Processes is the default without a display. Applications needs a local X11 window manager. Services and Users need D-Bus, and the NVIDIA view needs the driver’s NVML library. Missing measurements appear as dashes. Check snapshots before sharing them because titles, paths and command arguments can contain private data.

## Desktop installation

Tested on Ubuntu 22.04 with Budgie, X11 and Python 3.10. The Applications tab needs an EWMH window manager and XRes to verify local window ownership. The GPU view uses the NVIDIA driver's NVML library. Other views work without an NVIDIA card.

From the checkout, install the desktop dependencies and launch Task Manager.

```sh
sudo apt install python3-pyqt5 python3-psutil python3-dbus libxcb1 libxcb-res0 \
    xdg-user-dirs desktop-file-utils libglib2.0-bin
/usr/bin/python3 -B taskmgr.py
```

To add a launcher for your account, close Task Manager and run `/usr/bin/python3 -B install.py`. Open **Task Manager** from Applications, the desktop shortcut, or `~/.local/bin/taskmgr`. Starting it again brings the existing window forward. To update, close the app, pull the latest code and rerun the installer.

The installer copies the runtime into `~/Applications/ClassicTaskManager` and creates user-level shortcuts. It leaves system defaults, dock pins, global key bindings and autostart alone. Settings live in `~/.config/ClassicTaskManager/TaskManager.conf`. The application draws the title bar, meters, graphs and icon and uses Tahoma when available.

## Desktop controls

| View | Controls |
| --- | --- |
| **Applications** | Sort by CPU, memory, GPU activity or GPU memory. Hover over a counter for the group size and any missing readings. Double-click a window to switch to it. Ctrl-click multiple windows to tile or cascade them. |
| **Processes** | Right-click a process to see its family tree, request termination, suspend, resume, change its nice level or choose CPU affinity. Double-click for paths, memory details, threads and open files. |
| **Services** | Inspect loaded system and user services. Follow the main PID or start, stop and restart the unit. |
| **Performance** | Right-click the CPU meter or any CPU graph to switch between one combined graph and one per logical CPU. Hover over an individual graph for its GHz reading. Enable kernel time to add a red trace. |
| **Networking** | Search Applications by name, user or PID. Toggle local traffic or click **All Applications** to reset the search and selection. The second tab, **Adapters**, shows send and receive history by interface. |
| **Users** | Inspect login sessions, filter processes by user, switch, lock, or log off. |
| **GPU** | Choose a card to see utilization, VRAM, temperature, power, clocks, video encode and decode, and the programs using the device. Right-click a row for the same process controls. |
| **Drives** | Select a physical disk to compare read and write speeds, active time, IOPS, latency and queue depth. Click a column header to sort. Green tracks reads and yellow tracks writes. |

## Desktop shortcuts

| Key | Action |
| --- | --- |
| **Ctrl+F** | Find a process by name, owner, PID, path or argument. Use `pid:123`, `ppid:123` or `uid:1000` for an exact match. On Services, search loaded units. |
| **Ctrl+N** | Start a program with optional quoted arguments or open a file, folder or web address. |
| **Delete** | Ask a window to close on Applications. Force-end the selected process on Processes or GPU after confirmation. |
| **Shift+Delete** | Preview and end a process tree on Processes or GPU. Cancel is the default. |
| **Alt+Enter** | Open Properties on Processes or GPU. |
| **Ctrl+C** | Copy selected table rows. Right-click a header to choose columns. |
| **F5** | Refresh even while paused. View → Update Speed sets a 0.5, 1 or 4 second interval, or pauses updates. Services and sessions normally refresh every 5 seconds. |
| **Ctrl+Shift+F** | Toggle compact mode. Double-clicking a graph also works. Options → Always On Top keeps the window visible. |
| **Ctrl+Tab** | Cycle through tabs. |
| **Esc** | Clear a focused search, exit compact mode, or close Task Manager. |

## Reading the counters

- **Application totals** follow the verified X11 owner and its process tree. A separately windowed app starts a new group unless it matches its ancestor's executable and other available identity fields. Terminal windows include jobs below their shells. Multiple windows sharing a group repeat the same totals. A shared helper outside the tree can be missed. Headless jobs remain in Processes and GPU.
- **CPU and memory** use machine-wide percentages and resident bytes. One busy logical CPU on a 64-thread machine contributes about 1.6%. The GHz display averages current reported frequencies, including idle CPUs, and shows the fastest current reading. Application RAM sums RSS, so shared pages may count more than once. Physical memory in use is total minus MemAvailable. Commit Charge uses Linux Committed_AS and CommitLimit. Sizes use powers of 1024.
- **GPU activity** on Applications estimates combined activity by adding the available per-process streaming multiprocessor readings, capped at 100%. Overlapping work and gaps in driver sampling make this different from board utilization. With multiple GPUs, each process contributes its highest reported utilization and the sum of its known allocations. Graphics (**G**) and compute (**C**) contexts on the same GPU share one allocation total per PID. A dash means a counter is unavailable. On the GPU history graph, the yellow trace represents memory-controller activity.
- **Drive pressure** has two views. Active time is the percentage of the interval a physical disk was busy. The separate system I/O pressure reading is Linux PSI `some avg10`, the recent percentage of time at least one task was stalled on I/O. The app reads kernel counters and cached model information. It does not open raw drives or issue SMART commands.
- **Network applications** use Linux socket diagnostics and visible process descriptors. Each socket counts once. Verified desktop apps include their workers. Other processes get their own rows. Hidden owners and sockets shared across groups appear under **Unattributed**. Turning off local traffic excludes detected same-host connections, including loopback.
- **TCP speeds** need two samples of the same open socket. Short connections can escape sampling. Byte totals cover currently open TCP sockets. UDP reports socket counts only. Adapter counters also include other protocols and overhead, while a local transfer can appear at both application endpoints.
- **Temperatures** come from Linux hardware monitors, thermal zones and NVIDIA NVML. The list keeps the labels supplied by the hardware, including memory and chipset sensors when exposed. For ATA disks, an already running UDisks2 service can supply cached SMART readings up to 15 minutes old. The sensor list shows their age. Each disk reading must match one physical device.

## Process controls

**End Task** requests a normal window close. **End Process** force-closes the entire process, including its GPU work. Suspending a job retains its allocations. A driver may finish submitted work before releasing memory. Systemd can restart supervised jobs, so use Services when you need to stop the unit.

Task Manager verifies process start times and uses pidfds for signaling. Tree termination pauses the group, checks its threads, rescans for new descendants and signals children first. If preflight fails, it attempts to resume everything it paused. Detached jobs outside the tree are excluded. Linux may delay termination during uninterruptible I/O.

The GUI runs as your normal user. Permission failures can offer a one-action authentication request via Polkit. Init, kernel threads, Task Manager itself and its ancestors are protected. X11 hang detection depends on client support for window-manager pings. Command lines may contain private information even with sensitive argument masking.

## Development

Run these from the checkout. The UI tests use a private display and require `xvfb` and `xauth`.

```sh
/usr/bin/python3 -B -m unittest discover -s tests -v
CTM_TEST_UI=1 xvfb-run -a /usr/bin/python3 -B -m unittest discover -s tests -v
```

[Window integration tests](tests/test_windows.py) include instructions for an isolated Budgie session. To exercise real GPU actions with a disposable CUDA context, use `CTM_GPU_ACTION_TEST=1 /usr/bin/python3 -B tests/test_gpu_actions.py -v` when spare VRAM is available. The installer verifies the process helper digest. After reviewing any changes to `processes.py`, update `HELPER_HASH` in `elevation.py` before reinstalling.

## License

Copyright © 2026 Eric Semianczuk. Released under the [GNU General Public License, version 3](LICENSE). The desktop interface uses [PyQt5](https://www.riverbankcomputing.com/software/pyqt/intro).
