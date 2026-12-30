"""Firmware updates: which versions Razer has published, and installing them without Windows.

RazerHub never carries Razer's firmware. data/firmware.json only says which version is current, where Razer
publishes its updater and the checksum it must have. The user's computer downloads it from Razer, and
package.py takes the firmware out of it without running it. bootloader.py sends it to the device the way
Razer's own updater does.
"""


class FirmwareError(Exception):
    """Something the user has to know, in words for the screen."""
