Classic Task Manager + wintop    0.2.0
=====================================

Extract the entire folder to an executable drive. Keep the libraries and
plug-ins next to the desktop application.

Linux         ./taskmgr --logical
Windows       ClassicTaskManager.exe
Apple Silicon Classic Task Manager.app

On Linux, run bash install.sh to set up both commands and the desktop menu
for your account. An existing Classic Task Manager installation is backed
up before upgrading. Run taskmgr --isolated for temporary preferences.

Click + between Performance and GPU, then choose Side by side or Stacked.
Drag the divider to resize the graphs. Use the arrow to change layouts
or click - to restore separate tabs. Both programs accept --merge stacked
and --merge side-by-side. In wintop press + to choose and - to separate.

For the terminal run ./wintop --logical or .\wintop.exe --logical.
Use ? for help, F9 for actions, c for CPU layout, h for temperatures
and n on Networking for the adapter view.

The apps manage real processes. Check the selected PID before confirming
an action. Use a regular user account. On Linux the optional privilege
helper requires separate installation by an administrator.

Build instructions and full platform coverage
https://github.com/Esemianczuk/ClassicTaskManager/tree/v0.2.0/native

See LICENSE and the accompanying dependency notices.
