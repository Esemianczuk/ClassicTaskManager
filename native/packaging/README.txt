Classic Task Manager + wintop    0.1.0 native preview
=====================================================

Extract the whole folder onto an executable local drive. The desktop loads
Qt 6 and the Rust library from this folder. Keep its contents together.

Linux         ./taskmgr --tab performance --logical
Windows       ClassicTaskManager.exe
Apple Silicon Classic Task Manager.app

Run ./wintop (Windows .\wintop.exe) in a terminal. Try --logical or --ascii.
Press ? for keys. Use F9 for actions, c for CPU layout, h for temperatures,
and n on Networking to switch between Applications and Adapters.

Use --isolated with the desktop to skip saved preferences and tray integration.
This preview does not replace a previous installation. Process actions are
real. Check the selected PID before confirming. Never run the entire monitor
as root. The optional Linux helper is inactive in a portable installation.

The source archive contains the build guide and measurement notes in native/.
See LICENSE for the project license and the accompanying dependency notices.
