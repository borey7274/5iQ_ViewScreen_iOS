"""iOS / iPhone multi-device viewer & control backend (pymobiledevice3 + WebDriverAgent)."""
from __future__ import annotations

import asyncio
import base64
import concurrent.futures as cf
import io
import json
import logging
import os
import posixpath
import queue
import socket
import subprocess
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests
from PIL import Image

log = logging.getLogger("iQViewScreenIOS")


def _has_pymobiledevice3() -> bool:
    try:
        import pymobiledevice3  # noqa: F401
        return True
    except ImportError:
        return False


def _run_async(coro):
    return asyncio.run(coro)


class IosDeviceStream:
    """Streams live screen from an iPhone via WDA (MJPEG / screenshot) or pymobiledevice3 DVT."""

    def __init__(self, serial: str, max_size=480, fps=25, quality=5, wda_port=8200, mjpeg_port=9200):
        self.serial = serial
        self.max_size = max_size
        self.fps = fps
        self.quality = quality
        self.wda_port = wda_port
        self.mjpeg_port = mjpeg_port

        self.frame: bytes | None = None
        self.seq = 0
        self.size = (0, 0)
        self.state = "idle"
        self.cond = threading.Condition()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._session_id: str | None = None
        self._wda_base: str | None = None
        self._fwd_sock: socket.socket | None = None
        self._local_wda_port: int = wda_port
        self._local_mjpeg_port: int = mjpeg_port
        self._fwd_started: bool = False
        self._pt_size: tuple[float, float] = (390.0, 844.0)
        self._pt_size_fetched: bool = False
        self._down_xy: tuple[float, float] | None = None
        self._down_ts: float = 0.0
        self._ddi_mount_attempted: float = 0.0
        self._ddi_mounted: bool = False
        self._wda_runner_started_at: float = 0.0
        self._wda_probe_at: float = 0.0
        self._wda_error: str = ""
        self._is_5iq_daemon: bool = False
        self._ctl_queue: queue.Queue = queue.Queue()
        self._ctl_thread: threading.Thread | None = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name=f"iOS-Stream-{self.serial}")
        self._thread.start()

    def stop(self):
        self._stop.set()
        self.state = "stopped"
        try:
            self._ctl_queue.put_nowait(None)
        except Exception:
            pass

    def _enqueue_ctl(self, fn):
        if self._ctl_thread is None or not self._ctl_thread.is_alive():
            def _worker():
                while not self._stop.is_set():
                    try:
                        job = self._ctl_queue.get(timeout=0.5)
                    except queue.Empty:
                        continue
                    if job is None:
                        break
                    try:
                        job()
                    except Exception:
                        pass
            self._ctl_thread = threading.Thread(target=_worker, daemon=True, name=f"iOS-Ctl-{self.serial[:8]}")
            self._ctl_thread.start()
        self._ctl_queue.put(fn)

    def restart(self):
        self._session_id = None

    def wait_frame(self, last_seq: int, timeout: float = 5.0):
        with self.cond:
            if self.seq == last_seq:
                self.cond.wait(timeout)
            return self.frame, self.seq

    def _publish_rgb(self, im: Image.Image):
        w, h = im.size
        if max(w, h) > self.max_size:
            sc = self.max_size / max(w, h)
            im = im.resize((max(2, int(w * sc)), max(2, int(h * sc))), Image.Resampling.NEAREST)
        jq = max(25, min(95, 100 - self.quality * 6))
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=jq)
        jpg = buf.getvalue()
        with self.cond:
            self.frame = jpg
            self.seq += 1
            self.size = im.size
            self.state = "live"
            self.cond.notify_all()

    def _publish_jpg(self, jpg: bytes):
        with self.cond:
            self.frame = jpg
            self.seq += 1
            self.state = "live"
            self.cond.notify_all()

    def _wda_mjpeg_ready(self, base: str) -> bool:
        try:
            host = base.split("://", 1)[1].split(":", 1)[0]
            mjpeg_p = self.mjpeg_port if ":" in self.serial else self._local_mjpeg_port
            with socket.create_connection((host, int(mjpeg_p)), timeout=0.25):
                return True
        except Exception:
            return False

    def _ensure_usb_forward(self):
        if self._fwd_started or ":" in self.serial or not _has_pymobiledevice3():
            return
        self._fwd_started = True
        def _fwd(dst_port: int, attr: str):
            try:
                from pymobiledevice3.tcp_forwarder import UsbmuxTcpForwarder
                async def _run_fwd():
                    ev = asyncio.Event()
                    f = UsbmuxTcpForwarder(self.serial, dst_port, 0, listening_event=ev)
                    task = asyncio.create_task(f.start())
                    await ev.wait()
                    setattr(self, attr, f.listening_port)
                    while not self._stop.is_set():
                        await asyncio.sleep(0.5)
                    try:
                        f.stop()
                    except Exception:
                        pass
                    task.cancel()
                _run_async(_run_fwd())
            except Exception:
                pass
        threading.Thread(target=_fwd, args=(self.wda_port, "_local_wda_port"), daemon=True).start()
        threading.Thread(target=_fwd, args=(self.mjpeg_port, "_local_mjpeg_port"), daemon=True).start()
        time.sleep(0.35)

    def _resolve_wda_base(self) -> str | None:
        if ":" in self.serial and self.serial.count(".") == 3:
            return f"http://{self.serial}"
        self._ensure_usb_forward()
        return f"http://127.0.0.1:{self._local_wda_port}"

    def _refresh_pt_size(self, base: str, sid: str) -> None:
        if self._pt_size_fetched:
            return
        try:
            ws = requests.get(f"{base}/session/{sid}/window/size", timeout=2).json().get("value") or {}
            if ws.get("width") and ws.get("height"):
                self._pt_size = (float(ws["width"]), float(ws["height"]))
                self._pt_size_fetched = True
        except Exception:
            pass

    def _ensure_wda_session(self, base: str) -> str | None:
        if self._session_id:
            if not self._pt_size_fetched:
                self._refresh_pt_size(base, self._session_id)
            return self._session_id
        try:
            r = requests.get(f"{base}/status", timeout=2)
            if r.status_code == 200:
                j = r.json()
                if j.get("daemon") == "5iq":
                    self._is_5iq_daemon = True
                    self._session_id = "5iq-daemon"
                    if j.get("width") and j.get("height"):
                        self._pt_size = (float(j["width"]), float(j["height"]))
                        self._pt_size_fetched = True
                    return self._session_id
                sid = j.get("sessionId")
                if sid:
                    self._session_id = sid
                    self._refresh_pt_size(base, sid)
                    return sid
            r2 = requests.post(f"{base}/session", json={"capabilities": {}}, timeout=4)
            if r2.status_code in (200, 201):
                j2 = r2.json()
                sid = j2.get("sessionId") or (j2.get("value") or {}).get("sessionId")
                if sid:
                    self._session_id = sid
                    self._refresh_pt_size(base, sid)
                    return sid
        except Exception:
            pass
        return None

    def _probe_wda_ready(self, force: bool = False) -> str | None:
        """Check if WDA (:8100) is reachable and cache _wda_base even while DVT screenshot is active."""
        if self._wda_base and not force:
            return self._wda_base
        now = time.monotonic()
        if not force and (now - self._wda_probe_at) < 2.0:
            return self._wda_base
        self._wda_probe_at = now
        base = self._resolve_wda_base()
        if not base:
            return None
        try:
            r = requests.get(f"{base}/status", timeout=0.35)
            if r.status_code == 200:
                self._wda_base = base
                self._wda_error = ""
                self._ensure_wda_session(base)
                return base
        except Exception:
            if force:
                self._wda_base = None
        return None

    def _ensure_wda_runner(self) -> None:
        """Attempt to launch an installed WebDriverAgent .xctrunner via XCUITestService on USB."""
        if ":" in self.serial or not _has_pymobiledevice3() or self._stop.is_set():
            return
        now = time.monotonic()
        if (now - self._wda_runner_started_at) < 25.0:
            return
        self._wda_runner_started_at = now

        def _bg():
            async def _run_wda():
                from pymobiledevice3.lockdown import create_using_usbmux
                from pymobiledevice3.services.installation_proxy import InstallationProxyService
                from pymobiledevice3.services.dvt.testmanaged.xcuitest import TestConfig, XCUITestService

                ld = await create_using_usbmux(serial=self.serial)
                await self._ensure_developer_disk_image(ld)
                ld = await create_using_usbmux(serial=self.serial)
                inst = InstallationProxyService(lockdown=ld)
                apps = await inst.get_apps(application_type="User")
                # Prefer Sideloadly / Apple Developer signed WDA runner over unsigned copies
                candidates = []
                for bid, info in apps.items():
                    bl = bid.lower()
                    if "webdriveragent" in bl or bl.endswith(".xctrunner"):
                        signer = str(info.get("SignerIdentity") or "")
                        is_dev_signed = any(k in signer.lower() for k in ("developer", "development"))
                        is_default = (bid == "com.facebook.WebDriverAgentRunner.xctrunner")
                        # Higher score wins: Developer-signed first, then suffixed Sideloadly IDs
                        score = (2 if is_dev_signed else 0) + (0 if is_default else 1)
                        candidates.append((score, bid))
                candidates.sort(reverse=True)
                runner_bid = candidates[0][1] if candidates else None
                if not runner_bid:
                    self._wda_error = "No WebDriverAgent (.xctrunner) app installed"
                    return
                cfg = await TestConfig.create_for(ld, runner_bundle_id=runner_bid)
                cfg.runner_app_env = {"USE_PORT": str(self.wda_port), "MJPEG_SERVER_PORT": str(self.mjpeg_port)}
                svc = XCUITestService(ld)
                log.info("[iOS] %s starting WDA runner %s (port %s/%s)...", self.serial, runner_bid, self.wda_port, self.mjpeg_port)
                await svc.run(cfg)

            try:
                _run_async(_run_wda())
            except Exception as exc:
                self._wda_error = str(exc)[:180]
                log.warning("[iOS] %s WDA auto-start failed (signed IPA / Sideloadly / TrollStore WDA required): %s", self.serial, exc)

        threading.Thread(target=_bg, daemon=True, name=f"iOS-WDA-{self.serial[:8]}").start()

    def _run(self):
        self._ensure_wda_runner()
        while not self._stop.is_set():
            try:
                base = self._resolve_wda_base()
                if base and self._try_wda_stream(base):
                    continue
                if self._try_dvt_screenshot():
                    continue
                self._ensure_wda_runner()
                self.state = "waiting WDA (:8100)"
                self._stop.wait(2.0)
            except Exception as e:
                log.warning("[iOS] %s stream error: %s", self.serial, e)
                self._stop.wait(2.0)

    def _try_wda_stream(self, base: str) -> bool:
        try:
            r = requests.get(f"{base}/status", timeout=0.25)
            if r.status_code != 200:
                return False
        except Exception:
            return False

        self._wda_base = base
        sid = self._ensure_wda_session(base)
        self.state = "connecting WDA"

        if sid:
            try:
                mjpeg_fps = max(30, min(60, int(self.fps or 30) * 2))
                mjpeg_scale = 50 if self.max_size <= 720 else 75
                mjpeg_qual = max(25, min(50, 55 - int(self.quality or 1) * 5))
                requests.post(
                    f"{base}/session/{sid}/appium/settings",
                    json={
                        "settings": {
                            "mjpegServerFramerate": mjpeg_fps,
                            "mjpegScalingFactor": mjpeg_scale,
                            "mjpegServerScreenshotQuality": mjpeg_qual,
                            "waitForIdleTimeout": 0,
                            "animationCoolOffTimeout": 0,
                        }
                    },
                    headers={"Connection": "close"},
                    timeout=2.5,
                )
            except Exception:
                pass

        # 1. Try WDA MJPEG server via raw TCP socket (zero chunk-buffering latency)
        host = base.split("://", 1)[1].split(":", 1)[0]
        mjpeg_p = self.mjpeg_port if ":" in self.serial else self._local_mjpeg_port
        try:
            with socket.create_connection((host, int(mjpeg_p)), timeout=2.0) as msock:
                try:
                    msock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                except Exception:
                    pass
                msock.settimeout(3.0)
                msock.sendall(f"GET / HTTP/1.1\r\nHost: {host}:{mjpeg_p}\r\nConnection: close\r\n\r\n".encode("ascii"))
                buf = bytearray()
                while not self._stop.is_set():
                    try:
                        chunk = msock.recv(65536)
                    except socket.timeout:
                        continue
                    if not chunk:
                        break
                    buf.extend(chunk)
                    latest_jpg: bytes | None = None
                    while True:
                        s = buf.find(b"\xff\xd8")
                        if s < 0:
                            if len(buf) > 4096:
                                del buf[:-2]
                            break
                        e = buf.find(b"\xff\xd9", s + 2)
                        if e < 0:
                            if s > 0:
                                del buf[:s]
                            break
                        latest_jpg = bytes(buf[s : e + 2])
                        del buf[: e + 2]
                    if latest_jpg:
                        self._publish_jpg(latest_jpg)
                return True
        except Exception:
            pass

        # 2. Fallback: WDA /screenshot polling
        interval = 1.0 / max(1, min(self.fps, 15))
        while not self._stop.is_set():
            t0 = time.time()
            try:
                sr = requests.get(f"{base}/screenshot", timeout=3)
                if sr.status_code == 200:
                    b64 = sr.json().get("value") or ""
                    if b64:
                        im = Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGB")
                        self._publish_rgb(im)
                else:
                    return False
            except Exception:
                return False
            dt = time.time() - t0
            if dt < interval:
                self._stop.wait(interval - dt)
        return True

    async def _ensure_developer_disk_image(self, ld) -> bool:
        """Auto-mount DeveloperDiskImage for iOS devices (throttled retry on failure). Returns True if mounted."""
        if self._ddi_mounted:
            return True
        try:
            from pymobiledevice3.services import mobile_image_mounter as mim
            try:
                await mim.auto_mount(ld)
                self._ddi_mounted = True
                log.info("[iOS] %s DeveloperDiskImage auto-mounted", self.serial)
                return True
            except mim.AlreadyMountedError:
                self._ddi_mounted = True
                return True
            except Exception as e:
                now = time.monotonic()
                if now - self._ddi_mount_attempted > 30.0:
                    self._ddi_mount_attempted = now
                    log.warning("[iOS] %s auto_mount DeveloperDiskImage failed: %s", self.serial, e)
                return False
        except Exception:
            return False

    def _try_dvt_screenshot(self) -> bool:
        if ":" in self.serial or not _has_pymobiledevice3():
            return False
        # 1. Try iOS 17+ no-root userspace tunnel + DVT Screenshot
        try:
            from pymobiledevice3.remote.userspace_tunnel import establish_userspace_rsd
            from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
            from pymobiledevice3.services.dvt.instruments.screenshot import Screenshot

            async def _dvt_loop():
                self.state = "connecting USB tunnel"
                rsd = await establish_userspace_rsd(self.serial)
                try:
                    async with DvtProvider(rsd) as dvt:
                        async with Screenshot(dvt) as sc:
                            self.state = "usb live (view)"
                            loop = asyncio.get_running_loop()
                            enc_busy = False

                            def _encode(raw_png: bytes):
                                nonlocal enc_busy
                                try:
                                    im = Image.open(io.BytesIO(raw_png)).convert("RGB")
                                    self._publish_rgb(im)
                                except Exception:
                                    pass
                                finally:
                                    enc_busy = False

                            while not self._stop.is_set():
                                wb = self._probe_wda_ready()
                                if wb and self._wda_mjpeg_ready(wb):
                                    return False
                                png = await sc.get_screenshot()
                                if png and not enc_busy:
                                    enc_busy = True
                                    loop.run_in_executor(None, _encode, png)
                    return True
                finally:
                    await rsd.close()

            return bool(_run_async(_dvt_loop()))
        except Exception:
            pass

        # 2. iOS < 17 (e.g. iOS 15.x / 16.x): auto-mount DeveloperDiskImage, then stream via DvtProvider or ScreenshotService
        try:
            from pymobiledevice3.lockdown import create_using_usbmux
            from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
            from pymobiledevice3.services.dvt.instruments.screenshot import Screenshot
            from pymobiledevice3.services.screenshot import ScreenshotService

            async def _legacy_loop():
                self.state = "mounting DDI"
                ld = await create_using_usbmux(serial=self.serial)
                await self._ensure_developer_disk_image(ld)
                # Fresh lockdown session so newly mounted developer services (DVT / screenshotr) appear
                ld = await create_using_usbmux(serial=self.serial)
                try:
                    async with DvtProvider(ld) as dvt:
                        async with Screenshot(dvt) as sc:
                            self.state = "usb live (view)"
                            interval = 1.0 / max(1, min(self.fps, 20))
                            while not self._stop.is_set():
                                t0 = time.time()
                                wb = self._probe_wda_ready()
                                if wb and self._wda_mjpeg_ready(wb):
                                    return False
                                png = await sc.get_screenshot()
                                if png:
                                    im = Image.open(io.BytesIO(png)).convert("RGB")
                                    self._publish_rgb(im)
                                dt = time.time() - t0
                                if dt < interval:
                                    await asyncio.sleep(interval - dt)
                    return True
                except Exception:
                    ss = ScreenshotService(lockdown=ld)
                    self.state = "usb screenshot"
                    interval = 1.0 / max(1, min(self.fps, 8))
                    while not self._stop.is_set():
                        t0 = time.time()
                        wb = self._probe_wda_ready()
                        if wb and self._wda_mjpeg_ready(wb):
                            return False
                        png = await ss.take_screenshot()
                        if png:
                            im = Image.open(io.BytesIO(png)).convert("RGB")
                            self._publish_rgb(im)
                        dt = time.time() - t0
                        if dt < interval:
                            await asyncio.sleep(interval - dt)
                    return True

            return bool(_run_async(_legacy_loop()))
        except Exception as e:
            log.debug("[iOS] %s legacy DVT/Screenshot unavailable: %s", self.serial, e)
            return False

    def control(self, kind: str, q: dict) -> bool:
        base = self._wda_base or self._probe_wda_ready(force=True)
        if not base:
            self._ensure_wda_runner()
            return False
        sid = self._ensure_wda_session(base)
        if not sid:
            return False
        i = lambda k, d=0: float(q.get(k, d))
        pw, ph = self._pt_size
        cw = max(1.0, i("w", pw))
        ch = max(1.0, i("h", ph))
        px = max(0.0, min(pw, i("x") * pw / cw))
        py = max(0.0, min(ph, i("y") * ph / ch))

        if self._is_5iq_daemon:
            def _dpost(path: str, body: dict):
                try:
                    requests.post(f"{base}{path}", json=body, headers={"Connection": "close"}, timeout=1.5)
                except Exception:
                    pass
            if kind == "touch":
                act = q.get("a", "move")
                rx, ry = round(px, 1), round(py, 1)
                self._enqueue_ctl(lambda: _dpost("/touch", {"a": act, "x": rx, "y": ry}))
                return True
            elif kind == "scroll":
                dy = ph * 0.22 * (1 if i("v") > 0 else -1)
                ty = max(10.0, min(ph - 10.0, py + dy))
                self._enqueue_ctl(lambda: _dpost("/swipe", {"fromX": round(px, 1), "fromY": round(py, 1), "toX": round(px, 1), "toY": round(ty, 1)}))
                return True
            elif kind == "key":
                code = int(i("code"))
                if q.get("a", "down") == "down":
                    if code in (3, 4):
                        self._enqueue_ctl(lambda: _dpost("/key", {"name": "home"}))
                    elif code == 26:
                        self._enqueue_ctl(lambda: _dpost("/key", {"name": "lock"}))
                return True

        def _post(path: str, body: dict, fallbacks: list[tuple[str, dict]] | None = None):
            try:
                hdrs = {"Connection": "close"}
                r = requests.post(f"{base}{path}", json=body, headers=hdrs, timeout=3)
                if r.status_code == 404 and "invalid session" in (r.text or "").lower():
                    self._session_id = None
                    return
                if r.status_code >= 400 and fallbacks:
                    for fb_path, fb_body in fallbacks:
                        r2 = requests.post(f"{base}{fb_path}", json=fb_body, headers=hdrs, timeout=3)
                        if r2.status_code < 400:
                            break
            except Exception:
                pass

        if kind == "touch":
            act = q.get("a", "move")
            if act == "down":
                self._down_xy = (px, py)
                self._down_ts = time.time()
                return True
            elif act == "up" and self._down_xy is not None:
                sx, sy = self._down_xy
                self._down_xy = None
                dist = ((px - sx) ** 2 + (py - sy) ** 2) ** 0.5
                rx, ry = round(px, 1), round(py, 1)
                if dist < 10:
                    w3c_tap = {
                        "actions": [{
                            "type": "pointer", "id": "finger1", "parameters": {"pointerType": "touch"},
                            "actions": [
                                {"type": "pointerMove", "duration": 0, "x": int(round(rx)), "y": int(round(ry))},
                                {"type": "pointerDown", "button": 0},
                                {"type": "pause", "duration": 15},
                                {"type": "pointerUp", "button": 0},
                            ],
                        }]
                    }
                    self._enqueue_ctl(lambda: _post(
                        f"/session/{sid}/actions",
                        w3c_tap,
                        [(f"/session/{sid}/wda/tap", {"x": rx, "y": ry}), (f"/session/{sid}/wda/tap/0", {"x": rx, "y": ry})],
                    ))
                else:
                    dur = max(0.06, min(0.55, time.time() - self._down_ts))
                    rsx, rsy = round(sx, 1), round(sy, 1)
                    w3c_drag = {
                        "actions": [{
                            "type": "pointer", "id": "finger1", "parameters": {"pointerType": "touch"},
                            "actions": [
                                {"type": "pointerMove", "duration": 0, "x": int(round(rsx)), "y": int(round(rsy))},
                                {"type": "pointerDown", "button": 0},
                                {"type": "pointerMove", "duration": int(dur * 1000), "x": int(round(rx)), "y": int(round(ry))},
                                {"type": "pointerUp", "button": 0},
                            ],
                        }]
                    }
                    self._enqueue_ctl(lambda: _post(
                        f"/session/{sid}/wda/dragfromtoforduration",
                        {"fromX": rsx, "fromY": rsy, "toX": rx, "toY": ry, "duration": round(dur, 2)},
                        [(f"/session/{sid}/actions", w3c_drag)],
                    ))
                return True
            return True
        elif kind == "scroll":
            dy = ph * 0.22 * (1 if i("v") > 0 else -1)
            ty = max(10.0, min(ph - 10.0, py + dy))
            rx, ry, rty = round(px, 1), round(py, 1), round(ty, 1)
            self._enqueue_ctl(lambda: _post(
                f"/session/{sid}/wda/dragfromtoforduration",
                {"fromX": rx, "fromY": ry, "toX": rx, "toY": rty, "duration": 0.10},
            ))
            return True
        elif kind == "key":
            code = int(i("code"))
            if q.get("a", "down") != "down":
                return True
            if code in (3, 4):  # Home / Back -> Home
                self._enqueue_ctl(lambda: _post(
                    "/wda/homescreen", {}, [(f"/session/{sid}/wda/pressButton", {"name": "home"})]
                ))
            elif code == 26:  # Power / Lock
                self._enqueue_ctl(lambda: _post(f"/session/{sid}/wda/lock", {}))
            return True
        elif kind == "text":
            txt = q.get("t") or ""
            if txt:
                self._enqueue_ctl(lambda: _post(f"/session/{sid}/wda/keys", {"value": list(txt)}))
                return True
        return False


