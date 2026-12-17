"""The part of pc-ble-driver-py 0.17.0's ble_adapter.py that ringlink uses."""
from typing import Any

from pc_ble_driver_py.ble_driver import (
    BLEDriver,
    BLEGapAddr,
    BLEGapConnParams,
    BLEGapScanParams,
    BLEUUID,
    _ConnHandle,
)

class BLEAdapter:
    driver: BLEDriver
    db_conns: dict[_ConnHandle, Any]
    default_mtu: int
    conn_in_progress: bool
    def __init__(self, ble_driver: BLEDriver) -> None: ...
    def observer_register(self, observer: Any) -> None: ...
    def connect(
        self, address: BLEGapAddr, scan_params: BLEGapScanParams | None = None,
        conn_params: BLEGapConnParams | None = None, tag: int = 0,
    ) -> None: ...
    def disconnect(self, conn_handle: _ConnHandle) -> None: ...
    def att_mtu_exchange(self, conn_handle: _ConnHandle, mtu: int) -> int: ...
    def service_discovery(self, conn_handle: _ConnHandle, uuid: BLEUUID | None = None) -> None: ...
    def enable_notification(
        self, conn_handle: _ConnHandle, uuid: BLEUUID, attr_handle: int | None = None,
    ) -> Any: ...
    def write_cmd(
        self, conn_handle: _ConnHandle, uuid: BLEUUID, data: list[int],
        attr_handle: int | None = None,
    ) -> None: ...
    def authenticate(
        self, conn_handle: _ConnHandle, _role: Any, bond: bool = False, mitm: bool = False,
        lesc: bool = False, keypress: bool = False, io_caps: Any = ...,
        oob: bool = False, min_key_size: int = 7, max_key_size: int = 16,
        enc_own: bool = True, id_own: bool = False, sign_own: bool = False,
        link_own: bool = False, enc_peer: bool = True, id_peer: bool = False,
        sign_peer: bool = False, link_peer: bool = False,
    ) -> Any: ...
    def encrypt(
        self, conn_handle: _ConnHandle, ediv: int, rand: Any, ltk: Any, auth: int = 0,
        lesc: int = 0, ltk_len: int = 16,
    ) -> Any: ...
