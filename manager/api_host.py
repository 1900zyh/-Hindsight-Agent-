"""Run the standard single-worker API with a per-process Windows stop event."""

import _thread
import ctypes
import os
import signal
import sys
import threading
import time
from ctypes import wintypes


def wait_for_stop():
    from uvicorn import Server

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateEventW
    create.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    create.restype = wintypes.HANDLE
    wait = kernel.WaitForSingleObject
    wait.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    wait.restype = wintypes.DWORD
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL

    # Never consume a pre-existing event, even after a PID has been recycled.
    ctypes.set_last_error(0)
    event = create(None, False, False, rf"Local\Hindsight.Stop.{os.getpid()}")
    error = ctypes.get_last_error()
    if not event or error == 183:  # ERROR_ALREADY_EXISTS
        if event:
            close(event)
        print(f"Hindsight stop event unavailable ({error})", file=sys.stderr)
        return
    try:
        if wait(event, 0xFFFFFFFF) != 0:  # INFINITE, WAIT_OBJECT_0
            return
    finally:
        close(event)

    # Defer early requests until Uvicorn has finished startup. Hindsight wraps
    # SIGTERM to drain the embedded worker, leaving SIGINT bound to the server.
    while True:
        server = getattr(signal.getsignal(signal.SIGINT), "__self__", None)
        if isinstance(server, Server) and server.started:
            if not server.should_exit:
                _thread.interrupt_main(signal.SIGTERM)
            return
        time.sleep(0.1)


if __name__ == "__main__":
    import hindsight_api.main as entry
    from llm_settings import install
    install(entry)
    main = entry.main

    threading.Thread(target=wait_for_stop, name="HindsightStop", daemon=True).start()
    sys.exit(main())