class IosStreamHub:
    """Device discovery, WDA network scan, IPA install/uninstall, file push, and settings."""

    def __init__(self):
        self.streams: dict[str, IosDeviceStream] = {}
        self.params = dict(max_size=480, fps=25, quality=5, turn_screen_off=False)
        self.lock = threading.Lock()
        self.names: dict[str, dict] = {}
        self.pick_apks_cb = None   # used for .ipa picker
        self.pick_files_cb = None
        self.open_url_cb = None
        self.install_jobs: dict[str, dict] = {}
        self.wda_devices: set[str] = set()  # "ip:8100"
        self._cfg_file = Path(__file__).resolve().parent / "viewscreen_ios_settings.json"
        try:
            from box_control import BoxController
            from container_manager import ContainerManager
        except ImportError:
            import sys
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            from box_control import BoxController
            from container_manager import ContainerManager
        self.box = BoxController()
        self.containers = ContainerManager()

    def load_ui_settings(self) -> dict:
        try:
            if self._cfg_file.is_file():
                data = json.loads(self._cfg_file.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
        except Exception:
            pass
        return {}

    def save_ui_settings(self, data: dict) -> dict:
        cur = self.load_ui_settings()
        if isinstance(data, dict):
            cur.update(data)
        try:
            self._cfg_file.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
        return cur

    def rename_device(self, serial: str, name: str) -> dict:
        cur = self.load_ui_settings()
        cn = dict(cur.get("custom_names") or {})
        clean = (name or "").strip()
        if clean:
            cn[serial] = clean
        else:
            cn.pop(serial, None)
        self.save_ui_settings({"custom_names": cn})
        return {"ok": True, "serial": serial, "name": clean}

    def list_devices(self) -> list[dict]:
        devs = []
        custom_names = self.load_ui_settings().get("custom_names") or {}
        if _has_pymobiledevice3():
            try:
                from pymobiledevice3 import usbmux
                from pymobiledevice3.lockdown import create_using_usbmux

                async def _scan_usb():
                    out = []
                    for dev in await usbmux.list_devices():
                        udid = dev.serial
                        dname = ""
                        try:
                            ld = await create_using_usbmux(serial=udid)
                            dname = ld.display_name or ld.all_values.get("DeviceName") or ""
                        except Exception:
                            pass
                        cname = str(custom_names.get(udid) or "").strip()
                        out.append({
                            "serial": udid,
                            "kind": "USB",
                            "mode": "ios",
                            "name": cname or dname,
                            "custom_name": cname,
                        })
                    return out

                devs.extend(_run_async(_scan_usb()))
            except Exception:
                pass
        for ep in sorted(self.wda_devices):
            cname = str(custom_names.get(ep) or "").strip()
            devs.append({
                "serial": ep,
                "kind": "WDA",
                "mode": "ios",
                "name": cname or ep,
                "custom_name": cname,
            })
        for i, d in enumerate(devs, 1):
            d["index"] = i
            base = d["name"] if d["name"] else d["serial"]
            d["label"] = f"{base} ({d['kind']})"
        return devs

    def scan_otg(self, extra_subnets: list[str] | None = None) -> list[str]:
        """Scan local /24 subnet(s) or Start-End IP ranges for iOS WebDriverAgent (port 8100)."""
        import ipaddress
        subnets = set()
        single_ips = set()
        for raw in (extra_subnets or []):
            s = str(raw or "").strip()
            if not s:
                continue
            if "-" in s:
                a, b = [x.strip() for x in s.split("-", 1)]
                try:
                    ip1 = int(ipaddress.IPv4Address(a))
                    ip2 = int(ipaddress.IPv4Address(b))
                    lo, hi = min(ip1, ip2), max(ip1, ip2)
                    for val in range(lo, min(hi + 1, lo + 4096)):
                        single_ips.add(str(ipaddress.IPv4Address(val)))
                    continue
                except Exception:
                    pass
            s = s.split("/")[0].strip()
            parts = [p for p in s.split(".") if p.isdigit()]
            if len(parts) == 3:
                subnets.add(".".join(parts))
            elif len(parts) == 4:
                if parts[3] == "0":
                    subnets.add(".".join(parts[:3]))
                else:
                    single_ips.add(".".join(parts))
        if not extra_subnets:
            try:
                for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                    ip = info[4][0]
                    if ip and not ip.startswith(("127.", "169.254.")):
                        subnets.add(".".join(ip.split(".")[:3]))
            except Exception:
                pass

        targets = sorted(single_ips | {f"{sub}.{i}" for sub in sorted(subnets) for i in range(1, 255)})
        found = []

        def _probe(ip: str) -> str | None:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(0.2)
            try:
                if sock.connect_ex((ip, 8100)) == 0:
                    return f"{ip}:8100"
            except Exception:
                pass
            finally:
                try:
                    sock.close()
                except Exception:
                    pass
            return None

        if targets:
            with cf.ThreadPoolExecutor(max_workers=min(220, len(targets))) as ex:
                for res in ex.map(_probe, targets):
                    if res:
                        self.wda_devices.add(res)
                        found.append(res)
        return found

    def disconnect_otg(self, serials: list[str] | None = None) -> list[str]:
        targets = serials or list(self.wda_devices)
        removed = []
        for s in targets:
            if s in self.wda_devices:
                self.wda_devices.discard(s)
                st = self.streams.pop(s, None)
                if st:
                    st.stop()
                removed.append(s)
        return removed

    def ensure(self, serial: str) -> IosDeviceStream:
        with self.lock:
            st = self.streams.get(serial)
            if st is None:
                st = IosDeviceStream(serial, self.params["max_size"], self.params["fps"], self.params["quality"])
                self.streams[serial] = st
                st.start()
            return st

    def set_params(self, size=None, fps=None, quality=None, screen_off=None):
        with self.lock:
            if size is not None:
                self.params["max_size"] = max(240, min(1080, int(size)))
            if fps is not None:
                self.params["fps"] = max(5, min(60, int(fps)))
            if quality is not None:
                self.params["quality"] = max(1, min(10, int(quality)))
            for st in self.streams.values():
                st.max_size = self.params["max_size"]
                st.fps = self.params["fps"]
                st.quality = self.params["quality"]

    def control(self, serial: str, kind: str, q: dict) -> bool:
        st = self.streams.get(serial)
        return st.control(kind, q) if st else False

    def stop_all(self):
        with self.lock:
            for s in self.streams.values():
                s.stop()
            self.streams.clear()

    def list_packages(self, serial: str) -> list[dict]:
        if ":" in serial or not _has_pymobiledevice3():
            return []
        try:
            from pymobiledevice3.lockdown import create_using_usbmux
            from pymobiledevice3.services.installation_proxy import InstallationProxyService

            async def _fetch():
                ld = await create_using_usbmux(serial=serial)
                apps = await InstallationProxyService(lockdown=ld).get_apps("User")
                out = []
                for bid, info in apps.items():
                    lbl = info.get("CFBundleDisplayName") or info.get("CFBundleName") or bid
                    out.append({"pkg": bid, "label": str(lbl)})
                return sorted(out, key=lambda x: x["label"].lower())

            return _run_async(_fetch())
        except Exception:
            return []

    def start_install_job(self, serials: list[str], paths: list[str]) -> dict:
        job_id = uuid.uuid4().hex[:8]
        dev_labels = {d["serial"]: d["label"] for d in self.list_devices()}
        items = [
            {"serial": s, "device": dev_labels.get(s, s), "apk": os.path.basename(p), "path": p, "status": "Pending", "detail": ""}
            for s in serials for p in paths
        ]
        job = {"id": job_id, "done": False, "items": items}
        self.install_jobs[job_id] = job

        def _worker():
            async def _run_async_apps():
                from pymobiledevice3.lockdown import create_using_usbmux
                from pymobiledevice3.services.installation_proxy import InstallationProxyService
                async def _one(ser: str):
                    for it in items:
                        if it["serial"] != ser:
                            continue
                        it["status"] = "Installing..."
                        if ":" in ser or not _has_pymobiledevice3():
                            it["status"] = "Failed"
                            it["detail"] = "USB + pymobiledevice3 required"
                            continue
                        try:
                            ld = await create_using_usbmux(serial=ser)
                            await InstallationProxyService(lockdown=ld).install_from_local(it["path"])
                            it["status"] = "Success"
                        except Exception as e:
                            it["status"] = "Failed"
                            it["detail"] = str(e)[:80]
                await asyncio.gather(*(_one(s) for s in serials))
            try:
                _run_async(_run_async_apps())
            except Exception:
                pass
            job["done"] = True

        threading.Thread(target=_worker, daemon=True).start()
        return {"ok": True, "job_id": job_id, "count": len(paths), "devices": len(serials),
                "items": [{k: v for k, v in it.items() if k != "path"} for it in items]}

    def start_push_job(self, serials: list[str], paths: list[str], dest_dir: str) -> dict:
        dest = (dest_dir or "/Downloads").strip().replace("\\", "/")
        if not dest.startswith("/"):
            dest = "/" + dest
        job_id = uuid.uuid4().hex[:8]
        dev_labels = {d["serial"]: d["label"] for d in self.list_devices()}
        items = [
            {"serial": s, "device": dev_labels.get(s, s), "apk": os.path.basename(p), "path": p, "status": "Pending", "detail": ""}
            for s in serials for p in paths
        ]
        job = {"id": job_id, "done": False, "items": items}
        self.install_jobs[job_id] = job

        def _worker():
            async def _run_push():
                from pymobiledevice3.lockdown import create_using_usbmux
                from pymobiledevice3.services.afc import AfcService
                async def _one(ser: str):
                    for it in items:
                        if it["serial"] != ser:
                            continue
                        it["status"] = "Pushing..."
                        if ":" in ser or not _has_pymobiledevice3():
                            it["status"] = "Failed"
                            it["detail"] = "USB + pymobiledevice3 required"
                            continue
                        try:
                            ld = await create_using_usbmux(serial=ser)
                            afc = AfcService(lockdown=ld)
                            await afc.makedirs(dest)
                            remote = posixpath.join(dest, it["apk"])
                            await afc.push(it["path"], remote)
                            it["status"] = "Success"
                            it["detail"] = dest
                        except Exception as e:
                            it["status"] = "Failed"
                            it["detail"] = str(e)[:80]
                await asyncio.gather(*(_one(s) for s in serials))
            try:
                _run_async(_run_push())
            except Exception:
                pass
            job["done"] = True

        threading.Thread(target=_worker, daemon=True).start()
        return {"ok": True, "job_id": job_id, "count": len(paths), "devices": len(serials), "dest": dest,
                "items": [{k: v for k, v in it.items() if k != "path"} for it in items]}

    def get_install_job(self, job_id: str) -> dict:
        job = self.install_jobs.get(job_id)
        if not job:
            return {"ok": False, "done": True, "items": []}
        return {"ok": True, "id": job["id"], "done": job["done"],
                "items": [{k: v for k, v in it.items() if k != "path"} for it in job["items"]]}

    def uninstall_apks(self, serial: str, pkgs: list[str]) -> list[dict]:
        if ":" in serial or not _has_pymobiledevice3():
            return [{"pkg": p, "ok": False, "detail": "USB + pymobiledevice3 required"} for p in pkgs]
        try:
            from pymobiledevice3.lockdown import create_using_usbmux
            from pymobiledevice3.services.installation_proxy import InstallationProxyService

            async def _un():
                res = []
                ld = await create_using_usbmux(serial=serial)
                ip = InstallationProxyService(lockdown=ld)
                for p in pkgs:
                    try:
                        await ip.uninstall(p)
                        res.append({"pkg": p, "ok": True, "detail": "Success"})
                    except Exception as e:
                        res.append({"pkg": p, "ok": False, "detail": str(e)[:80]})
                return res

            return _run_async(_un())
        except Exception as e:
            return [{"pkg": p, "ok": False, "detail": str(e)[:80]} for p in pkgs]

    def action(self, serial: str, kind: str, x=None, y=None, sw=None, val=None):
        if kind in ("reboot", "shutdown") and ":" not in serial and _has_pymobiledevice3():
            def _pwr():
                try:
                    from pymobiledevice3.lockdown import create_using_usbmux
                    from pymobiledevice3.services.diagnostics import DiagnosticsService
                    async def _do():
                        ld = await create_using_usbmux(serial=serial)
                        ds = DiagnosticsService(lockdown=ld)
                        if kind == "reboot":
                            await ds.restart()
                        else:
                            await ds.shutdown()
                    _run_async(_do())
                except Exception:
                    pass
            threading.Thread(target=_pwr, daemon=True).start()
            return
        st = self.streams.get(serial)
        if not st:
            return
        if kind == "home":
            st.control("key", {"code": 3, "a": "down"})
        elif kind == "power":
            st.control("key", {"code": 26, "a": "down"})
        elif kind == "send_text" and val:
            st.control("text", {"t": str(val)})


def make_server(hub: IosStreamHub, html_path: Path) -> ThreadingHTTPServer:
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *a):
            pass

        def _json(self, obj, code=200):
            b = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b)

        def do_POST(self):
            u = urlparse(self.path)
            ln = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(ln) if ln > 0 else b"{}"
            try:
                data = json.loads(raw.decode("utf-8"))
            except Exception:
                data = {}
            if u.path == "/api/ui_settings":
                self._json({"ok": True, "settings": hub.save_ui_settings(data)})
            elif u.path == "/api/containers/switch":
                ser = str(data.get("serial") or "")
                app_id = str(data.get("app") or "facebook")
                slot_num = int(data.get("slot") or 1)
                launch = data.get("launch", None)
                st = hub.streams.get(ser)
                wda_base = st._wda_base if st else None
                wda_sid = st._session_id if st else None
                if st and not wda_base:
                    wda_base = st._probe_wda_ready(force=True)
                    wda_sid = st._session_id
                self._json(hub.containers.switch_slot(ser, app_id, slot_num, launch=launch, wda_base=wda_base, wda_sid=wda_sid))
            elif u.path == "/api/containers/reset":
                ser = str(data.get("serial") or "")
                app_id = str(data.get("app") or "facebook")
                slot_num = int(data.get("slot") or 1)
                launch = data.get("launch", None)
                st = hub.streams.get(ser)
                wda_base = st._wda_base if st else None
                wda_sid = st._session_id if st else None
                if st and not wda_base:
                    wda_base = st._probe_wda_ready(force=True)
                    wda_sid = st._session_id
                self._json(hub.containers.reset_slot(ser, app_id, slot_num, launch=launch, wda_base=wda_base, wda_sid=wda_sid))
            elif u.path == "/api/containers/restore":
                ser = str(data.get("serial") or "")
                app_id = str(data.get("app") or "facebook")
                slot_num = int(data.get("slot") or 1)
                launch = data.get("launch", None)
                st = hub.streams.get(ser)
                wda_base = st._wda_base if st else None
                wda_sid = st._session_id if st else None
                if st and not wda_base:
                    wda_base = st._probe_wda_ready(force=True)
                    wda_sid = st._session_id
                self._json(hub.containers.restore_slot(ser, app_id, slot_num, launch=launch, wda_base=wda_base, wda_sid=wda_sid))
            elif u.path == "/api/containers/rrs_config":
                ser = str(data.get("serial") or "")
                self._json({"ok": True, "rrs": hub.containers.set_rrs_config(ser, data)})
            elif u.path == "/api/containers/clear":
                ser = str(data.get("serial") or "")
                app_id = str(data.get("app") or "facebook")
                slot_num = int(data.get("slot") or 1)
                self._json(hub.containers.clear_slot(ser, app_id, slot_num))
            elif u.path == "/api/containers/meta":
                ser = str(data.get("serial") or "")
                app_id = str(data.get("app") or "facebook")
                slot_num = int(data.get("slot") or 1)
                self._json(hub.containers.update_slot_meta(ser, app_id, slot_num, label=data.get("label"), note=data.get("note"), bookmark=data.get("bookmark")))
            elif u.path == "/api/containers/ssh_config":
                cfg = hub.containers.set_ssh_config(user=data.get("user"), password=data.get("password"), port=data.get("port"))
                self._json({"ok": True, "ssh": {"user": cfg.get("user"), "port": cfg.get("port")}})
            elif u.path == "/api/clone_ipa":
                import ipa_cloner
                ipa_path = str(data.get("ipa_path") or "").strip()
                if not ipa_path:
                    paths = hub.pick_apks_cb() if callable(hub.pick_apks_cb) else []
                    ipa_path = paths[0] if paths else ""
                if not ipa_path:
                    self._json({"ok": False, "error": "No IPA selected"})
                    return
                res = ipa_cloner.clone_ipa(
                    ipa_path,
                    suffix=str(data.get("suffix") or "c2"),
                    new_name=data.get("name"),
                    min_os=data.get("min_os"),
                )
                if res.get("ok"):
                    hub.containers.register_custom_app(res["bundle_id"], res["display_name"])
                if res.get("ok") and data.get("install") and data.get("serials"):
                    sers = [str(x).strip() for x in data.get("serials", []) if str(x).strip()]
                    if sers:
                        res["install_job"] = hub.start_install_job(sers, [res["out_path"]])
                self._json(res)
            else:
                self.send_error(404)

        def do_GET(self):
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if u.path in ("/", "/index.html"):
                b = html_path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
            elif u.path in ("/containers", "/containers.html"):
                cp = html_path.with_name("containers.html")
                if not cp.is_file():
                    self.send_error(404)
                    return
                b = cp.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
            elif u.path == "/api/containers/state":
                ser = q.get("serial", "")
                app_id = q.get("app", "facebook")
                srv_port = int(self.server.server_address[1])
                self._json(hub.containers.get_state(ser, app_id, server_port=srv_port))
            elif u.path == "/api/containers/ssh_check":
                self._json(hub.containers.probe_ssh(q.get("serial", "")))
            elif u.path == "/api/containers/geoip":
                self._json(hub.containers.resolve_geoip(q.get("serial", "")))
            elif u.path == "/api/ui_settings":
                self._json(hub.load_ui_settings())
            elif u.path == "/api/devices":
                self._json(hub.list_devices())
            elif u.path == "/api/scan_otg":
                subs = [x.strip() for x in (q.get("subnets") or "").split(",") if x.strip()]
                found = hub.scan_otg(subs or None)
                self._json({"ok": True, "connected": found, "devices": hub.list_devices()})
            elif u.path == "/api/disconnect_otg":
                sers = [x.strip() for x in (q.get("serials") or q.get("serial") or "").split(",") if x.strip()]
                removed = hub.disconnect_otg(sers or None)
                self._json({"ok": True, "removed": removed, "devices": hub.list_devices()})
            elif u.path == "/api/open_url":
                url = q.get("url", "")
                if url and callable(hub.open_url_cb):
                    hub.open_url_cb(url)
                self._json({"ok": True})
            elif u.path == "/api/launch_airplay":
                ux_exe = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "uxplay-windows" / "uxplay-windows.exe"
                if not ux_exe.exists():
                    self._json({"ok": False, "error": f"uxplay-windows.exe not found at {ux_exe}"}, 404)
                else:
                    try:
                        no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                        subprocess.run(["sc", "start", "Bonjour Service"], capture_output=True, creationflags=no_win, timeout=3)
                    except Exception:
                        pass
                    try:
                        no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                        chk = subprocess.run(["tasklist", "/FI", "IMAGENAME eq uxplay-windows.exe"], capture_output=True, text=True, creationflags=no_win, timeout=3)
                        already = "uxplay-windows.exe" in (chk.stdout or "").lower()
                        if not already:
                            flags = no_win | getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                            subprocess.Popen([str(ux_exe)], cwd=str(ux_exe.parent), creationflags=flags)
                        self._json({"ok": True, "already_running": already, "path": str(ux_exe)})
                    except Exception as e:
                        self._json({"ok": False, "error": str(e)}, 500)
            elif u.path == "/api/box/state":
                self._json(hub.box.get_state(refresh_ports=q.get("ports") == "1"))
            elif u.path == "/api/box/connect":
                ctype = q.get("type", "serial")
                if ctype == "network":
                    ok, msg = hub.box.connect_network(q.get("ip", ""), int(q.get("port") or 3202))
                elif "ports" in q:
                    ports = [x.strip() for x in q.get("ports", "").split(",") if x.strip()]
                    ok, msg = hub.box.sync_serial_ports(ports)
                else:
                    ok, msg = hub.box.connect_serial(q.get("port", ""))
                self._json({"ok": ok, "msg": msg, "state": hub.box.get_state(refresh_ports=True)})
            elif u.path == "/api/box/disconnect":
                hub.box.disconnect()
                self._json({"ok": True, "state": hub.box.get_state()})
            elif u.path == "/api/box/cmd":
                act = q.get("action", "")
                ok, msg = False, "Unknown command"
                if act == "read_sys":
                    ok = hub.box.read_sys(); msg = "Reading device info..."
                elif act == "ch_mode":
                    ok = hub.box.set_channel_mode(int(q.get("ch", 0)), int(q.get("mode", 0))); msg = "Channel mode sent"
                elif act == "all_mode":
                    ok = hub.box.set_all_channels_mode(int(q.get("mode", 0))); msg = "All channels mode sent"
                elif act == "ch_restart":
                    ok = hub.box.restart_channel(int(q.get("ch", 0))); msg = "Channel restart sent"
                elif act == "all_restart":
                    ok = hub.box.restart_all_channels(); msg = "All channels restart sent"
                elif act == "fan":
                    ok = hub.box.set_fan_speed(int(q.get("val", 3))); msg = "Fan speed sent"
                elif act == "startup":
                    ok = hub.box.set_startup_mode(int(q.get("val", 1))); msg = "Startup mode sent"
                elif act == "power":
                    ok = hub.box.set_board_power(int(q.get("val", 1))); msg = "Board power sent"
                elif act == "net_cfg":
                    ok, msg = hub.box.set_network_config(q.get("ip", ""), q.get("mask", ""), q.get("gateway", ""))
                self._json({"ok": ok, "msg": msg, "state": hub.box.get_state()})
            elif u.path == "/api/states":
                self._json({k: v.state for k, v in hub.streams.items()})
            elif u.path == "/api/wda_states":
                self._json({
                    k: {
                        "state": v.state,
                        "wda_ready": bool(v._wda_base),
                        "wda_error": str(getattr(v, "_wda_error", "") or ""),
                    }
                    for k, v in hub.streams.items()
                })
            elif u.path == "/api/action":
                sers = [x.strip() for x in (q.get("serials") or q.get("serial") or "").split(",") if x.strip()]
                for s in sers:
                    hub.action(s, q.get("kind", ""), q.get("x"), q.get("y"), q.get("w"), q.get("val"))
                self._json({"ok": True, "count": len(sers)})
            elif u.path == "/api/packages":
                sers = [x.strip() for x in (q.get("serials") or q.get("serial") or "").split(",") if x.strip()]
                all_pkgs: dict[str, str] = {}
                for s in sers:
                    for item in hub.list_packages(s):
                        all_pkgs.setdefault(item["pkg"], item["label"])
                items = sorted(({"pkg": k, "label": v} for k, v in all_pkgs.items()),
                               key=lambda x: (x["label"].lower(), x["pkg"].lower()))
                self._json({"ok": True, "packages": items})
            elif u.path == "/api/rename_device":
                sers = [x.strip() for x in (q.get("serials") or q.get("serial") or "").split(",") if x.strip()]
                nm = q.get("name", "")
                res = {"ok": True}
                for s in sers:
                    res = hub.rename_device(s, nm)
                self._json(res)
            elif u.path == "/api/start_push_files":
                sers = [x.strip() for x in (q.get("serials") or q.get("serial") or "").split(",") if x.strip()]
                dest = q.get("dest", "/Downloads")
                paths = hub.pick_files_cb() if callable(hub.pick_files_cb) else []
                if sers and paths:
                    self._json(hub.start_push_job(sers, paths, dest))
                else:
                    self._json({"ok": True, "count": 0, "items": []})
            elif u.path == "/api/start_install_apks":
                sers = [x.strip() for x in (q.get("serials") or q.get("serial") or "").split(",") if x.strip()]
                paths = hub.pick_apks_cb() if callable(hub.pick_apks_cb) else []
                if sers and paths:
                    self._json(hub.start_install_job(sers, paths))
                else:
                    self._json({"ok": True, "count": 0, "items": []})
            elif u.path == "/api/install_status":
                self._json(hub.get_install_job(q.get("job_id", "")))
            elif u.path == "/api/uninstall_apks":
                sers = [x.strip() for x in (q.get("serials") or q.get("serial") or "").split(",") if x.strip()]
                pkgs = [x.strip() for x in (q.get("pkgs") or "").split(",") if x.strip()]
                results = []
                if sers and pkgs:
                    with cf.ThreadPoolExecutor(max_workers=min(6, len(sers))) as ex:
                        for ser, r_list in zip(sers, ex.map(lambda s: hub.uninstall_apks(s, pkgs), sers)):
                            for item in r_list:
                                results.append({"serial": ser, **item})
                self._json({"ok": True, "devices": len(sers), "results": results})
            elif u.path.startswith("/api/ctl/"):
                ok = hub.control(q.get("serial", ""), u.path.rsplit("/", 1)[1], q)
                self._json({"ok": ok})
            elif u.path == "/api/settings":
                if q:
                    hub.set_params(q.get("size"), q.get("fps"), q.get("quality"), q.get("screen_off"))
                self._json(hub.params)
            elif u.path == "/api/stop":
                s = hub.streams.pop(q.get("serial", ""), None)
                if s:
                    s.stop()
                self._json({"ok": True})
            elif u.path == "/api/frames":
                import struct
                sers = [x.strip() for x in (q.get("serials") or "").split(",") if x.strip()]
                seqs_raw = [x.strip() for x in (q.get("seqs") or "").split(",")]
                chunks = []
                for idx, ser in enumerate(sers):
                    st = hub.ensure(ser)
                    try:
                        cseq = int(seqs_raw[idx]) if idx < len(seqs_raw) and seqs_raw[idx] else -1
                    except Exception:
                        cseq = -1
                    with st.cond:
                        jpg, cur_seq = st.frame, st.seq
                    if jpg and cur_seq != cseq:
                        sb = ser.encode("utf-8")
                        chunks.append(struct.pack(">HII", len(sb), cur_seq & 0xFFFFFFFF, len(jpg)) + sb + jpg)
                body = b"".join(chunks)
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                if body:
                    self.wfile.write(body)
            elif u.path == "/stream":
                st = hub.ensure(q.get("serial", ""))
                try:
                    self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                except Exception:
                    pass
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=f")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                seq = -1
                try:
                    while True:
                        fr, seq2 = st.wait_frame(seq, 3.0)
                        if fr is None or seq2 == seq:
                            continue
                        seq = seq2
                        self.wfile.write(b"--f\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(fr) + fr + b"\r\n")
                        self.wfile.flush()
                except Exception:
                    pass
            else:
                self.send_error(404)

    class _Srv(ThreadingHTTPServer):
        daemon_threads = True
        request_queue_size = 512

    return _Srv(("0.0.0.0", 0), H)
