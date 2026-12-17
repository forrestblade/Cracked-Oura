"""ringlink/oura_ring.py's BLE set-up, against a stand-in pc-ble-driver-py.

The real library (0.17.0) has wheels for Python <= 3.10 on x86_64 and
Windows only, so these tests put small fakes for its modules in
sys.modules. The one piece that must behave like the real thing is the
config class: BLEConfigBase declares `conn_cfg_tag = 1` and every
BLEConfigConn*.to_c() copies `self.conn_cfg_tag` into the C struct
(pc_ble_driver_py/ble_driver.py lines 1633-1688 in 0.17.0). An attribute
with any other name is silently ignored, as it is there.
"""
from __future__ import annotations

import enum
import importlib
import sys
import types

import pytest

pytest.importorskip("cryptography")


class _BLEConfigBase:
    conn_cfg_tag = 1


class _BLEConfigConnGatt(_BLEConfigBase):
    def __init__(self, att_mtu=23):
        self.att_mtu = att_mtu

    def to_c(self):
        # What the SoftDevice receives: only these two fields.
        return {"conn_cfg_tag": self.conn_cfg_tag, "att_mtu": self.att_mtu}


class _BLEConfig(enum.Enum):
    conn_gatt = 0x22


class _BLEUUIDBase:
    def __init__(self, base, uuid_type=None):
        self.base = base


class _Plain:
    def __init__(self, *args, **kwargs):
        self.args, self.kwargs = args, kwargs


class _BLEAdvData:
    class Types(enum.Enum):
        complete_local_name = 0x09
        short_local_name = 0x08
        service_128bit_uuid_more_available = 0x06
        service_128bit_uuid_complete = 0x07

    def __init__(self, records):
        self.records = records


class _DriverObserver:
    pass


class _AdapterObserver:
    pass


def _fake_library():
    pkg = types.ModuleType("pc_ble_driver_py")
    pkg.__path__ = []
    config = types.ModuleType("pc_ble_driver_py.config")
    ble_driver = types.ModuleType("pc_ble_driver_py.ble_driver")
    for name, obj in {
        "BLEDriver": _Plain, "BLEAdvData": _BLEAdvData, "BLEUUID": _Plain,
        "BLEUUIDBase": _BLEUUIDBase, "BLEGapScanParams": _Plain,
        "BLEGapConnParams": _Plain, "BLEConfig": _BLEConfig,
        "BLEConfigBase": _BLEConfigBase, "BLEConfigConnGatt": _BLEConfigConnGatt,
        "driver": types.SimpleNamespace(),
    }.items():
        setattr(ble_driver, name, obj)
    ble_adapter = types.ModuleType("pc_ble_driver_py.ble_adapter")
    setattr(ble_adapter, "BLEAdapter", _Plain)
    observers = types.ModuleType("pc_ble_driver_py.observers")
    setattr(observers, "BLEDriverObserver", _DriverObserver)
    setattr(observers, "BLEAdapterObserver", _AdapterObserver)
    setattr(pkg, "config", config)
    return {
        "pc_ble_driver_py": pkg,
        "pc_ble_driver_py.config": config,
        "pc_ble_driver_py.ble_driver": ble_driver,
        "pc_ble_driver_py.ble_adapter": ble_adapter,
        "pc_ble_driver_py.observers": observers,
    }


class _Driver:
    def __init__(self):
        self.cfg: list[tuple[object, dict]] = []

    def open(self):
        pass

    def ble_cfg_set(self, cfg_id, cfg):
        self.cfg.append((cfg_id, cfg.to_c()))

    def ble_enable(self):
        pass

    def ble_vs_uuid_add(self, base):
        pass


class _Adapter:
    def __init__(self):
        self.driver = _Driver()
        self.default_mtu = 247
        self.connects: list[dict] = []

    def connect(self, address, scan_params=None, conn_params=None, tag=0):
        self.connects.append({"address": address, "tag": tag})


@pytest.fixture
def oura_ring(monkeypatch):
    for name, module in _fake_library().items():
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.delitem(sys.modules, "oura_ring", raising=False)
    mod = importlib.import_module("oura_ring")
    yield mod
    sys.modules.pop("oura_ring", None)


def _ring(mod):
    # Skip __init__: it opens a serial driver and reads ring_addr.txt.
    ring = object.__new__(mod.OuraRing)
    ring.adapter = _Adapter()
    ring.verbose = False
    ring.devices = {}
    ring._target = None
    ring._connecting_addr = None
    ring._saved_addr = None
    return ring


def test_open_configures_the_gatt_mtu_under_cfg_tag(oura_ring, monkeypatch):
    # CFG_TAG equals the library's default tag (1), which would hide a
    # setting the library never reads; use another tag to see it land.
    monkeypatch.setattr(oura_ring, "CFG_TAG", 3)
    ring = _ring(oura_ring)
    ring.open()
    assert ring.adapter.driver.cfg == [
        (_BLEConfig.conn_gatt, {"conn_cfg_tag": 3, "att_mtu": 247}),
    ]


def test_connect_uses_the_tag_the_gatt_config_was_set_under(oura_ring, monkeypatch):
    monkeypatch.setattr(oura_ring, "CFG_TAG", 3)
    ring = _ring(oura_ring)
    ring.open()
    ring._target = "oura"
    name = _BLEAdvData.Types.complete_local_name
    adv = _BLEAdvData({name: list(b"Oura 4")})
    peer = types.SimpleNamespace(addr=[0xA0, 0, 0, 0, 0, 0x01])
    ring.on_gap_evt_adv_report(None, None, peer, -60, None, adv)
    (configured_tag,) = [c["conn_cfg_tag"] for _, c in ring.adapter.driver.cfg]
    assert ring.adapter.connects == [{"address": peer, "tag": configured_tag}]
