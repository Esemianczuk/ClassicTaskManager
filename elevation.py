"""Pinned helper shared by both interfaces. Only used after an explicit privilege retry."""

# Pin what the privileged interpreter executes, including across the authentication
# dialog. Reject links and non-regular files before reading the helper.
HELPER_HASH = "2b995fe99ab00e17d9b25e12da2057b883e0e921ac676b09e0f72ea7b2d520d2"
PINNED_LAUNCHER = (
    "import sys, hashlib, os, stat; sys.argv.pop(0); "
    "fd=os.open(sys.argv[0],os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK); "
    "stat.S_ISREG(os.fstat(fd).st_mode) or sys.exit('Invalid action helper'); "
    "data=os.fdopen(fd,'rb').read(65537); "
    "hashlib.sha256(data).hexdigest()=="
    + repr(HELPER_HASH)
    + " or sys.exit('Task Manager helper changed. Reinstall the application.'); "
    "exec(compile(data, sys.argv[0], 'exec'))"
)
