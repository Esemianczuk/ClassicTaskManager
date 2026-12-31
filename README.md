<div align="center">

# Classic Task Manager + wintop

**The Windows Classic task manager, rebuilt for Linux, Windows and macOS.**

[Download](https://github.com/Esemianczuk/ClassicTaskManager/releases/latest) · [Build from source](native/README.md#build) · [Platform support](native/README.md#what-varies-by-operating-system) · [Benchmarks](native/benchmarks/README.md)

![Merging Performance and GPU, resizing the panes, stacking them and returning to separate tabs](docs/combined.gif)

</div>

Follow a window to its worker processes, find out what’s using your VRAM, or end an entire process tree. Switch to the terminal and keep the same eight tabs, familiar controls and green-on-black graphs.

**One Rust core** powers the Qt 6 desktop and the Ratatui terminal. Both run without Python. The desktop keeps the gray bevels, blue caption and compact tables, with text, icons and graph traces drawn for your screen’s pixel density.

## Watch CPU and GPU together

Click **+** between **Performance** and **GPU**. Pick **Side by side** for a wide monitor or **Stacked** for longer traces. Drag the divider to resize the graphs. Click **▾** to change the layout, or **−** to separate the tabs. The desktop remembers the layout and the divider position for each orientation.

The same charts stay live through the switch. GPU temperature appears once beside the selected card, and the temperature dialog keeps the full sensor history. Open **System** for memory and thread totals, or **GPU Processes** to sort clients, inspect a process or end its tree. Double-click a graph for a compact view.

In **wintop**, press **+**, choose a preview with the arrow keys and press **Enter**. Press **−** to separate. Both programs also accept `--merge side-by-side` and `--merge stacked` on launch.

## Download and run

Each archive contains **both applications**. Extract the entire folder before launching. [Verify the SHA-256 checksums](https://github.com/Esemianczuk/ClassicTaskManager/releases/download/v0.2.1/SHA256SUMS).

| Platform | Desktop | Terminal |
| --- | --- | --- |
| [Linux x86-64](https://github.com/Esemianczuk/ClassicTaskManager/releases/download/v0.2.1/ClassicTaskManager-0.2.1-Linux-x86_64.tar.gz) | `./taskmgr` | `./wintop` |
| [Windows x64](https://github.com/Esemianczuk/ClassicTaskManager/releases/download/v0.2.1/ClassicTaskManager-0.2.1-Windows-x64.zip) | `ClassicTaskManager.exe` | `.\wintop.exe` |
| [Apple Silicon](https://github.com/Esemianczuk/ClassicTaskManager/releases/download/v0.2.1/ClassicTaskManager-0.2.1-macOS-arm64.zip) | `Classic Task Manager.app` | `./wintop` |

Linux window management needs X11 with an EWMH window manager and XRes. XWayland can see X11 clients only. Windows binaries are unsigned. The Apple Silicon app targets macOS 14.4 or later, is signed ad hoc and has no Apple notarization. macOS requires Accessibility permission to control other windows. [See the full platform matrix](native/README.md#what-varies-by-operating-system).

### Install or upgrade on Linux

Close any previous installation, then run these commands in the download folder as your regular user.

```sh
tar -xzf ClassicTaskManager-0.2.1-Linux-x86_64.tar.gz
cd ClassicTaskManager
bash install.sh
```

The installer adds Task Manager to the application menu and puts both launchers in `~/.local/bin`. It recognizes the original Python installation, saves a rollback copy under `~/.local/state/ClassicTaskManager` and imports compatible preferences on the first upgrade. The old launcher path stays the same, so an existing dock pin continues to work.

## Find the process behind the problem

| To investigate | Start here |
| --- | --- |
| A slow application | Sort **Applications** by collective CPU, memory, GPU activity or GPU memory. Follow its verified owner into **Processes**. |
| A runaway process | Inspect its tree, suspend or resume it, or change priority and affinity where supported. **End Process Tree** shows a preview and includes new children found before termination. |
| A single busy CPU | Right-click **CPU Usage History** and choose **Logical CPUs**. Hover for GHz or add kernel time in red. |
| A full GPU | Pick a device on **GPU**. Inspect reported allocations, clocks and workload counters. Ending a GPU client ends the entire process. |
| A saturated drive | Compare physical disks by read and write rates, active time, IOPS, queue depth and latency. Linux also shows system I/O pressure. |
| A service or login session | Open **Services** or **Users** to locate related processes and the controls offered by your OS. |

<details>
<summary><strong>Watch the desktop tour</strong> · logical CPUs, kernel time, temperatures, GPU clients and drives</summary>

![Qt 6 Task Manager, showing the CPU history menu, temperature dialog, NVIDIA GPU and disk views](docs/desktop.gif)

</details>

## Networking by application

**Networking** opens on Applications. Filter by app, inspect a connection, or go straight to the owning process. Switch to **Adapters** for interface totals. TCP byte rates appear where the OS provides counters. UDP socket counts stay separate.

![Two demo programs exchanging data over loopback, followed by live CPU, GPU and SSD temperature histories](docs/networking-and-temperatures.gif)

The demo uses a real, rate-limited loopback transfer. **View → Temperatures** lists only available sensor readings. Colors help distinguish hotter readings. Missing sensors and stale disk readings are omitted.

## wintop

```sh
wintop --logical --merge side-by-side
wintop --tab gpu
wintop --tab network --ascii
wintop --tab drives --once --width 120 --height 36
```

| Key | Action | Key | Action |
| --- | --- | --- | --- |
| **1–8** | Switch tabs in display order | **F9** or right-click | Open actions |
| **+** | Choose a combined layout | **−** | Separate the tabs |
| **c** | Toggle logical CPU graphs | **h** | Show temperatures |
| **F3** | Filter | **F6** | Sort |
| **n** | Switch network views | **F4** | Inspect process tree |
| **?** | Show all keys | **q** | Quit |

<details>
<summary><strong>Watch the terminal tour</strong> · 120 columns × 40 rows</summary>

![wintop with 64 logical CPUs, a temperature list, an RTX 4090 and four drives in a terminal](docs/wintop.gif)

</details>

## How much lighter is it?

In the v0.1.0 comparison on a Linux workstation with roughly 1,200 processes, the median sampling time fell from **172 ms to 62 ms**. The desktop and terminal comparisons used the logical CPU view at one refresh per second.

| Measure | Original Python | Native |
| --- | ---: | ---: |
| Desktop CPU time over 15 s | 2.68 s | 2.15 s |
| Desktop peak resident memory | 159.3 MiB | 85.5 MiB |
| Terminal CPU time over 20 s | 3.43 s | 2.83 s |
| Terminal peak resident memory | 48.5 MiB | 36.5 MiB |

Terminal traffic increased 18% in that run. [Both runs, raw measurements, test coverage and limitations](native/benchmarks/README.md) are included. The [original Python revision](https://github.com/Esemianczuk/ClassicTaskManager/tree/177a996d4b6c53ffa276c14eb065367fefad52f1) remains available for historical comparison.

### About the recordings

The opening recording shows v0.2.0 using live counters. The desktop, networking and terminal tours below the download table show v0.1.0, before the GPU tab moved next to Performance.

<details>
<summary><strong>Watch the original desktop-to-terminal crossfade</strong> · 64 logical CPUs, RTX 4090 and four drives</summary>

![Classic Task Manager fades into wintop on a 64-thread Threadripper, an RTX 4090 and four physical drives](docs/classic-task-manager.gif)

</details>

The two interfaces were recorded separately on a Ryzen Threadripper 7970X with 64 logical CPUs, a GeForce RTX 4090, a WD_BLACK SN850X, two Samsung 870 QVO SSDs and a 20 TB hard drive. The fades line up matching views. Readings change between takes. Client identities are hidden or blurred.

[Build and test](native/README.md) · [Report an issue](https://github.com/Esemianczuk/ClassicTaskManager/issues) · [GPLv3](LICENSE)
