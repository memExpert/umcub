#!/usr/bin/env python3
"""umcub host library without a device: transport registry, plugins (a folder and an
installed package's entry point), device strings, adapter lists, error codes, the tap,
the sniffer (on a pseudo terminal) and flash() (SMP / lite faked)."""
import ast
import base64
import binascii
import hashlib
import os
import socket
import string
import struct
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import types
from pathlib import Path
from unittest.mock import patch

tmp = Path(tempfile.mkdtemp(prefix="umcub_host_lib_"))
# An "installed" plugin: a dist-info with an entry point, found on sys.path. Set up
# before umcub loads the installed plugins (once, on first use).
(tmp / "site/umcub_test_ep-1.0.dist-info").mkdir(parents=True)
(tmp / "site/umcub_test_ep-1.0.dist-info/METADATA").write_text("Metadata-Version: 2.1\nName: umcub-test-ep\nVersion: 1.0\n")
(tmp / "site/umcub_test_ep-1.0.dist-info/entry_points.txt").write_text(
    "[umcub.transports]\nep = umcub_test_ep:register\nbroken_ep = umcub_test_ep_missing\n")
(tmp / "site/umcub_test_ep.py").write_text(textwrap.dedent("""
    import umcub
    class Ep(umcub.Connection):
        name = "ep"
    def register():
        umcub.register_transport("ep", lambda target, node: Ep(), description="entry point test")
"""))
sys.path.insert(0, str(tmp / "site"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/host"))
import umcub  # noqa: E402
from serial.tools import list_ports  # noqa: E402
from serial.tools.list_ports_common import ListPortInfo  # noqa: E402
import umcub.keys  # noqa: E402
import umcub.smp  # noqa: E402  (flash() tests replace umcub.smp.Smp)
from umcub import link  # noqa: E402
from umcub.adapter import network_adapters, socketcan_adapters  # noqa: E402
from umcub.connection import Udp, can_bus  # noqa: E402
from umcub.errors import MESSAGES, DeviceError  # noqa: E402

bad = 0


def expect(what, ok, detail=""):
    global bad
    if not ok:
        bad += 1
        print(f"FAIL {what} {detail}")


def raises(what, fn, exc=umcub.UmcubError, text=""):
    try:
        fn()
    except exc as e:
        expect(what, text in str(e), f"- message: {e}")
        return
    expect(what, False, f"- no {exc.__name__}")


def code_of(fn):
    try:
        fn()
    except umcub.UmcubError as e:
        return e.code
    return None


# Folder plugins: a loopback transport, a node-selecting one, a broken file, a duplicate
# scheme, one returning the wrong type, and a skipped "_" file.
plug = tmp / "plugins"
plug.mkdir()
(plug / "loop.py").write_text(textwrap.dedent("""
    import collections
    import umcub
    class Loop(umcub.Connection):
        def __init__(self, target, delay):
            self.name, self.delay, self.q = f"loop:{target}", delay, collections.deque()
        def send(self, kind, payload):
            self.q.append(payload)
        def recv(self, kind, timeout):
            return self.q.popleft() if self.q else None
    class Addressed(Loop):
        selects_node = True
    def register():
        umcub.register_transport("loop", lambda target, node, delay=0, fast=False: Loop(target, delay),
                                 {"delay": int, "fast": bool}, "loopback for tests")
        umcub.register_transport("addressed", lambda target, node: Addressed(target, node), description="node by IDs")
        umcub.register_transport("wrong", lambda target, node: object())
"""))
(plug / "broken.py").write_text("raise RuntimeError('broken on purpose')\n")
(plug / "dup.py").write_text("import umcub\ndef register():\n    umcub.register_transport('serial', print)\n")
(plug / "noreg.py").write_text("X = 1\n")
(plug / "_helper.py").write_text("raise RuntimeError('must be skipped')\n")

found = {p.name: p for p in umcub.load_plugins(plug)}
expect("installed plugin loaded", "ep" in found and not found["ep"].error, str(found.get("ep")))
expect("installed plugin source", found.get("ep") and found["ep"].source == "package umcub-test-ep")
expect("broken installed plugin reported", found.get("broken_ep") and "ModuleNotFoundError" in found["broken_ep"].error)
expect("folder plugin loaded", "loop" in found and not found["loop"].error, str(found.get("loop")))
expect("broken folder plugin reported", found.get("broken") and "broken on purpose" in found["broken"].error)
expect("duplicate scheme refused", found.get("dup") and "already registered" in found["dup"].error)
expect("module without register() reported", found.get("noreg") and "register" in found["noreg"].error)
expect("_ files skipped", "_helper" not in found)
again = {p.name: p for p in umcub.load_plugins(plug)}
expect("folder loaded once", all(again[n] is found[n] for n in found), str(sorted(again)))
expect("plugins() lists them", {p.name for p in umcub.plugins()} >= {"ep", "loop", "broken"})

t = umcub.transports()
expect("built-in schemes", {"serial", "udp", "can"} <= set(t), str(sorted(t)))
expect("plugin schemes", {"loop", "addressed", "ep"} <= set(t), str(sorted(t)))
raises("bad scheme name", lambda: umcub.register_transport("Bad scheme", print), text="lower-case")

c = umcub.open_connection("loop:abc,delay=7,fast")
expect("plugin connection", type(c).__name__ == "Loop" and c.name == "loop:abc" and c.delay == 7)
raises("unknown option", lambda: umcub.open_connection("loop:abc,speed=1"), text="unknown option 'speed'")
raises("not a Connection", lambda: umcub.open_connection("wrong:x"), text="not a umcub Connection")
expect("entry point connection", umcub.open_connection("ep:x").name == "ep")

with umcub.connect("loop:x") as dev:                       # no node: the connection itself
    dev.send(umcub.KIND_SMP, b"ping")
    expect("device round trip", dev.recv(umcub.KIND_SMP, 0.1) == b"ping" and dev.name == "loop:x")
raises("node by IDs refuses a UID", lambda: umcub.connect("addressed:x", uid="00"), umcub.LinkError, "not by UID")
# Keys on a node selected by its IDs (CAN) open a SECURE link session over them: HELLO to that node (the loopback
# only echoes it, so nobody answers). Node 0 (unassigned, never SECURE) or no node: keys that cannot be used are an
# error, never a silent unprotected session.
expect("keys on a node selected by its IDs: a link HELLO",
       code_of(lambda: umcub.connect("addressed:x", node=3, admin_key="a", device_key="d", timeout=0.2))
       == "link.no_hello")
for n in (None, 0):
    expect(f"keys on a connection selecting node {n} by IDs: refused",
           code_of(lambda: umcub.connect("addressed:x", node=n, admin_key="a", device_key="d")) == "link.keys_unused")
expect("keys without a node or UID: refused",
       code_of(lambda: umcub.connect("loop:x", admin_key="a", device_key="d")) == "link.keys_unused", "")
with umcub.connect("addressed:x", node=3) as dev:          # node chosen when opening: no link layer
    expect("node by IDs: no link", dev.link is None)


# Adapters: fake serial ports and network interfaces, a plugin's own list, a failing source.
def port(dev, hwid="n/a", desc="n/a", vid=None, pid=None, sn=None, mfr=None):
    p = ListPortInfo(dev, skip_link_detection=True)
    p.hwid, p.description, p.vid, p.pid, p.serial_number, p.manufacturer = hwid, desc, vid, pid, sn, mfr
    return p


list_ports.comports = lambda: [port("/dev/ttyS10"), port("/dev/ttyS2"),
                               port("/dev/ttyUSB10", "USB VID:PID=0403:6001", "FT232R USB UART", 0x0403, 0x6001, "A1",
                                    "FTDI"),
                               port("/dev/ttyUSB2", "USB VID:PID=1a86:7523", "USB Serial", 0x1a86, 0x7523)]
a = umcub.adapters(["serial"])
expect("serial: empty ttyS hidden, natural order", [x.spec for x in a] == ["/dev/ttyUSB2", "/dev/ttyUSB10"],
       str([x.spec for x in a]))
expect("serial: USB facts", a[1].description == "FT232R USB UART (FTDI)" and (a[1].vid, a[1].pid, a[1].serial_number)
       == (0x0403, 0x6001, "A1"), str(a[1]))
expect("serial: --all", [x.spec for x in umcub.adapters(["serial"], all_serial_ports=True)][:2] ==
       ["/dev/ttyS2", "/dev/ttyS10"])

# Linux only: sysfs (names with ':', symlinks)
if sys.platform.startswith("linux"):
    # Network interfaces (psutil): usbeth0 is a USB-Ethernet adapter without a cable, wlan0 has a link but no
    # address, the others have no sysfs device (virtual) and are left out unless they have an IPv4 subnet.
    AF, addr = socket.AF_INET, types.SimpleNamespace
    sys.modules["psutil"] = types.SimpleNamespace(
        net_if_stats=lambda: {"eth0": addr(isup=True), "lo": addr(isup=True), "down0": addr(isup=False),
                              "ptp": addr(isup=True), "usbeth0": addr(isup=True), "wlan0": addr(isup=True),
                              "wlan1": addr(isup=False)},
        net_if_addrs=lambda: {"eth0": [addr(family=AF, address="192.168.5.7", netmask="255.255.255.0"),
                                       addr(family=-1, address="fe80::1", netmask=None)],
                              "lo": [addr(family=AF, address="127.0.0.1", netmask="255.0.0.0")],
                              "down0": [addr(family=AF, address="10.1.1.1", netmask="255.255.255.0")],
                              "ptp": [addr(family=AF, address="10.9.9.9", netmask="255.255.255.255")],
                              "usbeth0": [], "wlan0": [addr(family=-1, address="fe80::2", netmask=None)], "wlan1": []})

    # Linux SocketCAN from a fake sysfs: a USB adapter that is down, a vcan that is up, an Ethernet port.
    fs = tmp / "sysfs"
    usbdev = fs / "devices/usb1/1-1.2"
    (usbdev / "1-1.2:1.0").mkdir(parents=True)
    for k, v in {"idVendor": "1d50", "idProduct": "606f", "product": "candleLight", "manufacturer": "bytewerk",
                 "serial": "0042"}.items():
        (usbdev / k).write_text(v + "\n")
    for name, typ, state, dev in (("can0", "280", "down", usbdev / "1-1.2:1.0"), ("vcan0", "280", "unknown", None),
                                  ("eth0", "1", "up", None)):
        (fs / "net" / name).mkdir(parents=True)
        (fs / "net" / name / "type").write_text(typ + "\n")
        (fs / "net" / name / "operstate").write_text(state + "\n")
        if dev:
            (fs / "net" / name / "device").symlink_to(dev)
    a = socketcan_adapters(str(fs / "net"))
    expect("socketcan: CAN interfaces only", [x.spec for x in a] == ["can:socketcan:can0", "can:socketcan:vcan0"],
           str([x.spec for x in a]))
    expect("socketcan: USB facts, down hint", a and (a[0].vid, a[0].pid, a[0].serial_number, a[0].location) ==
           (0x1d50, 0x606f, "0042", "1-1.2") and a[0].description.startswith("candleLight (bytewerk), down: sudo ip link"),
           str(a[:1]))
    expect("socketcan: vcan", len(a) > 1 and a[1].description == "virtual", str(a[1:]))

    # Network: sysfs of the interfaces above.
    (fs / "devices/usb2/2-5.2/2-5.2:1.0").mkdir(parents=True)
    for k, v in {"idVendor": "0bda", "idProduct": "8153", "product": "USB 10/100/1000 LAN", "manufacturer": "Realtek"}.items():
        (fs / f"devices/usb2/2-5.2/{k}").write_text(v + "\n")
    (fs / "devices/pci/wifi").mkdir(parents=True)
    for name, carrier, dev in (("usbeth0", "0", fs / "devices/usb2/2-5.2/2-5.2:1.0"), ("wlan0", "1", fs / "devices/pci/wifi"),
                              ("wlan1", "0", fs / "devices/pci/wifi")):
        (fs / "net" / name).mkdir(parents=True)
        (fs / "net" / name / "type").write_text("1\n")
        (fs / "net" / name / "carrier").write_text(carrier + "\n")
        (fs / "net" / name / "device").symlink_to(dev)
    (fs / "net/wlan1/wireless").mkdir()
    a = network_adapters(str(fs / "net"))
    expect("network: subnets and unusable Ethernet ports",
           [(x.spec, x.name, x.description) for x in a] ==
           [("udp:192.168.5.255", "eth0 192.168.5.7/24", "broadcast 192.168.5.255"),
            ("", "usbeth0", "no link (cable?), USB 10/100/1000 LAN (Realtek)"),
            ("", "wlan0", "no IPv4 address"), ("", "wlan1", "not connected")], str([(x.spec, x.name, x.description) for x in a]))
    expect("network: USB facts", a[1].vid == 0x0bda and a[1].location == "2-5.2", str(a[1]))

calls = []
umcub.register_transport("listed", lambda target, node: None, adapters=lambda: (calls.append(1), [
    umcub.Adapter("listed:1", "listed", "one"), "not an adapter"])[1])
umcub.register_transport("failing", lambda target, node: None, adapters=lambda: 1 / 0)
errors = []
a = umcub.adapters(["listed", "failing"], errors=errors)
expect("plugin adapters", [x.spec for x in a] == ["listed:1"] and calls == [1], str(a))
expect("failing source reported", errors == ["failing: ZeroDivisionError: division by zero"], str(errors))

u = umcub.open_connection("10.0.0.1:1400")
expect("IP address with port is UDP", isinstance(u, Udp) and u.addr == ("10.0.0.1", 1400))
u.close()
u = umcub.open_connection("udp:10.0.0.2,mtu=256")
expect("udp: options", u.addr == ("10.0.0.2", 1337) and u.mtu == 256)
u.close()
raises("can: needs a channel", lambda: umcub.open_connection("can:socketcan"), text="can:<python-can interface>")
raises("unknown scheme is a serial port", lambda: umcub.open_connection("nosuch:/dev/x"), text="nosuch:/dev/x")

# Error codes: every code used in the library is in MESSAGES with exactly the params its template needs, every
# message is used, and the errors carry code / params / rc.
used = set()
for f in sorted((Path(umcub.__file__).parent).glob("*.py")):
    for node in ast.walk(ast.parse(f.read_text())):
        if not isinstance(node, ast.Call):
            continue
        kw = {k.arg: k.value for k in node.keywords if k.arg}
        code, names = None, set(kw) - {"code"}
        if isinstance(kw.get("code"), ast.Constant):
            code = kw["code"].value
        elif getattr(node.func, "id", "") == "_check" and len(node.args) > 1 and isinstance(node.args[1], ast.Constant):
            code, names = node.args[1].value, names | {"reason", "rc"}         # lite._check adds both
        if code is None:
            continue
        used.add(code)
        if code not in MESSAGES:
            expect(f"{f.name}:{node.lineno} code {code} in MESSAGES", False)
            continue
        fields = {n for _, n, _, _ in string.Formatter().parse(MESSAGES[code]) if n}
        extra = names - fields - {"rc"}                 # rc is kept for DeviceError even when the text has none
        expect(f"{f.name}:{node.lineno} {code} params", fields <= names and not extra,
               f"- template {sorted(fields)}, given {sorted(names)}")
expect("every message is used", set(MESSAGES) - {"error"} <= used, str(sorted(set(MESSAGES) - {"error"} - used)))

e = DeviceError(rc=5, code="smp.device", reason="no image in that slot")
expect("device error", (str(e), e.code, e.rc, e.params) ==
       ("device: no image in that slot (rc 5)", "smp.device", 5, {"reason": "no image in that slot", "rc": 5}), repr(e))
e = umcub.UmcubError("plain text")
expect("plain message", (e.code, e.params) == ("error", {"message": "plain text"}), str(e.params))
raises("image file error code", lambda: umcub.Image(b"\0" * 64), text="no header magic")
try:
    umcub.Image(b"\0" * 64)
except umcub.UmcubError as err:
    expect("image error code", err.code == "image.not_signed", err.code)
junk = tmp / "junk.pem"
junk.write_text("not a key")
for private in (False, True):
    try:
        link.load_key(junk, private)
        expect("junk key refused", False)
    except umcub.LinkError as err:
        expect("junk key: LinkError key.invalid", err.code == "key.invalid", err.code)

# SECURE signing: the key file signer signs the transcript hash a server computes the same way.
from cryptography.exceptions import InvalidSignature  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec, utils  # noqa: E402

KEYS = Path(__file__).resolve().parents[2] / "tools/keys"
challenge, eph_pub, nonce = bytes(range(56)), bytes(range(64)), bytes(range(100, 132))   # CHALLENGE: identity + 32
th = hashlib.sha256(b"umcub-link-v1" + struct.pack("<H", 0xFFFE) + challenge + eph_pub + nonce).digest()
expect("transcript hash", link.transcript(challenge, eph_pub, nonce) == th)
sig = link.key_signer(KEYS / "dev-admin-p256.pem")(challenge, eph_pub, nonce)
admin_pub = link.load_key(KEYS / "dev-admin-p256.pem", False)
try:
    admin_pub.verify(utils.encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")),
                     th, ec.ECDSA(utils.Prehashed(hashes.SHA256())))
    expect("key signer: r || s of the transcript hash", len(sig) == 64)
except InvalidSignature:
    expect("key signer: r || s of the transcript hash", False)
pub = tmp / "admin-pub.pem"
pub.write_bytes(admin_pub.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
raises("key signer needs the private key", lambda: link.key_signer(pub), umcub.LinkError, "a private key is needed")

# A connection opened by the program is shared: devices on it do not close it.
shared = umcub.open_connection("loop:t")
d = umcub.connect(shared)
d.close()
shared.send(None, b"still open")
expect("a device on a given connection leaves it open", shared.recv(None, 0) == b"still open")
shared.close()

# describe(): one line per tap event, the node it concerns (link frames), for exchange logs (CLI --trace, GUIs).
from umcub.lite import frame as lite_frame  # noqa: E402

def ev(direction, kind, payload):
    return umcub.TapEvent(0.0, direction, kind, payload, "test")


hello = link.make_frame(link.T_HELLO, 0, 5, 7, b"")
d = umcub.describe(ev("tx", umcub.KIND_LINK, hello))
expect("describe: link frame", d.kind == "link" and d.node == 5 and d.text.startswith("HELLO") and "seq=7" in d.text,
       str(d))
d = umcub.describe(ev("rx", None, link.make_frame(link.T_ANNOUNCE, 0, 0xFFFE, 9, b"")))   # UDP / CAN: no kind
expect("describe: link frame on a packet transport", d.kind == "link" and d.text.startswith("ANNOUNCE"), str(d))
d = umcub.describe(ev("rx", umcub.KIND_LINK, link.make_frame(link.T_ANNOUNCE, 0, link.HOST_ADDR, 9, b"", src=6)))
expect("describe: a node's answer is that node's", d.node == 6, str(d))
smp_echo = bytes([2, 0, 0, 7, 0, 0, 3, 0]) + b"\xa1aedhey"           # write, group 0 (os), seq 3, command 0 (echo)
d = umcub.describe(ev("tx", umcub.KIND_SMP, smp_echo))
expect("describe: SMP request", (d.kind, d.node, d.text) == ("smp", None, "write os/echo seq 3, 15 B"), str(d))
d = umcub.describe(ev("rx", None, bytes([3, 0, 0, 2, 0, 1, 4, 1]) + b"\xa0\xa0"))  # write response, image/upload
expect("describe: SMP response on a packet transport", d.text == "write-rsp image/upload seq 4, 10 B", str(d))
d = umcub.describe(ev("tx", umcub.KIND_LITE, lite_frame("R")))
expect("describe: lite frame", d.kind == "lite" and d.text.startswith("R"), str(d))


# Lite upload: answers name the frame they answer ('?' for a damaged one).
class LiteDev:
    """A lite bootloader: answers every frame; `quirks` damages, delays or loses answers."""
    stream, timeout = False, 0.05

    def __init__(self, *quirks, kind=None):
        self.quirks, self.q, self.taken, self.sent, self.kind = set(quirks), [], 0, [], kind

    def answer(self, kind, rc):
        body = bytes([0xA6, ord(self.kind or kind), rc & 0xFF]) + struct.pack("<I", self.taken)
        self.q.append(body + struct.pack(">H", binascii.crc_hqx(body, 0)))

    def send(self, kind, f):
        k = chr(f[1])
        self.sent.append(k)
        if k == "D":
            if "damage" in self.quirks:
                self.quirks.discard("damage")
                return self.answer("?", -1)
            off = struct.unpack_from("<I", f, 2)[0]
            self.taken = off + len(f) - 8
            self.answer("d", 0)
        elif k == "E":
            if "damage_end" in self.quirks:
                self.quirks.discard("damage_end")
                self.quirks.add("ended")                # the repeat meets an upload that is not active
                return self.answer("?", -1)
            if "stale" in self.quirks:
                self.answer("d", 0)                 # the late answer to a repeated data frame
                return self.answer("e", -2)
            if "lose_end" in self.quirks:
                self.quirks.discard("lose_end")
                self.quirks.add("ended")
                return                              # finalized, the answer lost
            self.answer("e", -1 if "ended" in self.quirks else 0)
        else:
            self.answer(k.lower(), 0)

    def recv(self, kind, timeout):
        return self.q.pop(0) if self.q else None


data = bytes(range(256)) * 4
ld = LiteDev("damage")
umcub.lite.upload(ld, data, chunk=200)
expect("lite: a damaged frame is repeated, the upload goes on", ld.sent.count("D") == 7 and ld.taken == len(data),
       str(ld.sent))
expect("lite: a late data answer is not taken for the end frame's",
       code_of(lambda: umcub.lite.upload(LiteDev("stale"), data, chunk=512)) == "lite.end_refused")
expect("lite: the end frame's answer lost, the repeat refused: the outcome is unknown, not refused",
       code_of(lambda: umcub.lite.upload(LiteDev("lose_end"), data, chunk=512)) == "lite.end_unconfirmed")
expect("lite: a damaged end frame repeated and refused: refused (it never ended the upload)",
       code_of(lambda: umcub.lite.upload(LiteDev("damage_end"), data, chunk=512)) == "lite.end_refused")
expect("lite: answers of the old format ('k' for every frame) are not taken",
       code_of(lambda: umcub.lite.upload(LiteDev(kind="k"), data)) == "lite.no_answer")
d = umcub.describe(ev("rx", "text", b"ok valid\r\n"))
expect("describe: text", (d.kind, d.text) == ("text", "ok valid"), str(d))
d = umcub.describe(ev("rx", None, b"\x01\x02"))
expect("describe: unknown bytes", d.kind == "data" and d.text == "2 B", str(d))
import contextlib  # noqa: E402
import io  # noqa: E402

from umcub import cli_device  # noqa: E402

err = io.StringIO()
with contextlib.redirect_stderr(err):
    cli_device._trace(ev("tx", umcub.KIND_LINK, hello))
expect("umcub --trace prints the described line", " tx link node 5 HELLO" in err.getvalue() and hello[:8].hex() in
       err.getvalue(), err.getvalue())

# Tap: every payload and text command of a connection, plugins included; a failing tap does not stop the transfer.
events = []
with umcub.connect("loop:t", tap=events.append) as dev:
    dev.send(umcub.KIND_SMP, b"abc")
    dev.recv(umcub.KIND_SMP, 0.1)
    dev.recv(umcub.KIND_SMP, 0.0)                         # timeout: no event
expect("tap: tx and rx", [(e.direction, e.kind, e.payload, e.connection) for e in events] ==
       [("tx", umcub.KIND_SMP, b"abc", "loop:t"), ("rx", umcub.KIND_SMP, b"abc", "loop:t")], str(events))
events.clear()
with umcub.connect("loop:t", tap=events.append) as dev:          # a plugin inherits the packet text()
    answer = dev.text("i", 0.1)
expect("plugin text(): one packet each way", answer == "i", repr(answer))
expect("tap: a text command is one tx / rx pair", [(e.direction, e.kind, e.payload) for e in events] ==
       [("tx", "text", b"i"), ("rx", "text", b"i")], str(events))
c = umcub.open_connection("loop:t", tap=lambda ev: 1 / 0)
c.send(None, b"x")
expect("tap error kept, transfer goes on", isinstance(c.tap_error, ZeroDivisionError) and c.recv(None, 0) == b"x")

# A line being collected (serial, sniff) stays bounded; what may be the next frame's start is kept.
from umcub.connection import LINE_MAX, bound_line  # noqa: E402
expect("bound_line: short line kept", bound_line(b"\x05\x0bAB") == (b"\x05\x0bAB", False))
expect("bound_line: overlong garbage dropped", bound_line(b"x" * (LINE_MAX + 1)) == (b"", True))
expect("bound_line: the start of a frame after it kept",
       bound_line(b"x" * LINE_MAX + b"\x05\x0bAB") == (b"\x05\x0bAB", True))
expect("bound_line: a lone 0x05 at the end kept", bound_line(b"x" * LINE_MAX + b"\x05") == (b"\x05", True))

# Serial: Windows CH340 can deliver 0x05 just before the receive deadline and the rest in the next poll.
# Give the fake port a clock so that the split and timeouts are deterministic on any OS.
class TimedSerial:
    data = b""
    now = timeout = 0.0

    @property
    def in_waiting(self):
        return len(self.data)

    def read(self, size):
        if not self.data:
            self.now += self.timeout
        data, self.data = self.data[:size], self.data[size:]
        return data


fake_port = TimedSerial()
conn = umcub.connection
with patch.object(conn, "open_serial", return_value=fake_port), \
     patch.object(conn, "time", types.SimpleNamespace(monotonic=lambda: fake_port.now)):
    sc = conn.Serial("COM-test")
    g = link.make_frame(link.T_DATA, 0, link.HOST_ADDR, 1, bytes(24), src=7)
    wire = b"\x05\x0b" + base64.b64encode(g) + b"\n"
    for cut in (1, 2, len(wire) - 1):
        fake_port.data = wire[:cut]
        noise = sc.noise
        expect(f"serial: fragment at {cut} bytes is incomplete", sc.recv(umcub.KIND_LINK, 0.1) is None)
        expect("serial: a possible collision still prompts a discovery retry", sc.noise == noise + 1)
        noise = sc.noise
        expect("serial: quiet retry with an unchanged fragment is not new noise",
               sc.recv(umcub.KIND_LINK, 0.1) is None and sc.noise == noise)
        fake_port.data = wire[cut:]
        expect(f"serial: frame split across a positive receive timeout at {cut} bytes",
               sc.recv(umcub.KIND_LINK, 0.1) == g)

# Serial: a poll without waiting (timeout 0) takes what the OS already has, and keeps a line still arriving.
if sys.platform.startswith("linux"):
    import pty
    master, slave = pty.openpty()
    sc = umcub.open_connection(os.ttyname(slave))
    f = lite_frame("D", b"abc")
    os.write(master, b"\x05\x0c" + base64.b64encode(f) + b"\n" + b"\x05\x0c" + base64.b64encode(f)[:4])
    time.sleep(0.1)
    expect("serial: recv(timeout 0) reads what arrived", sc.recv(umcub.KIND_LITE, 0) == f)
    expect("serial: recv(timeout 0) keeps a line half there", sc.recv(umcub.KIND_LITE, 0) is None and sc.buf)
    # A line cut short by a collision (its newline lost) runs into the next one: 0x05 starts that one.
    sc.buf = b""
    noise = sc.noise
    g = link.make_frame(link.T_ANNOUNCE, 0, link.HOST_ADDR, 1, bytes(24), src=6)
    os.write(master, b"\x05\x0b" + base64.b64encode(g)[:10] + b"\x05\x0b" + base64.b64encode(g) + b"\n")
    expect("serial: the frame after a cut line", sc.recv(umcub.KIND_LINK, 0.5) == g)
    expect("serial: the cut line counted as noise", sc.noise == noise + 1, str(sc.noise - noise))
    os.write(master, b"text \x05 inside\n")
    sc.recv(umcub.KIND_LINK, 0.2)
    expect("serial: a text line with 0x05 (no frame start) kept whole", sc.lines[-1] == b"text \x05 inside",
           str(list(sc.lines)[-1:]))
    # Bytes without a newline (a stuck or noisy bus): the line being collected stays bounded, a frame after it counts.
    sc.buf, noise = b"", sc.noise
    for _ in range(4):
        os.write(master, b"x" * 4000)
        sc.recv(umcub.KIND_LINK, 0.1)
    expect("serial: a line without newline stays bounded", len(sc.buf) <= umcub.connection.LINE_MAX and
           sc.noise > noise, str(len(sc.buf)))
    os.write(master, b"\x05\x0b" + base64.b64encode(g) + b"\n")
    expect("serial: the frame after the overlong line", sc.recv(umcub.KIND_LINK, 0.5) == g)
    sc.close()
    os.close(master)
    os.close(slave)

# Sniffer on a pseudo terminal: link frames and a raw line, stops on the event.
if sys.platform.startswith("linux"):
    master, slave = pty.openpty()
    got, stop = [], threading.Event()
    th = threading.Thread(target=link.sniff, args=(os.ttyname(slave), got.append), kwargs=dict(raw=True, stop=stop))
    th.start()
    time.sleep(0.3)
    f = link.make_frame(link.T_HELLO, 0, 5, 1, b"")
    os.write(master, b"\x05\x0b" + base64.b64encode(f) + b"\nnoise line\n")
    os.write(master, b"\x05\x0b" + base64.b64encode(f)[:7] + b"\x05\x0b" + base64.b64encode(f) + b"\n")   # one cut short
    for _ in range(50):
        if len(got) >= 4:
            break
        time.sleep(0.05)
    stop.set()
    th.join(2)
    expect("sniff: stops on the event", not th.is_alive())
    expect("sniff: link frame parsed", got and got[0].frame and got[0].frame["dst"] == 5 and got[0].data == f,
           str(got[:1]))
    expect("sniff: raw line", len(got) > 1 and got[1].frame is None and got[1].text.startswith("raw "), str(got[1:]))
    expect("sniff: a cut line raw, the frame after it parsed", len(got) == 4 and got[2].frame is None and
           got[3].frame and got[3].data == f, str(got[2:]))
    os.close(master)
    os.close(slave)
raises("sniff: port that does not exist", lambda: link.sniff("/dev/umcub-no-such-port", print), text="umcub-no-such-port")


# flash(): board type check, upload, check without readback (verify, else hash), mark, reset; SMP and lite faked.
def image_bytes(board_type=None, encrypted=False, payload=b"\x11" * 64, unprot_board_type=None):
    """A signed image as imgtool lays it out: the board type in the protected TLV area, the hash in the other."""
    tlvs = struct.pack("<HH", 0x10, 32) + hashlib.sha256(payload).digest()
    if unprot_board_type is not None:
        tlvs += struct.pack("<HHI", 0xA0, 4, unprot_board_type)
    prot = b""
    if board_type is not None:
        bt = struct.pack("<HHI", 0xA0, 4, board_type)
        prot = struct.pack("<HH", 0x6908, 4 + len(bt)) + bt
    hdr = struct.pack("<IIHHIIBBHI", 0x96F3B83D, 0, 32, len(prot), len(payload), 0x04 if encrypted else 0, 1, 2, 3, 0)
    return hdr.ljust(32, b"\0") + payload + prot + struct.pack("<HH", 0x6907, 4 + len(tlvs)) + tlvs


def signed_image(board_type=None, encrypted=False, payload=b"\x11" * 64):
    return umcub.Image(image_bytes(board_type, encrypted, payload))


NOT_SUPPORTED = DeviceError(rc=umcub.smp.InspectErr.ENOTSUP, code="smp.device", reason="not supported")


class FakeSmp:
    """Records the calls; verify / hash answer with `answers` (an exception is raised)."""
    calls, answers = [], {}

    def __init__(self, dev):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def _answer(self, what):
        a = FakeSmp.answers[what]
        if isinstance(a, Exception):
            raise a
        return a

    def upload(self, data, image=0, progress=None, cancel=None):
        FakeSmp.calls.append(("upload", image, cancel))
        if progress:
            progress(len(data), len(data))

    def verify(self, image, slot):
        FakeSmp.calls.append(("verify", image, slot))
        return self._answer("verify")

    def hash(self, image, slot, off=0, length=0):
        FakeSmp.calls.append(("hash", image, slot, off, length))
        return self._answer("hash")                     # (SHA-256, length) as the device answers

    def mark(self, image_hash, permanent=False):
        FakeSmp.calls.append(("mark", image_hash, permanent))

    def reset(self):
        FakeSmp.calls.append(("reset",))


RealSmp = umcub.smp.Smp
umcub.smp.Smp = FakeSmp
lite_calls = []
umcub.lite.upload = lambda *a, **kw: lite_calls.append(("upload", a[1:], kw))
umcub.lite.reset = lambda dev: lite_calls.append(("reset",))
dev = types.SimpleNamespace(identity={"board_type": 0x46103001})
img = signed_image(0x46103001)


def flash(answers, *args, image_=img, **kw):
    FakeSmp.calls, FakeSmp.answers = [], answers
    return umcub.flash(dev, image_, *args, **kw)


done = []
expect("flash: verified by the device", flash({"verify": True}, progress=lambda d, t: done.append((d, t))) == "verify"
       and FakeSmp.calls == [("upload", 0, None), ("verify", 0, 0)] and done == [(img.size, img.size)],
       str(FakeSmp.calls))
expect("flash: no verify, the hash matches",
       flash({"verify": NOT_SUPPORTED, "hash": (hashlib.sha256(img.data).digest(), img.size)}) == "hash"
       and FakeSmp.calls[-1] == ("hash", 0, 0, 0, 0), str(FakeSmp.calls))
padded = umcub.Image(img.data + b"\xff" * 512)      # `umcub image sign --pad`: erased bytes up to the trailer
expect("flash: padded image, the device hashes up to the end of the TLVs",
       flash({"verify": NOT_SUPPORTED, "hash": (hashlib.sha256(img.data).digest(), img.size)}, image_=padded) == "hash",
       str(FakeSmp.calls))
expect("flash: the device's hash length differs: mismatch",
       code_of(lambda: flash({"verify": NOT_SUPPORTED, "hash": (hashlib.sha256(img.data[:-4]).digest(), img.size - 4)}))
       == "flash.hash_mismatch")
expect("flash: neither verify nor hash: not checked", flash({"verify": NOT_SUPPORTED, "hash": NOT_SUPPORTED}) is None)
for answers, code in (({"verify": False}, "flash.invalid"),
                      ({"verify": NOT_SUPPORTED, "hash": (b"\0" * 32, img.size)}, "flash.hash_mismatch")):
    try:
        flash(answers, reset=True)
        expect(f"flash: {code}", False, "- no error")
    except umcub.UmcubError as err:
        expect(f"flash: {code}, no reset", err.code == code and ("reset",) not in FakeSmp.calls,
               f"{err.code} {FakeSmp.calls}")
enc = signed_image(0x46103001, encrypted=True)
expect("flash: encrypted image in the primary slot is not hashed (decrypted there)",
       flash({"verify": NOT_SUPPORTED, "hash": (b"\0" * 32, enc.size)}, image_=enc) is None
       and not any(c[0] == "hash" for c in FakeSmp.calls), str(FakeSmp.calls))
cancel = threading.Event()
expect("flash: secondary slot, test boot, reset",
       flash({"verify": True}, slot="secondary", test=True, reset=True, cancel=cancel) == "verify"
       and FakeSmp.calls == [("upload", 2, cancel), ("verify", 0, 1), ("mark", img.hash, False), ("reset",)],
       str(FakeSmp.calls))
expect("flash: image 1 primary slot (direct upload)", flash({"verify": True}, image=1, slot="primary") == "verify"
       and FakeSmp.calls == [("upload", 3, None), ("verify", 1, 0)], str(FakeSmp.calls))
for kw in (dict(test=True), dict(permanent=True, slot="primary")):
    try:
        flash({"verify": True}, **kw)
        expect(f"flash {kw}: refused", False)
    except umcub.UmcubError as err:
        expect(f"flash {kw}: refused before the upload", err.code == "flash.mark_needs_secondary"
               and not FakeSmp.calls, f"{err.code} {FakeSmp.calls}")
try:
    flash({"verify": True}, image_=signed_image(0x46411001))
    expect("flash: wrong board type refused", False)
except umcub.UmcubError as err:
    expect("flash: wrong board type refused before the upload", err.code == "image.board_type" and not FakeSmp.calls)
expect("flash: lite, secondary slot, permanent, reset: not checked",
       flash({}, protocol="lite", slot="secondary", permanent=True, reset=True, chunk=64, cancel=cancel) is None
       and lite_calls == [("upload", (img.data, 0, 1, False, True, 64, None, cancel), {}), ("reset",)]
       and not FakeSmp.calls, str(lite_calls))

# Readback: every answer must be the requested block (offset, 1..len bytes), else the dump would be wrong or loop.
def readback(answers, total=200):
    s = RealSmp.__new__(RealSmp)
    reqs = []
    def request(r):
        reqs.append((r.off, r.len))
        a = answers(r.off, r.len)
        return types.SimpleNamespace(off=a[0], data=a[1])
    s.request = request
    s.hash = lambda image, slot: (b"", total)
    return s.read(0, 0), reqs


blob = bytes(range(200))
got, _ = readback(lambda off, n: (off, blob[off:off + n]))
expect("readback: blocks in order", got == blob)
for what, answer in (("another offset", lambda off, n: (off + 1, blob[off:off + n])),
                     ("empty block", lambda off, n: (off, b"")),
                     ("more than asked", lambda off, n: (off, blob[off:off + n] + b"x"))):
    expect(f"readback: {what} refused", code_of(lambda: readback(answer)) == "smp.bad_read")


@contextlib.contextmanager
def _modules(fakes):
    """sys.modules entries replaced for the block, then put back."""
    saved = {k: sys.modules.get(k) for k in fakes}
    sys.modules.update(fakes)
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


# Windows: pyusb must load the libusb DLL the libusb1 package ships (its own search found one that crashed the
# candleLight / gs_usb driver); elsewhere nothing changes.
import umcub.adapter as _ad  # noqa: E402
_calls = []
_fake_lb = types.SimpleNamespace(get_backend=lambda find_library=None: _calls.append(find_library("usb-1.0")))
_fake_usb1 = types.SimpleNamespace(__file__=str(tmp / "usb1" / "__init__.py"))
(tmp / "usb1").mkdir(exist_ok=True)
(tmp / "usb1" / "libusb-1.0.dll").write_bytes(b"")
with _modules({"usb1": _fake_usb1, "usb": types.ModuleType("usb"), "usb.backend": types.ModuleType("usb.backend"),
               "usb.backend.libusb1": _fake_lb}):
    _ad.prime_libusb(platform="linux")
    expect("libusb: nothing done off Windows", _calls == [], str(_calls))
    _ad.prime_libusb(platform="win32")
    expect("libusb: Windows loads the DLL of the libusb1 package",
           _calls == [str(tmp / "usb1" / "libusb-1.0.dll")], str(_calls))


# candleLight / gs_usb adapters outside Linux (python-can does not list them): one per device found, by index.
_gs = types.ModuleType("gs_usb.gs_usb")
_gs.GsUsb = types.SimpleNamespace(scan=lambda: [types.SimpleNamespace(
    serial_number="2067339236", gs_usb=types.SimpleNamespace(idVendor=0x1209, idProduct=0x2323))])
with _modules({"gs_usb": types.ModuleType("gs_usb"), "gs_usb.gs_usb": _gs}):
    got = _ad.gs_usb_adapters(platform="win32")
    expect("gs_usb adapters on Windows", [(a.spec, a.scheme) for a in got] == [("can:gs_usb:0", "can")]
           and (got[0].vid, got[0].pid, got[0].serial_number) == (0x1209, 0x2323, "2067339236"), str(got))
    expect("gs_usb adapters on Linux: SocketCAN lists them", _ad.gs_usb_adapters(platform="linux") == [])


# Board names: JSON files merge (the later one wins), a new load replaces the catalog; shown wherever a board type is.
(tmp / "names1.json").write_text('{"0x46103001": "Blue Pill", "0x00000007": "old name"}')
(tmp / "names2.json").write_text('{"0x00000007": "Pump controller", "0X46411001": "Black Pill"}')
got = umcub.load_board_names(tmp / "names1.json", tmp / "names2.json")
expect("board names: merged, later wins",
       got == {0x46103001: "Blue Pill", 7: "Pump controller", 0x46411001: "Black Pill"}, str(got))
expect("board label: name", umcub.board_label(0x46103001) == "0x46103001 (Blue Pill)", umcub.board_label(0x46103001))
expect("board label: unknown stays hex", umcub.board_label(0x12345678) == "0x12345678")
ident = dict(addr=5, uid="00" * 12, board_type=0x46103001, board_rev=1, link=1, enc=False, closed=False,
             version="1.0.0")
expect("discover / info line with the name", "board 0x46103001 (Blue Pill)" in link.describe_identity(ident),
       link.describe_identity(ident))
# SECURE: board revision and version are not in ANNOUNCE / CHALLENGE, the session reads them (cmd i)
payload = b"\x11" * 12 + struct.pack("<HIH", 5, 0x46103001, 0) + bytes([link.SECURE | link.ANNOUNCE_ENC, 0, 0, 0])
hid = link.identity(payload)
expect("SECURE identity: board revision and version hidden", hid["board_rev"] is None and hid["version"] is None,
       str(hid))
expect("SECURE identity line: hidden", "rev hidden" in link.describe_identity(hid) and
       "umcub hidden" in link.describe_identity(hid), link.describe_identity(hid))
expect("SECURE frame line: hidden", "rev hidden" in link.describe_frame(
    link.make_frame(link.T_ANNOUNCE, 0, link.HOST_ADDR, 1, payload, src=5)))
shown = link.identity(payload[:20] + bytes([1, 0, 0, 0]))
expect("ADDRESSED identity: zeros are values", shown["board_rev"] == 0 and shown["version"] == "0.0.0", str(shown))


class _InfoDev:
    def __init__(self, answer):
        self.identity, self.answer, self.timeout = dict(hid), answer, 3.0

    def text(self, cmd, wait=1.0):
        return self.answer if cmd == "i" else ""


d = _InfoDev("umcub 1.1.0 bluepill_f103c8 overwrite images 1\nboard type 0x46103001 rev 3 node 5\n")
umcub.device.session_identity(d)
expect("session identity: board revision and version from cmd i",
       d.identity["board_rev"] == 3 and d.identity["version"] == "1.1.0", str(d.identity))
d = _InfoDev("")
umcub.device.session_identity(d)
expect("session identity: no answer leaves them hidden", d.identity["version"] is None, str(d.identity))
d = _InfoDev("umcub 1.1.0 x overwrite images 1\nboard type 0x46103001 rev 3 node 5\n")
d.identity["enc"] = False
umcub.device.session_identity(d)
expect("session identity without encryption: not asked (the answer would cross the bus in clear text)",
       d.identity["version"] is None, str(d.identity))

# NLIP: a start line too short for the length field, then a good packet; a line without an end, then a good packet
good_pkt = umcub.nlip.nlip_encode(b"\x00" * 8 + b"\xa0")
dec = umcub.nlip.NlipDecoder()
for start in (b"\x06\x09\n", b"\x06\x09AA==\n"):
    try:
        got = dec.feed(start + good_pkt)
    except Exception as e:                  # noqa: BLE001 - any exception is the failure here
        got = e
    expect(f"NLIP: start line {start!r}, then a packet: decoded", got == [bytearray(b"\x00" * 8 + b"\xa0")], repr(got))
dec = umcub.nlip.NlipDecoder()
dec.feed(b"x" * 100_000)
expect("NLIP: a line without an end stays bounded", len(dec.line) <= umcub.connection.LINE_MAX, len(dec.line))
expect("NLIP: then a packet: decoded", dec.feed(b"\n" + good_pkt) == [bytearray(b"\x00" * 8 + b"\xa0")])
raises("board type mismatch with names", lambda: signed_image(7).check_board(0x46103001),
       text="board type 0x00000007 (Pump controller), the device is 0x46103001 (Blue Pill)")
# A file cut short inside its TLV area: refused, not a hash of a few bytes taken as the image's.
whole = signed_image().data
for cut in (1, 20, 36, 40, 60):                             # 40: the TLV area's own header gone, 60: into the body
    got = code_of(lambda: umcub.Image(whole[:-cut]))
    want = "image.truncated"
    expect(f"image cut {cut} bytes short: refused", got == want, str(got))
# The TLV areas as MCUboot reads them: the board type only from the protected one (the bootloader checks only that
# one), the protected area's size as the header states it, areas ending exactly with their last TLV.
expect("board type only in the unprotected area: none", umcub.Image(image_bytes(unprot_board_type=7)).board_type
       is None)
expect("board type in the protected area", umcub.Image(image_bytes(7, unprot_board_type=9)).board_type == 7)
good = image_bytes(7)             # header 32, payload 64, protected area 12 (at 96), unprotected area 40 (at 108)


def patched(data, off, fmt, *values):
    data = bytearray(data)
    struct.pack_into(fmt, data, off, *values)
    return bytes(data)


malformed = {"a protected area the header does not state": patched(good, 10, "<H", 0),
             "the header states another protected size": patched(good, 10, "<H", 16),
             "bytes left after the last TLV": patched(good, 110, "<H", 42) + b"\0\0",
             "no unprotected area after the protected one": good[:108] + b"\0" * 40}
for what, data in malformed.items():
    got = code_of(lambda: umcub.Image(data))
    expect(f"image: {what}: refused", got == "image.truncated", str(got))
# A header size below MCUboot's (32), the TLV areas still where the image size says: MCUboot refuses it, so does Image
short_hdr = patched(good, 8, "<HHI", 16, 12, 64 + 16)
expect("image: header size below 32: refused", code_of(lambda: umcub.Image(short_hdr)) == "image.bad_header",
       str(code_of(lambda: umcub.Image(short_hdr))))
raises("image without board type: device name", lambda: signed_image().check_board(0x46103001),
       text="the device is 0x46103001 (Blue Pill)")
expect("a new load replaces the catalog", umcub.load_board_names(tmp / "names2.json") == {7: "Pump controller",
       0x46411001: "Black Pill"} and umcub.board_label(0x46103001) == "0x46103001")
for name, text in (("bad.json", "{"), ("list.json", "[1]"), ("key.json", '{"pump": "x"}'), ("value.json", '{"7": 7}')):
    (tmp / name).write_text(text)
    try:
        umcub.load_board_names(tmp / name)
        expect(f"board names {name}: refused", False)
    except umcub.UmcubError as err:
        expect(f"board names {name}: names.invalid with the path", err.code == "names.invalid" and name in str(err),
               f"{err.code} {err}")
raises("board names: missing file", lambda: umcub.load_board_names(tmp / "none.json"), text="none.json")
expect("a failed load keeps the catalog", umcub.board_label(7) == "0x00000007 (Pump controller)")
umcub.load_board_names()

# Which connections may run at once: a serial port one at a time (a shared bus, half duplex), CAN and UDP together;
# a plugin says so when it registers (default: one at a time per target).
umcub.register_transport("par", lambda target, node: None, description="parallel test", parallel=True)
for spec, key in (("/dev/ttyUSB1", "serial:/dev/ttyUSB1"), ("serial:/dev/ttyUSB1,baud=9600", "serial:/dev/ttyUSB1"),
                  ("COM3", "serial:COM3"), ("192.168.1.5", None), ("udp:10.0.0.255,port=1337", None),
                  ("can:socketcan:can0", None), ("can:pcan:PCAN_USBBUS1,bitrate=250000", None), ("loop:t", "loop:t"),
                  ("par:x", None)):
    expect(f"exclusive_key({spec})", umcub.exclusive_key(spec) == key, repr(umcub.exclusive_key(spec)))

# CAN: the connections of one channel share one python-can bus (single-handle drivers), each with its node's IDs.
try:
    import can
    import isotp
    from umcub.connection import CAN_RX, CAN_TX
    peer = can.Bus(interface="virtual", channel="umcub-test")
    echo = {}
    for n in (1, 2):    # the devices' side: receive on the host's TX id, answer on its RX id
        echo[n] = isotp.NotifierBasedCanStack(peer, can.Notifier(peer, []) if n == 1 else echo[1].notifier,
                                              address=isotp.Address(isotp.AddressingMode.Normal_11bits,
                                                                    txid=CAN_RX + n, rxid=CAN_TX + n),
                                              params={"tx_padding": 0xCC, "blocking_send": False})
        echo[n].start()
    a = umcub.open_connection("can:virtual:umcub-test", node=1)
    b = umcub.open_connection("can:virtual:umcub-test", node=2)
    expect("CAN: one bus per channel", a.shared.bus is b.shared.bus)
    a.send(None, b"to node 1 " * 3)
    b.send(None, b"to node 2 " * 3)
    got = {n: echo[n].recv(block=True, timeout=2) for n in (1, 2)}
    expect("CAN: each node's IDs", got == {1: b"to node 1 " * 3, 2: b"to node 2 " * 3}, repr(got))
    echo[2].send(b"answer of 2")
    expect("CAN: answers reach their connection", b.recv(None, 2) == b"answer of 2" and a.recv(None, 0.2) is None)
    a.close()
    echo[2].send(b"still open")
    expect("CAN: the bus stays open for the other node", b.recv(None, 2) == b"still open")
    raises("CAN: the same channel with other settings", lambda: umcub.open_connection(
        "can:virtual:umcub-test,bitrate=250000", node=3), text="other settings")
    b.close()
    c = umcub.open_connection("can:virtual:umcub-test,bitrate=250000", node=3)
    expect("CAN: closed with its last connection (new settings take)", c.shared.bus is not b.shared.bus)
    c.close()
    with can_bus("can:virtual:umcub-test") as held:          # discover() keeps the channel open between probes
        d = umcub.open_connection("can:virtual:umcub-test", node=4)
        d.close()
        e = umcub.open_connection("can:virtual:umcub-test", node=5)
        expect("CAN: a held channel is not closed and reopened", e.shared is held)
        e.close()
    raises("CAN: can_bus of a non-CAN device string", lambda: can_bus("/dev/ttyUSB0").__enter__(), text="CAN")
    for n in (1, 2):
        echo[n].stop()
    echo[1].notifier.stop()
    peer.shutdown()
except ImportError as err:
    print(f"skip CAN bus tests: {err}")

expect("link mode names exported", umcub.LINK_NAMES == {0: "plain", 1: "addressed", 2: "secure"})


# Failures of the transports and the files are UmcubError with a code, never a bare Python exception.
from umcub import connection as connmod, keys as keysmod, sign as signmod  # noqa: E402

opt = {"bitrate": int, "fd": bool}
expect("device string: a bad option value", code_of(lambda: connmod._options(["bitrate=abc"], opt)) == "spec.value")
expect("device string: a flag's value counts",
       [connmod._options([f], opt)["fd"] for f in ("fd", "fd=1", "fd=yes", "fd=0", "fd=false", "fd=off")]
       == [True, True, True, False, False, False])
expect("device string: a flag with a bad value", code_of(lambda: connmod._options(["fd=maybe"], opt)) == "spec.value")
expect("UDP: a host name that does not resolve", code_of(lambda: connmod._open_udp("no-such-host.invalid", None))
       == "udp.open")
ra, rb = socket.socketpair()
rb.send(b"x")                                   # readable, but the read fails as on Windows after ICMP unreachable


class ResetSock:
    fileno = ra.fileno

    def recv(self, n):
        raise ConnectionResetError(10054, "reset")

    def sendto(self, data, addr):
        raise OSError(101, "Network is unreachable")

    def close(self):
        pass


u = Udp("127.0.0.1")
u.s.close()
u.s = ResetSock()
expect("UDP: a reset (port unreachable) is no answer", u.recv(None, 0.1) is None)
expect("UDP: a send that fails", code_of(lambda: u.send(None, b"x")) == "udp.io")
ra.close()
rb.close()
if sys.platform.startswith("linux"):
    master, slave = pty.openpty()
    sc = umcub.open_connection(os.ttyname(slave))
    expect("serial: writes have a timeout (a device that stops reading)", sc.s.write_timeout is not None)
    os.close(master)                            # the adapter is gone
    expect("serial: a port gone while reading", code_of(lambda: sc.recv(umcub.KIND_LITE, 0.2)) == "serial.io")
    sc.close()
    os.close(slave)
p384 = tmp / "p384.pem"
p384.write_bytes(ec.generate_private_key(ec.SECP384R1()).private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
expect("link key of another curve", code_of(lambda: link.load_key(p384, True)) == "key.curve")
expect("key file of another curve", code_of(lambda: keysmod.load(p384)) == "key.curve")
expect("key file that is not PEM", code_of(lambda: keysmod.load(junk)) == "key.invalid")
expect("sign: an input that does not exist", code_of(lambda: signmod.load_segments(tmp / "none.elf")) == "file.read")
saved_can = sys.modules.get("can")
sys.modules["can"] = None                       # python-can not installed
expect("CAN: python-can missing", code_of(lambda: connmod._SharedBus(("virtual", "x"), (500000, False, 2000000)))
       == "can.open")
if saved_can is None:
    del sys.modules["can"]
else:
    sys.modules["can"] = saved_can


# SMP transport: a request without an answer is sent again, but not the first upload chunk (the device erases the
# slot for up to 40 s, and a repeat would start the upload, and the erase, again).
import asyncio  # noqa: E402


class SilentDev:
    stream, mtu, timeout, name = False, 512, 0.05, "silent"

    def __init__(self):
        self.sent = 0

    def send(self, kind, data):
        self.sent += 1

    def recv(self, kind, timeout):
        time.sleep(timeout)
        return None


def sends(packet):
    sd = SilentDev()
    try:
        asyncio.run(asyncio.wait_for(umcub.smp.Transport(sd).send_and_receive(packet), 0.4))
    except TimeoutError:
        pass
    return sd.sent


first_chunk = bytes([2, 0, 0, 11, 0, 1, 5, 1]) + b"\xa2\x63len\x19\x10\x00\x63off\x00"    # image upload, off 0
expect("SMP: a request without an answer is sent again", sends(bytes([0, 0, 0, 1, 0, 0, 6, 0]) + b"\xa0") > 2)
expect("SMP: the first upload chunk is not sent again while the device erases", sends(first_chunk) == 1)


# hello(): who answers, and whether a SECURE session can be skipped.
class BusConn:
    """A link bus: the frames queued in `rx` arrive in order after a send."""

    def __init__(self, *frames):
        self.rx, self.noise = list(frames), 0

    def send(self, kind, f):
        pass

    def recv(self, kind, timeout):
        return self.rx.pop(0) if self.rx else None


def announce(src, mode=1, uid=b"\x11" * 12, closed=False, short=False):
    p = uid + struct.pack("<HIH", src, 0x46103001, 1) + bytes([mode | (link.ANNOUNCE_CLOSED if closed else 0), 1, 0, 0])
    return link.make_frame(link.T_ANNOUNCE, 0, link.HOST_ADDR, 1, p[:20] if short else p, src=src)


# --- host library 0.5.3 ---------------------------------------------------------------------------------------------
# DISCOVER lists the UIDs found so far: no more than fit the device's largest packet (MTU 512: 42 UIDs).
class SentConn(BusConn):
    mtu = 512

    def __init__(self, *frames):
        super().__init__(*frames)
        self.sent = []

    def send(self, kind, f):
        self.sent.append(f)


many = [announce(100 + i, uid=bytes([i]) * 12) for i in range(60)]
sc = SentConn(*many)
link.Link(sc).discover(rounds=2, slots=1, slot_ms=1)
expect("discover: the known UIDs fit the MTU", max(len(f) - link.HDR for f in sc.sent) <= 512, str([len(f) for f in sc.sent]))
# Two operations on the same CAN node must take turns; other nodes of the channel run in parallel.
k = umcub.connection.exclusive_key("can:virtual:x", node=5)
expect("exclusive_key: a CAN node", k == "can:virtual:x:5", str(k))
expect("exclusive_key: CAN without a node: parallel", umcub.connection.exclusive_key("can:virtual:x") is None)
# A tap for a connection the program opened itself is not silently dropped.
with umcub.open_connection("loop:t") as oc:
    expect("connect(Connection, tap=...): refused",
           code_of(lambda: umcub.connect(oc, tap=lambda e: None)) == "tap.open_connection")
# --- host library 0.6.1 (re-audit 2026-11-20) ----------------------------------------------------------------------
# SECURE (keys given) without its session - a re-handshake failed, the caller goes on - never sends or takes DATA in
# the clear; the Device runs the handshake again first.
sc = SentConn()
sec = link.Link(sc, addr=5, admin_key="a.pem", device_key="d.pem")
expect("SECURE without a session: DATA not sent", code_of(lambda: sec.send_data(b"x")) == "link.no_session" and not sc.sent)
expect("SECURE without a session: DATA not taken",
       code_of(lambda: link.Link(SentConn(link.make_frame(link.T_DATA, 0, link.HOST_ADDR, 2, b"forged", src=5)), addr=5,
                                 admin_key="a.pem", device_key="d.pem").recv_data(0.1)) == "link.no_session")
tries = []


def failing_hello():
    tries.append(1)
    raise umcub.LinkError(code="link.no_hello")


sec.hello = failing_hello
dev = umcub.Device(sc, sec)
expect("Device: SECURE without a session runs the handshake again",
       code_of(lambda: dev.send(umcub.KIND_SMP, b"x")) == "link.no_hello" and tries and not sc.sent)
expect("Device: still no DATA after a second failed handshake",
       code_of(lambda: dev.send(umcub.KIND_SMP, b"x")) == "link.no_hello" and len(tries) == 2 and not sc.sent)
# A zero wait still takes what is queued: two late DATA frames are both drained (lite clears late answers so).
two = link.Link(BusConn(*(link.make_frame(link.T_DATA, 0, link.HOST_ADDR, n, b"late", src=5) for n in (2, 3))), addr=5)
expect("recv_data(0): queued frames returned", [two.recv_data(0), two.recv_data(0), two.recv_data(0)] == [b"late", b"late", None])
# A lite request after a failed handshake runs the handshake again too (its drain of late answers takes nothing).
dev2 = umcub.Device(SentConn(), link.Link(SentConn(), addr=5, admin_key="a.pem", device_key="d.pem"))
tries.clear()
dev2.link.hello = failing_hello
expect("lite after a failed handshake: the handshake again",
       code_of(lambda: umcub.lite.request(dev2, umcub.lite.frame("P"), timeout=0.1)) == "link.no_hello" and tries)
# Link.send() itself (not only send_data) keeps DATA inside the session.
sc3 = SentConn()
expect("Link.send(DATA) without a session: refused",
       code_of(lambda: link.Link(sc3, addr=5, admin_key="a.pem", device_key="d.pem").send(link.T_DATA, b"x"))
       == "link.no_session" and not sc3.sent)


# A failed hello() pins nothing: the UID of an answer whose handshake did not complete is not kept for the next one.
def challenge(src, uid):
    p = uid + struct.pack("<HIH", src, 0x46103001, 1) + bytes([2, 1, 0, 0]) + bytes(32)
    return link.make_frame(link.T_CHALLENGE, 0, link.HOST_ADDR, 1, p, src=src)


unpinned = link.Link(BusConn(challenge(5, b"\x44" * 12), announce(5, uid=b"\x55" * 12)), addr=5)
expect("hello: a SECURE answer without keys fails", code_of(unpinned.hello) == "link.keys_needed")
expect("hello after a failed one: another UID is no error", unpinned.hello()["uid"] == "55" * 12)
expect("discover's view: the failed answer's identity is still seen", unpinned.seen["uid"] == "55" * 12)
# Another controller at the address of the first one (a shared product key would let it authenticate) is refused.
pin = link.Link(BusConn(announce(5, uid=b"\x11" * 12), announce(5, uid=b"\x22" * 12)), addr=5)
pin.hello()
expect("hello again: another UID at the same address refused", code_of(pin.hello) == "link.other_device")


# A bus full of other frames does not keep a receive past its deadline.
class Flood(BusConn):
    def recv(self, kind, timeout):
        return announce(9)


t0 = time.monotonic()
expect("hello on a flooded bus ends at its deadline",
       code_of(link.Link(Flood(), addr=5, timeout=0.2).hello) == "link.no_hello" and time.monotonic() - t0 < 1.0,
       f"{time.monotonic() - t0:.1f} s")
class Forged(BusConn):
    def recv(self, kind, timeout):
        return link.make_frame(link.T_DATA, 0, link.HOST_ADDR, 9, b"forged", src=5)     # no valid MAC


class OtherUid(BusConn):
    def recv(self, kind, timeout):
        return announce(7, uid=b"\x33" * 12)


forged = link.Link(Forged(), addr=5, admin_key="a.pem", device_key="d.pem")
forged.session = link.Session(bytes(96))
t0 = time.monotonic()
expect("recv_data: forged DATA from the peer do not keep it past its deadline",
       forged.recv_data(0.2) is None and time.monotonic() - t0 < 1.0, f"{time.monotonic() - t0:.1f} s")
t0 = time.monotonic()
expect("hello by UID: other devices' answers do not keep it past its deadline",
       code_of(link.Link(OtherUid(), uid="11" * 12, timeout=0.2).hello) == "link.no_hello"
       and time.monotonic() - t0 < 1.0, f"{time.monotonic() - t0:.1f} s")
t0 = time.monotonic()
expect("recv_data on a flooded bus ends at its deadline",
       link.Link(Flood(), addr=5).recv_data(0.2) is None and time.monotonic() - t0 < 1.0, f"{time.monotonic() - t0:.1f} s")
# serve --udp-listen with a SECURE session binds the address it checked (a host name resolving to loopback for the
# check and to another address for bind() must not open the session to the network).
class ServeSock:
    bound = []

    def __init__(self, *a):
        pass

    def bind(self, addr):
        ServeSock.bound.append(addr[0])
        raise OSError("stop here")


answers = iter(["127.0.0.1", "10.1.2.3"])
real_resolve, real_socket = socket.gethostbyname, cli_device.socket.socket
socket.gethostbyname = lambda host: next(answers)
cli_device.socket.socket = ServeSock
try:
    sdev = type("D", (), {"identity": {"addr": 1, "uid": "00" * 12, "link": 2, "enc": True}})()
    try:
        cli_device.cmd_serve(sdev, type("A", (), {"udp_listen": "myhost:5000", "timeout": 1.0})())
    except OSError:
        pass                                    # the stand-in socket stops after bind()
finally:
    socket.gethostbyname, cli_device.socket.socket = real_resolve, real_socket
expect("serve: binds the checked address", ServeSock.bound == ["127.0.0.1"], str(ServeSock.bound))
# Generated C files with a private key are readable by the owner only (umcub keys c / host-c).
with tempfile.TemporaryDirectory() as kd:
    out = Path(kd) / "keys.c"
    old_umask = os.umask(0o022)
    try:
        umcub.keys.write_if_changed(out, umcub.keys.device_c(KEYS / "dev-device-p256.pem", KEYS / "dev-admin-p256.pem"),
                                    private=True)
    finally:
        os.umask(old_umask)
    expect("a C file with a private key: mode 0600", oct(out.stat().st_mode & 0o777), "0o600")
# The build's device key for encrypted images (cmake/umcub_keys_wrap.cmake, MODE enc) takes imgtool's dump in memory:
# no intermediate file with the private key, the result owner-only.
with tempfile.TemporaryDirectory() as kd:
    out = Path(kd) / "enc_key.c"
    old_umask = os.umask(0o022)
    try:
        r = subprocess.run(["cmake", "-DMODE=enc", f"-DIMGTOOL={Path(sys.executable).parent / 'imgtool'}",
                            f"-DKEY={KEYS / 'dev-device-p256.pem'}", f"-DOUT={out}", "-P",
                            str(KEYS.parents[1] / "cmake/umcub_keys_wrap.cmake")], capture_output=True, text=True)
    finally:
        os.umask(old_umask)
    expect("enc key wrap: the key in it", r.returncode == 0 and "enc_priv_key[] = {" in out.read_text(), r.stderr[-300:])
    expect("enc key wrap: no other file, mode 0600 (POSIX: Windows keeps no mode bits)",
           [p.name for p in Path(kd).iterdir()] == ["enc_key.c"]
           and (os.name != "posix" or oct(out.stat().st_mode & 0o777) == "0o600"), str(list(Path(kd).iterdir())))

lk = link.Link(BusConn(announce(5)), addr=5, admin_key=KEYS / "dev-admin-p256.pem",
               device_key=KEYS / "dev-device-p256.pem")
c = code_of(lk.hello)
expect("keys given, the device answers without a challenge: no unprotected session", c == "link.not_secure", str(c))
expect("keys given, a SECURE device without RDP: closed", code_of(link.Link(
    BusConn(announce(5, mode=2, closed=True)), addr=5, admin_key="a", device_key="d").hello) == "link.closed")
lk = link.Link(BusConn(announce(6), announce(5)), addr=5)
expect("hello by address: another node's late ANNOUNCE is not taken", lk.hello()["addr"] == 5 and lk.peer == 5)
lk = link.Link(BusConn(announce(6, uid=b"\x22" * 12), announce(7)), uid="11" * 12)
expect("hello by UID: another device's ANNOUNCE is not taken", lk.hello()["uid"] == "11" * 12 and lk.peer == 7)
expect("an ANNOUNCE too short for an identity: no answer, not a TypeError",
       code_of(link.Link(BusConn(announce(5, short=True)), addr=5).hello) == "link.no_hello")
lk = link.Link(BusConn(), addr=5)
lk.session = object()
code_of(lk.hello)
expect("a failed hello drops the old session's keys", lk.session is None)


class SessionLink:
    session, ident, secure = True, None, True

    def __init__(self):
        self.hellos = 0

    def hello(self):
        self.hellos += 1

    def send_data(self, payload):
        pass

    def recv_data(self, timeout):
        return None


sl = SessionLink()
dev = umcub.Device(BusConn(), link=sl)
dev._last -= umcub.device.SESSION_IDLE + 1      # the last request went out long ago
dev.recv(None, 0)                               # waiting for an answer is no traffic for the device
dev.send(None, b"i")
expect("a SECURE session idle on the device side starts again (waiting does not count)", sl.hellos == 1, str(sl.hellos))

# Text files in UTF-8: without encoding= Python uses the locale's (cp1252 on Windows) and a non-ASCII file fails there.
for f in sorted(Path(umcub.__file__).parent.glob("*.py")):
    for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "attr", "") or getattr(node.func, "id", "")   # the builtin open() is a bare name
        mode = next((k.value for k in node.keywords if k.arg == "mode"), node.args[1] if len(node.args) > 1 else None)
        text = name in ("read_text", "write_text") or (
            (name == "fdopen" or isinstance(node.func, ast.Name) and name == "open")
            and not (isinstance(mode, ast.Constant) and "b" in mode.value))
        expect(f"{f.name}:{node.lineno} {name}() in UTF-8", not text or any(k.arg == "encoding" for k in node.keywords))

# Install extras: the build-only dependency is in umcub[build]; nothing above (device side) loaded it.
if sys.version_info >= (3, 11):
    import tomllib
    proj = tomllib.loads((Path(__file__).resolve().parents[2] / "tools/host/pyproject.toml").read_text())["project"]
    expect("esp-idf-kconfig only in the build extra", not any("esp-idf-kconfig" in d for d in proj["dependencies"])
           and any("esp-idf-kconfig" in d for d in proj["optional-dependencies"]["build"]), str(proj))
expect("device side without esp-idf-kconfig", "esp_kconfiglib" not in sys.modules)

print(f"host library: {'all cases passed' if not bad else f'{bad} failure(s)'}")
sys.exit(1 if bad else 0)
