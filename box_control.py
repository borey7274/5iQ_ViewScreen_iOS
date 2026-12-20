"""Native Python controller for BOREY.PC BOX Control (Serial 115200 8N1 & TCP :3202)."""

import ctypes
import socket
import struct
import threading
import time
import winreg
from datetime import datetime


def crc16_ccitt(data: bytes) -> int:
    """Compute CRC-16/CCITT-FALSE (init=0xFFFF, poly=0x1021)."""
    crc = 0xFFFF
    for b in data:
        for i in range(8):
            bit = ((b >> (7 - i)) & 1) == 1
            c15 = ((crc >> 15) & 1) == 1
            crc = (crc << 1) & 0xFFFF
            if c15 ^ bit:
                crc ^= 0x1021
    return crc & 0xFFFF


def build_packet(sub_cmd: int, payload: bytes = b"", parent_cmd: int = 0x01) -> bytes:
    """Build BOREY Box frame: DC AC + len(BE uint16) + parent + sub + payload + crc16(LE)."""
    body = bytes([sub_cmd]) + (payload or b"")
    head = b"\xDC\xAC" + struct.pack(">HB", len(body), parent_cmd)
    frame = head + body
    crc = crc16_ccitt(frame)
    return frame + struct.pack("<H", crc)


# ---------------- Win32 Serial Port (no pyserial needed) ----------------
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_OPEN_EXISTING = 3
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class _DCB(ctypes.Structure):
    _fields_ = [
        ("DCBlength", ctypes.c_uint32),
        ("BaudRate", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("wReserved", ctypes.c_uint16),
        ("XonLim", ctypes.c_uint16),
        ("XoffLim", ctypes.c_uint16),
        ("ByteSize", ctypes.c_uint8),
        ("Parity", ctypes.c_uint8),
        ("StopBits", ctypes.c_uint8),
        ("XonChar", ctypes.c_char),
        ("XoffChar", ctypes.c_char),
        ("ErrorChar", ctypes.c_char),
        ("EofChar", ctypes.c_char),
        ("EvtChar", ctypes.c_char),
        ("wReserved1", ctypes.c_uint16),
    ]


class _COMMTIMEOUTS(ctypes.Structure):
    _fields_ = [
        ("ReadIntervalTimeout", ctypes.c_uint32),
        ("ReadTotalTimeoutMultiplier", ctypes.c_uint32),
        ("ReadTotalTimeoutConstant", ctypes.c_uint32),
        ("WriteTotalTimeoutMultiplier", ctypes.c_uint32),
        ("WriteTotalTimeoutConstant", ctypes.c_uint32),
    ]


class _Win32Serial:
    """Minimal Win32 COM port wrapper at 115200 8N1."""

    def __init__(self, port_name: str, baud: int = 115200):
        dev = port_name if port_name.startswith("\\\\.\\") else f"\\\\.\\{port_name}"
        self.handle = _kernel32.CreateFileW(
            dev, _GENERIC_READ | _GENERIC_WRITE, 0, None, _OPEN_EXISTING, 0, None
        )
        if not self.handle or self.handle == _INVALID_HANDLE_VALUE:
            err = ctypes.get_last_error()
            raise OSError(f"Failed to open {port_name} (WinError {err})")
        try:
            _kernel32.SetupComm(self.handle, 4096, 4096)
            dcb = _DCB()
            dcb.DCBlength = ctypes.sizeof(_DCB)
            if not _kernel32.GetCommState(self.handle, ctypes.byref(dcb)):
                raise OSError(f"GetCommState failed ({ctypes.get_last_error()})")
            dcb.BaudRate = baud
            dcb.ByteSize = 8
            dcb.Parity = 0      # NOPARITY
            dcb.StopBits = 0    # ONESTOPBIT (Win32 DCB: 0=1 stop bit)
            dcb.flags = 0x0001  # fBinary = 1
            if not _kernel32.SetCommState(self.handle, ctypes.byref(dcb)):
                raise OSError(f"SetCommState failed ({ctypes.get_last_error()})")
            timeouts = _COMMTIMEOUTS(20, 0, 50, 0, 500)
            _kernel32.SetCommTimeouts(self.handle, ctypes.byref(timeouts))
            _kernel32.PurgeComm(self.handle, 0x000F)
        except Exception:
            self.close()
            raise

    def write(self, data: bytes) -> int:
        written = ctypes.c_uint32(0)
        ok = _kernel32.WriteFile(self.handle, data, len(data), ctypes.byref(written), None)
        if not ok:
            raise OSError(f"WriteFile failed ({ctypes.get_last_error()})")
        return written.value

    def read(self, n: int = 1024) -> bytes:
        buf = ctypes.create_string_buffer(n)
        read_n = ctypes.c_uint32(0)
        ok = _kernel32.ReadFile(self.handle, buf, n, ctypes.byref(read_n), None)
        if not ok:
            raise OSError(f"ReadFile failed ({ctypes.get_last_error()})")
        return buf.raw[: read_n.value]

    def close(self):
        if self.handle and self.handle != _INVALID_HANDLE_VALUE:
            _kernel32.CloseHandle(self.handle)
            self.handle = None


def list_serial_ports() -> list[str]:
    """List Windows COM ports from Registry."""
    ports = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
            i = 0
            while True:
                try:
                    _, val, _ = winreg.EnumValue(key, i)
                    if isinstance(val, str) and val.upper().startswith("COM"):
                        ports.append(val.strip())
                    i += 1
                except OSError:
                    break
    except Exception:
        pass
    return sorted(set(ports), key=lambda p: (len(p), p))


# ---------------- Response Error Messages ----------------
_RESP_ERRORS = {
    0x00: "OK",
    0x01: "Invalid parent command",
    0x02: "Invalid subcommand",
    0x03: "CRC16 check failed",
    0x04: "Device in bootloader mode",
    0x05: "Boot failed",
    0x06: "Need UART mode",
    0x07: "Need NET mode",
    0x08: "Setup failed",
    0x09: "Firmware error",
}


class BoxController:
    """Thread-safe controller for 20-channel USB/OTG BOREY Box."""

    def __init__(self, is_child: bool = False):
        self._is_child = is_child
        self._lock = threading.RLock()
        self._stop_ev = threading.Event()
        self._rx_thread: threading.Thread | None = None
        self._serial: _Win32Serial | None = None
        self._sock: socket.socket | None = None
        self._rx_buf = bytearray()
        self._multi: dict[str, "BoxController"] = {}

        self.connected = False
        self.conn_type = ""   # "serial" | "network" | ""
        self.target = ""
        self.temp: float | None = None
        self.voltage: float | None = None
        self.device_id = "--"
        self.mac = "--"
        self.version = "--"
        self.ip = ""
        self.mask = "255.255.255.0"
        self.gateway = ""
        self.fan_speed = 3        # 1..5
        self.startup_mode = 1     # 0=Off, 1=HUB, 2=OTG
        self.board_power = 1      # 1=4.3V, 0=5V
        self.channels = [
            {"ch": i + 1, "present": False, "mode": 0, "current": None}
            for i in range(20)
        ]
        self.logs: list[str] = []

    def _log(self, msg: str):
        ts = datetime.now().strftime("%H:%M:%S")
        with self._lock:
            self.logs.append(f"[{ts}] {msg}")
            if len(self.logs) > 80:
                self.logs = self.logs[-80:]

    def clear_log(self):
        with self._lock:
            self.logs.clear()

    def get_state(self, refresh_ports: bool = False) -> dict:
        with self._lock:
            active = list(self._multi.keys()) if self._multi else ([self.target] if (self.connected and self.conn_type == "serial" and self.target) else [])
            primary = self._multi[active[0]] if (self._multi and active) else self
            out = {
                "connected": primary.connected or self.connected,
                "conn_type": primary.conn_type or self.conn_type,
                "target": primary.target or self.target,
                "active_ports": active,
                "temp": round(primary.temp, 1) if primary.temp is not None else None,
                "voltage": round(primary.voltage, 2) if primary.voltage is not None else None,
                "device_id": primary.device_id,
                "mac": primary.mac,
                "version": primary.version,
                "ip": primary.ip,
                "mask": primary.mask,
                "gateway": primary.gateway,
                "fan_speed": primary.fan_speed,
                "startup_mode": primary.startup_mode,
                "board_power": primary.board_power,
                "channels": [dict(c) for c in primary.channels],
            }
        if refresh_ports:
            out["ports"] = list_serial_ports()
        return out

    def sync_serial_ports(self, ports: list[str]) -> tuple[bool, str]:
        want = [p.strip() for p in ports if p.strip()]
        with self._lock:
            for p in list(self._multi.keys()):
                if p not in want:
                    self._multi.pop(p).disconnect(silent=True)
            if not want:
                self.disconnect(silent=True)
                return True, "Disconnected all ports"
            if self.conn_type == "network":
                self.disconnect(silent=True)
            errs = []
            for p in want:
                if p not in self._multi:
                    c = BoxController(is_child=True)
                    ok, msg = c.connect_serial(p)
                    if ok:
                        self._multi[p] = c
                    else:
                        errs.append(f"{p}: {msg}")
            if errs:
                return False, "; ".join(errs)
            return True, f"Connected {len(self._multi)} port(s)"

    # ---------------- Connection ----------------
    def connect_serial(self, port: str) -> tuple[bool, str]:
        port = (port or "").strip()
        if not port:
            return False, "Please select a COM port"
        self.disconnect(silent=True)
        try:
            ser = _Win32Serial(port, 115200)
        except Exception as e:
            self._log(f"Serial open failed: {e}")
            return False, str(e)
        with self._lock:
            self._serial = ser
            self.conn_type = "serial"
            self.target = port
            self.connected = False
            self._rx_buf.clear()
            self._stop_ev.clear()
        self._rx_thread = threading.Thread(target=self._rx_loop, daemon=True)
        self._rx_thread.start()
        self._send(build_packet(0x02), f"Connecting via {port}...")  # RunUART
        return True, f"Connecting to {port}..."

    def connect_network(self, ip: str, port: int = 3202) -> tuple[bool, str]:
        ip = (ip or "").strip()
        if not ip:
            return False, "Please enter device IP address"
        self.disconnect(silent=True)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(4.0)
        try:
            sock.connect((ip, port))
            sock.settimeout(0.25)
        except Exception as e:
            try:
                sock.close()
            except Exception:
                pass
            self._log(f"Network connect failed ({ip}:{port}): {e}")
            return False, f"Connection failed: {e}"
        with self._lock:
            self._sock = sock
            self.conn_type = "network"
            self.target = ip
            self.connected = False
            self._rx_buf.clear()
            self._stop_ev.clear()
        self._rx_thread = threading.Thread(target=self._rx_loop, daemon=True)
        self._rx_thread.start()

        def _handshake():
            time.sleep(0.5)
            if not self._stop_ev.is_set():
                self._send(build_packet(0x04), f"Connecting to {ip}:{port}...")  # IntoNET

        threading.Thread(target=_handshake, daemon=True).start()
        return True, f"Connecting to {ip}:{port}..."

    def disconnect(self, silent: bool = False):
        with self._lock:
            was_type = self.conn_type
            was_conn = self.connected
        if was_conn and was_type == "serial":
            try:
                self._send(build_packet(0x03), "Disconnecting serial...")  # ExitUART
                time.sleep(0.08)
            except Exception:
                pass
        elif was_conn and was_type == "network":
            try:
                self._send(build_packet(0x05), "Disconnecting network...")  # ExitNET
                time.sleep(0.08)
            except Exception:
                pass
        self._stop_ev.set()
        with self._lock:
            if self._serial is not None:
                try:
                    self._serial.close()
                except Exception:
                    pass
                self._serial = None
            if self._sock is not None:
                try:
                    self._sock.shutdown(socket.SHUT_RDWR)
                except Exception:
                    pass
                try:
                    self._sock.close()
                except Exception:
                    pass
                self._sock = None
            self.connected = False
            self.conn_type = ""
            self.target = ""
            self.temp = None
            self.voltage = None
            self.device_id = "--"
            self.mac = "--"
            self.version = "--"
            for c in self.channels:
                c["present"] = False
                c["mode"] = 0
                c["current"] = None
        if not silent:
            self._log("Disconnected.")

    # ---------------- Transport I/O ----------------
    def _send(self, frame: bytes, log_msg: str = "") -> bool:
        with self._lock:
            ser = self._serial
            sock = self._sock
        try:
            if ser is not None:
                ser.write(frame)
            elif sock is not None:
                sock.sendall(frame)
            else:
                self._log("Not connected.")
                return False
            if log_msg:
                self._log(log_msg)
            return True
        except Exception as e:
            self._log(f"Send error: {e}")
            return False

    def _rx_loop(self):
        while not self._stop_ev.is_set():
            chunk = b""
            with self._lock:
                ser = self._serial
                sock = self._sock
            try:
                if ser is not None:
                    chunk = ser.read(1024)
                elif sock is not None:
                    try:
                        chunk = sock.recv(2048)
                        if not chunk:
                            self._log("Remote closed connection.")
                            self.disconnect(silent=True)
                            break
                    except socket.timeout:
                        continue
                else:
                    break
            except Exception as e:
                if not self._stop_ev.is_set():
                    self._log(f"Receive error: {e}")
                    self.disconnect(silent=True)
                break

            if chunk:
                self._rx_buf.extend(chunk)
                self._drain_rx()

    def _drain_rx(self):
        buf = self._rx_buf
        while len(buf) >= 8:
            if buf[0] != 0xDC or buf[1] != 0xAC:
                del buf[0]
                continue
            body_len_le = struct.unpack_from("<H", buf, 2)[0]
            body_len_be = struct.unpack_from(">H", buf, 2)[0]
            # Try LE first (matches BOREY.PC BOX Control.exe ReceiveMsg_Analyse), fallback to BE
            matched = None
            for bl in (body_len_le, body_len_be):
                if 1 <= bl <= 1024:
                    total = bl + 7
                    if len(buf) < total:
                        return
                    pkt = bytes(buf[:total])
                    calc_crc = crc16_ccitt(pkt[:-2])
                    rx_crc_le = struct.unpack_from("<H", pkt, total - 2)[0]
                    if calc_crc == rx_crc_le:
                        matched = (pkt, total)
                        break
            if matched is None:
                # Could still be waiting for more bytes if BE length is valid and larger
                if 1 <= body_len_le <= 1024 and len(buf) < body_len_le + 7:
                    return
                if 1 <= body_len_be <= 1024 and len(buf) < body_len_be + 7:
                    return
                del buf[0]
                continue
            pkt, total = matched
            del buf[:total]
            self._handle_packet(pkt)

    def _handle_packet(self, pkt: bytes):
        parent_cmd = pkt[4]
        body = pkt[5:-2]
        if not body:
            return
        if parent_cmd == 0x01:  # SystemSetup response
            sub = body[0]
            code = body[1] if len(body) > 1 else 0
            if code != 0x00:
                self._log(f"Cmd 0x{sub:02X} failed: {_RESP_ERRORS.get(code, f'0x{code:02X}')}")
                return
            if sub in (0x02, 0x04):  # RunUART / IntoNET OK -> ReadSys
                with self._lock:
                    self.connected = True
                self._log("Device connected successfully.")
                self.read_sys()
            elif sub in (0x03, 0x05):  # ExitUART / ExitNET
                with self._lock:
                    self.connected = False
                self._log("Device disconnected.")
            elif sub == 0x07:  # ReadSys
                self._parse_read_sys(body)
            elif sub == 0x09:
                self._log("Startup mode updated.")
            elif sub == 0x0A:
                self._log("Board power updated.")
            elif sub == 0x0B:
                self._log("Fan speed updated.")
            elif sub == 0x0D:
                self._log("Network config updated (restart box to apply).")
            elif sub == 0x0E and len(body) >= 5:
                ch = body[2] + 1
                mode = body[3]
                res = body[4]
                mname = {0: "Off", 1: "HUB", 2: "OTG"}.get(mode, str(mode))
                if res == 0:
                    with self._lock:
                        if 1 <= ch <= 20:
                            self.channels[ch - 1]["mode"] = mode
                    self._log(f"CH {ch:02d} -> {mname}")
                else:
                    self._log(f"CH {ch:02d} mode switch status: {res}")
            elif sub == 0x0F and len(body) >= 4:
                mode = body[3]
                mname = {0: "Off", 1: "HUB", 2: "OTG"}.get(mode, str(mode))
                with self._lock:
                    for c in self.channels:
                        c["mode"] = mode
                self._log(f"All channels -> {mname}")
            elif sub == 0x10 and len(body) >= 3:
                self._log(f"CH {body[2] + 1:02d} restarted.")
            elif sub == 0x11:
                self._log("All channels restarted.")
        elif parent_cmd == 0x00:  # HardwareMessage notification
            hw_cmd = body[0]
            if hw_cmd == 0x08:  # DeviceData
                self._parse_device_data(body)
            elif hw_cmd == 0x09 and len(body) >= 3:
                ch = body[1] + 1
                mode = body[2]
                mname = {0: "Off", 1: "HUB", 2: "OTG"}.get(mode, str(mode))
                with self._lock:
                    if 1 <= ch <= 20:
                        self.channels[ch - 1]["mode"] = mode
                self._log(f"CH {ch:02d} button switched -> {mname}")

    def _parse_read_sys(self, body: bytes):
        try:
            idx = 2
            dev_id = struct.unpack_from("<I", body, idx)[0]; idx += 4
            ver = struct.unpack_from("<f", body, idx)[0]; idx += 4
            mac_b = body[idx : idx + 6]; idx += 6
            ip_b = body[idx : idx + 4]; idx += 4
            mask_b = body[idx : idx + 4]; idx += 4
            gw_b = body[idx : idx + 4]; idx += 4
            startup = 1
            for _ in range(20):
                startup = body[idx]; idx += 1
            fan = body[idx]; idx += 1
            ch_bytes = body[idx : idx + 20]; idx += 20
            board_pwr = body[idx] if idx < len(body) else 1

            with self._lock:
                self.device_id = str(dev_id)
                self.version = f"{ver:.2f}"
                self.mac = "-".join(f"{b:02X}" for b in mac_b)
                self.ip = ".".join(str(b) for b in ip_b)
                self.mask = ".".join(str(b) for b in mask_b)
                self.gateway = ".".join(str(b) for b in gw_b)
                self.startup_mode = startup
                self.fan_speed = fan if fan in (1, 2, 3, 4, 5) else 3
                self.board_power = 1 if board_pwr == 1 else 0
                for i, cb in enumerate(ch_bytes):
                    self.channels[i]["present"] = (cb // 16) != 0
                    self.channels[i]["mode"] = cb % 16
            self._log(f"Info loaded: ID={self.device_id}, Ver={self.version}, IP={self.ip}")
        except Exception as e:
            self._log(f"ReadSys parse error: {e}")

    def _parse_device_data(self, body: bytes):
        try:
            idx = 1
            ch_states = []
            currents = []
            for _ in range(20):
                cb = body[idx]; idx += 1
                cur = struct.unpack_from("<f", body, idx)[0]; idx += 4
                ch_states.append(cb)
                currents.append(cur)
            temp = struct.unpack_from("<f", body, idx)[0]; idx += 4
            idx += 1  # reserved byte
            idx += 4  # reserved float
            volt = struct.unpack_from("<f", body, idx)[0]; idx += 4
            show_cur = len(currents) > 0 and currents[0] != -1000.0
            with self._lock:
                self.temp = temp
                self.voltage = volt
                for i in range(20):
                    st = ch_states[i] // 16
                    md = ch_states[i] % 16
                    self.channels[i]["present"] = st != 0
                    self.channels[i]["mode"] = md
                    self.channels[i]["current"] = round(currents[i], 2) if (show_cur and st != 0) else None
        except Exception:
            pass

    # ---------------- Control Commands ----------------
    def _targets(self) -> list["BoxController"]:
        with self._lock:
            if self._multi:
                return list(self._multi.values())
            return [self]

    def read_sys(self) -> bool:
        return all(t._send(build_packet(0x07), "Reading device info...") for t in self._targets())

    def set_channel_mode(self, ch: int, mode: int) -> bool:
        """ch: 1..20, mode: 0=Off, 1=HUB, 2=OTG."""
        if not (1 <= ch <= 20) or mode not in (0, 1, 2):
            return False
        mname = {0: "Off", 1: "HUB", 2: "OTG"}[mode]
        ok_all = True
        for t in self._targets():
            ok = t._send(build_packet(0x0E, bytes([ch - 1, mode])), f"Setting CH {ch:02d} -> {mname}...")
            if ok:
                with t._lock:
                    t.channels[ch - 1]["mode"] = mode
            ok_all = ok_all and ok
        return ok_all

    def set_all_channels_mode(self, mode: int) -> bool:
        if mode not in (0, 1, 2):
            return False
        mname = {0: "Off", 1: "HUB", 2: "OTG"}[mode]
        payload = bytes([mode]) + b"\x00" * 20
        ok_all = True
        for t in self._targets():
            ok = t._send(build_packet(0x0F, payload), f"Setting All channels -> {mname}...")
            if ok:
                with t._lock:
                    for c in t.channels:
                        c["mode"] = mode
            ok_all = ok_all and ok
        return ok_all

    def restart_channel(self, ch: int) -> bool:
        if not (1 <= ch <= 20):
            return False
        return all(t._send(build_packet(0x10, bytes([ch - 1])), f"Restarting CH {ch:02d}...") for t in self._targets())

    def restart_all_channels(self) -> bool:
        return all(t._send(build_packet(0x11, b"\x00" * 20), "Restarting all channels...") for t in self._targets())

    def set_fan_speed(self, level: int) -> bool:
        """1..5 fan speed levels."""
        if level not in (1, 2, 3, 4, 5):
            return False
        ok_all = True
        for t in self._targets():
            ok = t._send(build_packet(0x0B, bytes([level])), f"Setting Fan speed -> Level {level}...")
            if ok:
                with t._lock:
                    t.fan_speed = level
            ok_all = ok_all and ok
        return ok_all

    def set_startup_mode(self, mode: int) -> bool:
        """0=Off, 1=HUB, 2=OTG."""
        if mode not in (0, 1, 2):
            return False
        mname = {0: "Off", 1: "HUB", 2: "OTG"}[mode]
        ok_all = True
        for t in self._targets():
            ok = t._send(build_packet(0x09, bytes([mode])), f"Setting Startup mode -> {mname}...")
            if ok:
                with t._lock:
                    t.startup_mode = mode
            ok_all = ok_all and ok
        return ok_all

    def set_board_power(self, val: int) -> bool:
        """1=4.3V, 0=5V."""
        if val not in (0, 1):
            return False
        pname = "4.3V" if val == 1 else "5V"
        ok_all = True
        for t in self._targets():
            ok = t._send(build_packet(0x0A, bytes([val])), f"Setting Board power -> {pname}...")
            if ok:
                with t._lock:
                    t.board_power = val
            ok_all = ok_all and ok
        return ok_all

    def set_network_config(self, ip: str, mask: str, gateway: str) -> tuple[bool, str]:
        if self.conn_type != "serial":
            return False, "Network config can only be set under Serial Port Connection"
        try:
            b_ip = bytes(int(x) for x in ip.strip().split("."))
            b_mk = bytes(int(x) for x in mask.strip().split("."))
            b_gw = bytes(int(x) for x in gateway.strip().split("."))
            if len(b_ip) != 4 or len(b_mk) != 4 or len(b_gw) != 4:
                raise ValueError("Invalid IPv4 format")
        except Exception:
            return False, "Invalid IP / Subnet Mask / Gateway format"
        ok = self._send(build_packet(0x0D, b_ip + b_mk + b_gw), f"Saving Box IP {ip}...")
        return ok, ("Saved! Restart box to apply." if ok else "Failed to send command")
