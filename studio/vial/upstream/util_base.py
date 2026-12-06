"""The parts of Vial's `util_base` that do not need hidapi or Qt.

Same names and values as upstream `vial-gui/src/main/python/util_base.py` at the commit
in PROVENANCE.md, except that `hid_send` delegates to a transport we register instead of
opening the device with the `hid` bindings. Device enumeration (`find_vial_devices`,
`is_rawhid`) is not here: this project already finds the keyboard for the flash flow and
companion, and that code knows about the two halves and a busy device.

SPDX-License-Identifier: GPL-2.0-or-later
"""

MSG_LEN = 32

# For Vial keyboard
VIAL_SERIAL_NUMBER_MAGIC = "vial:f64c2b3c"
# For bootloader
VIBL_SERIAL_NUMBER_MAGIC = "vibl:d4f8159c"

# these should match what we have in vial-qmk/keyboards/vial_example
# so that people don't accidentally reuse a sample keyboard UID
EXAMPLE_KEYBOARDS = [
    0xD4A36200603E3007,  # vial_stm32f103_vibl
    0x32F62BC2EEF2237B,  # vial_atmega32u4
    0x38CEA320F23046A5,  # vial_stm32f072
]
EXAMPLE_KEYBOARD_PREFIX = 0xA6867BDFD3B00F

_transport = None


def set_transport(send) -> None:
    """Register `send(dev, packet, retries) -> bytes`, already padded to MSG_LEN.

    studio/vial/transport.py registers one of these per connection; tests register a
    fake so the whole protocol layer runs without a keyboard.
    """
    global _transport
    _transport = send


def hid_send(dev, msg, retries=1):
    if len(msg) > MSG_LEN:
        raise RuntimeError("message must be less than 32 bytes")
    if _transport is None:
        raise RuntimeError("no HID transport registered (see studio.vial.upstream.util_base.set_transport)")
    return _transport(dev, msg + b"\x00" * (MSG_LEN - len(msg)), retries)


def chunks(data, sz):
    for i in range(0, len(data), sz):
        yield data[i:i + sz]


def pad_for_vibl(msg):
    """Pads message to vibl fixed 64-byte length"""
    if len(msg) > 64:
        raise RuntimeError("vibl message too long")
    return msg + b"\x00" * (64 - len(msg))
