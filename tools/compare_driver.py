"""Compares what the driver library reads with what OpenRazer's kernel module reads, on the devices plugged in.

    make -C native && PYTHONPATH=. python3 tools/compare_driver.py

Only reads. A few values may differ when both ask a device at the same moment.
"""
import os

from razerhub.direct import native


def attempt(read):
    try:
        return read()
    except OSError as e:
        return e.strerror


for interface in native.interfaces():
    kernel = {f for f in os.listdir(interface.path) if (interface.path / f).is_file()}
    kernel -= {"uevent", "modalias", "country", "report_descriptor"}
    readable = [f for f in sorted(interface.files) if interface.mode(f) & 0o444 and f in kernel]
    different = [f for f in readable
                 if attempt((interface.path / f).read_bytes) != attempt(lambda: interface.read(f))]
    print(f"{interface.path.name[5:14]}  files {len(interface.files)}  only in the module: {sorted(kernel - set(interface.files))}  "
          f"read {len(readable)}, different: {different}")
    interface.close()
