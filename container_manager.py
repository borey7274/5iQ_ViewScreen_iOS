"""200-Slot Multi-Container & RRS (Reset/Restore + Spoof) Manager for iOS (Dopamine Rootless SSH & WDA)."""
from __future__ import annotations

import asyncio
import json
import os
import random
import shlex
import socket
import subprocess
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

import requests

MAX_SLOTS = 200

DEFAULT_APPS: list[dict[str, str]] = [
    {"id": "facebook", "name": "Facebook", "bundle_id": "com.facebook.Facebook", "icon": "📘"},
    {"id": "messenger", "name": "Messenger", "bundle_id": "com.facebook.Messenger", "icon": "💬"},
    {"id": "snapchat", "name": "Snapchat", "bundle_id": "com.toyopagroup.picaboo", "icon": "👻"},
    {"id": "instagram", "name": "Instagram", "bundle_id": "com.burbn.instagram", "icon": "📸"},
    {"id": "tiktok", "name": "TikTok", "bundle_id": "com.zhiliaoapp.musically", "icon": "🎵"},
    {"id": "chrome", "name": "Chrome", "bundle_id": "com.google.chrome.ios", "icon": "🌐"},
    {"id": "aida64", "name": "AIDA64", "bundle_id": "com.finalwire.aida64", "icon": "🔧"},
]

IOS_MODELS: list[dict] = [
    {"name": "iPhone 6s", "machine": "iPhone8,1", "board": "N71AP", "w": 375, "h": 667, "scale": 2},
    {"name": "iPhone 6s Plus", "machine": "iPhone8,2", "board": "N66AP", "w": 414, "h": 736, "scale": 3},
    {"name": "iPhone SE (1st)", "machine": "iPhone8,4", "board": "N69AP", "w": 320, "h": 568, "scale": 2},
    {"name": "iPhone 7", "machine": "iPhone9,1", "board": "D10AP", "w": 375, "h": 667, "scale": 2},
    {"name": "iPhone 7 Plus", "machine": "iPhone9,2", "board": "D11AP", "w": 414, "h": 736, "scale": 3},
    {"name": "iPhone 8", "machine": "iPhone10,1", "board": "D20AP", "w": 375, "h": 667, "scale": 2},
    {"name": "iPhone 8 Plus", "machine": "iPhone10,2", "board": "D21AP", "w": 414, "h": 736, "scale": 3},
    {"name": "iPhone X (GSM)", "machine": "iPhone10,6", "board": "D221AP", "w": 375, "h": 812, "scale": 3},
    {"name": "iPhone XR", "machine": "iPhone11,8", "board": "N841AP", "w": 414, "h": 896, "scale": 2},
    {"name": "iPhone XS", "machine": "iPhone11,2", "board": "D321AP", "w": 375, "h": 812, "scale": 3},
    {"name": "iPhone XS Max", "machine": "iPhone11,6", "board": "D331pAP", "w": 414, "h": 896, "scale": 3},
    {"name": "iPhone 11", "machine": "iPhone12,1", "board": "N104AP", "w": 414, "h": 896, "scale": 2},
    {"name": "iPhone 11 Pro", "machine": "iPhone12,3", "board": "D421AP", "w": 375, "h": 812, "scale": 3},
    {"name": "iPhone 11 Pro Max", "machine": "iPhone12,5", "board": "D431AP", "w": 414, "h": 896, "scale": 3},
    {"name": "iPhone SE (2nd)", "machine": "iPhone12,8", "board": "D79AP", "w": 375, "h": 667, "scale": 2},
    {"name": "iPhone 12 mini", "machine": "iPhone13,1", "board": "D52gAP", "w": 375, "h": 812, "scale": 3},
    {"name": "iPhone 12", "machine": "iPhone13,2", "board": "D53gAP", "w": 390, "h": 844, "scale": 3},
    {"name": "iPhone 12 Pro", "machine": "iPhone13,3", "board": "D53pAP", "w": 390, "h": 844, "scale": 3},
    {"name": "iPhone 12 Pro Max", "machine": "iPhone13,4", "board": "D54pAP", "w": 428, "h": 926, "scale": 3},
    {"name": "iPhone 13 mini", "machine": "iPhone14,4", "board": "D16AP", "w": 375, "h": 812, "scale": 3},
    {"name": "iPhone 13", "machine": "iPhone14,5", "board": "D17AP", "w": 390, "h": 844, "scale": 3},
    {"name": "iPhone 13 Pro", "machine": "iPhone14,2", "board": "D63AP", "w": 390, "h": 844, "scale": 3},
    {"name": "iPhone 13 Pro Max", "machine": "iPhone14,3", "board": "D64AP", "w": 428, "h": 926, "scale": 3},
    {"name": "iPhone SE (3rd)", "machine": "iPhone14,6", "board": "D49AP", "w": 375, "h": 667, "scale": 2},
    {"name": "iPhone 14", "machine": "iPhone14,7", "board": "D27AP", "w": 390, "h": 844, "scale": 3},
    {"name": "iPhone 14 Plus", "machine": "iPhone14,8", "board": "D28AP", "w": 428, "h": 926, "scale": 3},
    {"name": "iPhone 14 Pro", "machine": "iPhone15,2", "board": "D73AP", "w": 393, "h": 852, "scale": 3},
    {"name": "iPhone 14 Pro Max", "machine": "iPhone15,3", "board": "D74AP", "w": 430, "h": 932, "scale": 3},
    {"name": "iPhone 15", "machine": "iPhone15,4", "board": "D37AP", "w": 393, "h": 852, "scale": 3},
    {"name": "iPhone 15 Plus", "machine": "iPhone15,5", "board": "D38AP", "w": 430, "h": 932, "scale": 3},
    {"name": "iPhone 15 Pro", "machine": "iPhone16,1", "board": "D83AP", "w": 393, "h": 852, "scale": 3},
    {"name": "iPhone 15 Pro Max", "machine": "iPhone16,2", "board": "D84AP", "w": 430, "h": 932, "scale": 3},
    {"name": "iPhone 16", "machine": "iPhone17,3", "board": "D47AP", "w": 393, "h": 852, "scale": 3},
    {"name": "iPhone 16 Plus", "machine": "iPhone17,4", "board": "D48AP", "w": 430, "h": 932, "scale": 3},
    {"name": "iPhone 16 Pro", "machine": "iPhone17,1", "board": "D93AP", "w": 402, "h": 874, "scale": 3},
    {"name": "iPhone 16 Pro Max", "machine": "iPhone17,2", "board": "D94AP", "w": 440, "h": 956, "scale": 3},
    {"name": "iPhone 17", "machine": "iPhone18,3", "board": "D92AP", "w": 402, "h": 874, "scale": 3},
    {"name": "iPhone 17 Pro", "machine": "iPhone18,1", "board": "D93pAP", "w": 402, "h": 874, "scale": 3},
    {"name": "iPhone 17 Pro Max", "machine": "iPhone18,2", "board": "D95AP", "w": 440, "h": 956, "scale": 3},
]

IOS_VERSIONS: list[tuple[str, str]] = [
    ("16.1.2", "20B110"), ("16.3", "20D47"), ("16.5", "20F66"), ("16.7.2", "20H115"),
    ("17.4.2", "21E236"), ("17.6.1", "21G93"),
    ("18.1", "22B83"), ("18.4.1", "22E252"), ("18.7.2", "22H124"),
    ("26.1.2", "23B101"), ("26.2", "23C55"),
]

LOCATION_PRESETS: dict[str, dict] = {
    "auto": {"id": "auto", "label": "Auto Location (by VPN/Proxy)", "lat": None, "lon": None, "city": "", "country": "", "countryCode": "", "timezone": "", "locale": "", "carrier": ""},
    "off": {"id": "off", "label": "OFF Location (Real GPS)", "lat": None, "lon": None, "city": "", "country": "", "countryCode": "", "timezone": "", "locale": "", "carrier": ""},
    "vn": {"id": "vn", "label": "Vietnam (Hanoi)", "lat": 21.0285, "lon": 105.8542, "city": "Hanoi", "country": "Vietnam", "countryCode": "VN", "timezone": "Asia/Ho_Chi_Minh", "locale": "vi_VN", "carrier": "Viettel"},
    "us": {"id": "us", "label": "United States (New York)", "lat": 40.7128, "lon": -74.0060, "city": "New York", "country": "United States", "countryCode": "US", "timezone": "America/New_York", "locale": "en_US", "carrier": "T-Mobile"},
    "de": {"id": "de", "label": "Germany (Leipzig/Berlin)", "lat": 51.3397, "lon": 12.3731, "city": "Leipzig", "country": "Germany", "countryCode": "DE", "timezone": "Europe/Berlin", "locale": "de_DE", "carrier": "O2 DE"},
    "sa": {"id": "sa", "label": "Saudi Arabia (Riyadh)", "lat": 24.7136, "lon": 46.6753, "city": "Riyadh", "country": "Saudi Arabia", "countryCode": "SA", "timezone": "Asia/Riyadh", "locale": "ar_SA", "carrier": "STC"},
    "kr": {"id": "kr", "label": "Korea (Seoul)", "lat": 37.5665, "lon": 126.9780, "city": "Seoul", "country": "South Korea", "countryCode": "KR", "timezone": "Asia/Seoul", "locale": "ko_KR", "carrier": "SK Telecom"},
    "jp": {"id": "jp", "label": "Japan (Tokyo)", "lat": 35.6762, "lon": 139.6503, "city": "Tokyo", "country": "Japan", "countryCode": "JP", "timezone": "Asia/Tokyo", "locale": "ja_JP", "carrier": "Docomo"},
}

DEFAULT_RRS_CONFIG: dict = {
    "spoof_mode": "random",       # random | select
    "fixed_model": "iPhone 15 Pro Max",
    "fixed_ios": "18.4.1",
    "ios_min": "16.1.2",
    "ios_max": "26.2",
    "model_min": "iPhone X (GSM)",
    "model_max": "iPhone 17 Pro Max",
    "location_mode": "auto",      # auto | home | walking | driving
    "location_preset": "auto",    # auto | off | vn | us | de | sa | kr | jp | random
    "auto_open": True,
    "keychain_reset": True,
    "spoof_flags": {
        "screen_size": True,
        "device_name": True,
        "wifi_sim": True,
        "language": True,
        "timezone": True,
        "contacts": True,
        "ver_app_org": True,
    },
}


def get_lan_ip() -> str:
    """Return best LAN IPv4 address for iPhone Safari access."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except Exception:
        pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip
    except Exception:
        pass
    return "127.0.0.1"


def _rand_mac() -> str:
    b = [random.randint(0, 255) for _ in range(6)]
    b[0] = (b[0] & 0xFE) | 0x02
    return ":".join(f"{x:02x}" for x in b)


def _rand_serial() -> str:
    chars = "CDFGHJKLMNPQRTVWXYZ0123456789"
    return "F2L" + "".join(random.choice(chars) for _ in range(9))


class ContainerManager:
    """Manages 200 isolated app slots per device & app, backed by JSON + iOS SSH container/keychain/spoof swap."""

    def __init__(self, db_path: Path | None = None):
        self.db_path = db_path or (Path(__file__).resolve().parent / "containers_db.json")
        self.lock = threading.Lock()
        self._db: dict = self._load()

    def _load(self) -> dict:
        try:
            if self.db_path.is_file():
                data = json.loads(self.db_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    data.setdefault("ssh", {"user": "root", "password": "alpine", "port": 22})
                    data.setdefault("devices", {})
                    return data
        except Exception:
            pass
        return {"ssh": {"user": "root", "password": "alpine", "port": 22}, "devices": {}}

    def _save(self) -> None:
        try:
            tmp = self.db_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._db, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.db_path)
        except Exception:
            pass

    def get_ssh_config(self) -> dict:
        with self.lock:
            return dict(self._db.get("ssh") or {"user": "root", "password": "alpine", "port": 22})

    def set_ssh_config(self, user: str | None = None, password: str | None = None, port: int | None = None) -> dict:
        with self.lock:
            cfg = self._db.setdefault("ssh", {"user": "root", "password": "alpine", "port": 22})
            if user is not None and user.strip():
                cfg["user"] = user.strip()
            if password is not None:
                cfg["password"] = password
            if port is not None and int(port) > 0:
                cfg["port"] = int(port)
            self._save()
            return dict(cfg)

    def resolve_app(self, app_id: str) -> dict[str, str]:
        key = (app_id or "facebook").strip().lower()
        for a in DEFAULT_APPS + list(self._db.get("custom_apps") or []):
            if a["id"].lower() == key or a["bundle_id"].lower() == key:
                return a
        return {"id": key, "name": app_id, "bundle_id": app_id, "icon": "📱"}

    def register_custom_app(self, bundle_id: str, name: str, icon: str = "🧬") -> dict:
        bid = (bundle_id or "").strip()
        if not bid:
            return {}
        with self.lock:
            ca = self._db.setdefault("custom_apps", [])
            for a in DEFAULT_APPS + ca:
                if a["bundle_id"].lower() == bid.lower():
                    return a
            item = {"id": bid, "name": (name or bid).strip()[:28], "bundle_id": bid, "icon": icon}
            ca.append(item)
            self._save()
            return item

    def _dev_entry(self, serial: str) -> dict:
        devs = self._db.setdefault("devices", {})
        dev = devs.setdefault(serial, {})
        rrs = dev.setdefault("_rrs", json.loads(json.dumps(DEFAULT_RRS_CONFIG)))
        for k, v in DEFAULT_RRS_CONFIG.items():
            if k not in rrs:
                rrs[k] = json.loads(json.dumps(v)) if isinstance(v, dict) else v
        return dev

    def _dev_app_entry(self, serial: str, app_id: str) -> dict:
        dev = self._dev_entry(serial)
        app = self.resolve_app(app_id)
        entry = dev.setdefault(app["id"], {"active_slot": 0, "slots": {}})
        entry.setdefault("active_slot", 0)
        entry.setdefault("slots", {})
        return entry

    def get_rrs_config(self, serial: str) -> dict:
        with self.lock:
            return json.loads(json.dumps(self._dev_entry(serial)["_rrs"]))

    def set_rrs_config(self, serial: str, patch: dict) -> dict:
        with self.lock:
            dev = self._dev_entry(serial)
            rrs = dev["_rrs"]
            for k in ("spoof_mode", "fixed_model", "fixed_ios", "ios_min", "ios_max", "model_min", "model_max", "location_mode", "location_preset"):
                if k in patch and patch[k] is not None:
                    rrs[k] = str(patch[k])
            for k in ("auto_open", "keychain_reset"):
                if k in patch:
                    rrs[k] = bool(patch[k])
            if isinstance(patch.get("spoof_flags"), dict):
                flags = rrs.setdefault("spoof_flags", {})
                for fk, fv in patch["spoof_flags"].items():
                    flags[fk] = bool(fv)
            self._save()
            return json.loads(json.dumps(rrs))

    def get_state(self, serial: str, app_id: str, server_port: int = 0) -> dict:
        app = self.resolve_app(app_id)
        with self.lock:
            dev = self._dev_entry(serial)
            rrs_cfg = json.loads(json.dumps(dev["_rrs"]))
            entry = self._dev_app_entry(serial, app["id"])
            active_slot = int(entry.get("active_slot") or 0)
            raw_slots = entry.get("slots") or {}
            slots_out = []
            used_count = 0
            for idx in range(1, MAX_SLOTS + 1):
                s = raw_slots.get(str(idx)) or {}
                st = s.get("status") or "empty"
                if idx == active_slot and st == "empty":
                    st = "active"
                if st != "empty":
                    used_count += 1
                prof = s.get("profile") or {}
                slots_out.append({
                    "slot": idx,
                    "status": "active" if idx == active_slot else st,
                    "label": s.get("label") or "",
                    "note": s.get("note") or "",
                    "bookmark": bool(s.get("bookmark", False)),
                    "updated_at": s.get("updated_at") or "",
                    "model_summary": f"{prof.get('model_name', '')} {prof.get('ios_version', '')}".strip(),
                    "country": prof.get("countryCode") or "",
                    "profile": prof,
                })
        lan_ip = get_lan_ip()
        lan_url = f"http://{lan_ip}:{server_port}/containers?serial={serial}&app={app['id']}" if server_port else ""
        with self.lock:
            all_apps = DEFAULT_APPS + list(self._db.get("custom_apps") or [])
        return {
            "ok": True,
            "serial": serial,
            "app": app,
            "apps": all_apps,
            "active_slot": active_slot,
            "used_count": used_count,
            "max_slots": MAX_SLOTS,
            "slots": slots_out,
            "lan_url": lan_url,
            "ssh": {"user": self.get_ssh_config().get("user", "root"), "port": self.get_ssh_config().get("port", 22)},
            "rrs": rrs_cfg,
            "models": [m["name"] for m in IOS_MODELS],
            "ios_versions": [v[0] for v in IOS_VERSIONS],
            "location_presets": list(LOCATION_PRESETS.values()) + [{"id": "random", "label": "Global Random"}],
        }

    def update_slot_meta(
        self,
        serial: str,
        app_id: str,
        slot_num: int,
        label: str | None = None,
        note: str | None = None,
        bookmark: bool | None = None,
    ) -> dict:
        slot_num = max(1, min(MAX_SLOTS, int(slot_num)))
        app = self.resolve_app(app_id)
        with self.lock:
            entry = self._dev_app_entry(serial, app_id)
            s = entry["slots"].setdefault(str(slot_num), {"status": "saved", "label": "", "note": "", "bookmark": False, "updated_at": ""})
            if label is not None:
                s["label"] = label.strip()[:48]
            if note is not None:
                s["note"] = note.strip()[:200]
            if bookmark is not None:
                s["bookmark"] = bool(bookmark)
            if s.get("status") == "empty" and (s.get("label") or s.get("note") or s.get("bookmark")):
                s["status"] = "saved"
            s["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
            self._save()
        if serial:
            self._post_daemon_8200(serial, "/containers/meta", {"bundleId": app["bundle_id"], "slot": slot_num, "label": label, "note": note}, timeout=2.5)
        return {"ok": True, "slot": slot_num}

    # ---------------- GeoIP & Spoof Profile Generation ----------------
    def resolve_geoip(self, serial: str = "") -> dict:
        """Resolve public IP geolocation (preferring iPhone's own VPN/Proxy via SSH if available)."""
        if serial:
            tun = self._open_usb_ssh_tunnel(serial)
            if tun:
                host, port, stop_cb = tun
                try:
                    ok, out = self._run_ssh(
                        host,
                        port,
                        "export PATH='/var/jb/usr/bin:/usr/bin:/bin:$PATH'; curl -fsSL --max-time 4 https://ipwho.is/ 2>/dev/null || true",
                        timeout=6.0,
                    )
                    if ok and out.strip().startswith("{"):
                        j = json.loads(out.strip())
                        if j.get("success", True) and j.get("latitude") is not None:
                            cc = str(j.get("country_code") or "US").upper()
                            return {
                                "ok": True,
                                "source": "iphone",
                                "ip": j.get("ip", ""),
                                "lat": float(j["latitude"]),
                                "lon": float(j["longitude"]),
                                "city": j.get("city", ""),
                                "country": j.get("country", ""),
                                "countryCode": cc,
                                "timezone": (j.get("timezone") or {}).get("id") or "UTC",
                                "locale": f"{cc.lower()}_{cc}" if cc != "US" else "en_US",
                                "carrier": ((j.get("connection") or {}).get("isp") or "Carrier")[:20],
                            }
                except Exception:
                    pass
                finally:
                    stop_cb()
        try:
            r = requests.get("http://ip-api.com/json/?fields=status,country,countryCode,city,lat,lon,timezone,isp,query", timeout=4.0)
            if r.status_code == 200:
                j = r.json()
                if j.get("status") == "success":
                    cc = str(j.get("countryCode") or "US").upper()
                    lang_map = {"VN": "vi_VN", "DE": "de_DE", "KR": "ko_KR", "JP": "ja_JP", "SA": "ar_SA", "KH": "km_KH", "TH": "th_TH", "FR": "fr_FR", "GB": "en_GB", "US": "en_US"}
                    return {
                        "ok": True,
                        "source": "pc",
                        "ip": j.get("query", ""),
                        "lat": float(j["lat"]),
                        "lon": float(j["lon"]),
                        "city": j.get("city", ""),
                        "country": j.get("country", ""),
                        "countryCode": cc,
                        "timezone": j.get("timezone") or "UTC",
                        "locale": lang_map.get(cc, f"en_{cc}"),
                        "carrier": str(j.get("isp") or "Carrier")[:20],
                    }
        except Exception:
            pass
        return {"ok": False, **LOCATION_PRESETS["us"]}

    def _generate_profile(self, rrs_cfg: dict, bundle_id: str, geo: dict | None = None) -> dict:
        if rrs_cfg.get("spoof_mode") == "select":
            fname = rrs_cfg.get("fixed_model") or "iPhone 15 Pro Max"
            model = next((m for m in IOS_MODELS if m["name"] == fname), IOS_MODELS[-1])
            fios = rrs_cfg.get("fixed_ios") or "18.4.1"
            ios_ver, build_num = next((v for v in IOS_VERSIONS if v[0] == fios), IOS_VERSIONS[-1])
        else:
            m_names = [m["name"] for m in IOS_MODELS]
            try:
                i_lo = m_names.index(rrs_cfg.get("model_min", m_names[0]))
            except ValueError:
                i_lo = 0
            try:
                i_hi = m_names.index(rrs_cfg.get("model_max", m_names[-1]))
            except ValueError:
                i_hi = len(m_names) - 1
            if i_lo > i_hi:
                i_lo, i_hi = i_hi, i_lo
            model = random.choice(IOS_MODELS[i_lo:i_hi + 1])

            v_list = [v[0] for v in IOS_VERSIONS]
            try:
                v_lo = v_list.index(rrs_cfg.get("ios_min", v_list[0]))
            except ValueError:
                v_lo = 0
            try:
                v_hi = v_list.index(rrs_cfg.get("ios_max", v_list[-1]))
            except ValueError:
                v_hi = len(v_list) - 1
            if v_lo > v_hi:
                v_lo, v_hi = v_hi, v_lo
            ios_ver, build_num = random.choice(IOS_VERSIONS[v_lo:v_hi + 1])

        preset_id = rrs_cfg.get("location_preset", "auto")
        if preset_id == "random":
            loc = random.choice([v for k, v in LOCATION_PRESETS.items() if k not in ("auto", "off")])
        elif preset_id == "auto":
            loc = geo or LOCATION_PRESETS["us"]
        elif preset_id == "off":
            loc = LOCATION_PRESETS["off"]
        else:
            loc = LOCATION_PRESETS.get(preset_id, LOCATION_PRESETS["us"])

        jitter_lat = (loc["lat"] + random.uniform(-0.015, 0.015)) if loc.get("lat") is not None else None
        jitter_lon = (loc["lon"] + random.uniform(-0.015, 0.015)) if loc.get("lon") is not None else None

        flags = rrs_cfg.get("spoof_flags") or {}
        return {
            "enabled": True,
            "target_bundle": bundle_id,
            "model_name": model["name"],
            "hw_machine": model["machine"],
            "hw_model": model["board"],
            "ios_version": ios_ver,
            "build_number": build_num,
            "device_name": f"iPhone-{random.randint(1000, 9999)}" if flags.get("device_name", True) else "",
            "idfv": str(uuid.uuid4()).upper(),
            "idfa": str(uuid.uuid4()).upper(),
            "serial_num": _rand_serial(),
            "screen_w": model["w"] if flags.get("screen_size", True) else 0,
            "screen_h": model["h"] if flags.get("screen_size", True) else 0,
            "scale": model["scale"] if flags.get("screen_size", True) else 0,
            "wifi_ssid": f"WiFi_{random.randint(100, 999)}" if flags.get("wifi_sim", True) else "",
            "wifi_bssid": _rand_mac() if flags.get("wifi_sim", True) else "",
            "carrier": loc.get("carrier") or "T-Mobile" if flags.get("wifi_sim", True) else "",
            "locale": loc.get("locale") or "en_US" if flags.get("language", True) else "",
            "timezone": loc.get("timezone") or "America/New_York" if flags.get("timezone", True) else "",
            "location_mode": rrs_cfg.get("location_mode", "auto"),
            "location_enabled": preset_id != "off" and jitter_lat is not None,
            "lat": round(jitter_lat, 6) if jitter_lat is not None else None,
            "lon": round(jitter_lon, 6) if jitter_lon is not None else None,
            "city": loc.get("city") or "",
            "country": loc.get("country") or "",
            "countryCode": loc.get("countryCode") or "",
            "spoof_contacts": bool(flags.get("contacts", True)),
            "ver_app_org": bool(flags.get("ver_app_org", True)),
        }

    # ---------------- SSH / USB Tunnel Execution ----------------
    def _open_usb_ssh_tunnel(self, serial: str, ports: tuple[int, ...] = (22, 44, 2222)):
        """Try opening a local TCP forward to the iPhone's SSH port via usbmux. Returns (host, port, stop_cb) or None."""
        if ":" in serial:
            host = serial.split(":", 1)[0]
            cfg_p = int(self.get_ssh_config().get("port") or 22)
            for p in (cfg_p, 22, 44, 2222):
                try:
                    with socket.create_connection((host, p), timeout=0.6) as s:
                        banner = s.recv(32)
                        if b"SSH" in banner or len(banner) > 0:
                            return host, p, (lambda: None)
                except Exception:
                    continue
            return None

        try:
            from pymobiledevice3.tcp_forwarder import UsbmuxTcpForwarder
        except Exception:
            return None

        cfg_p = int(self.get_ssh_config().get("port") or 22)
        try_ports = tuple(dict.fromkeys((cfg_p, *ports)))
        ready = threading.Event()
        stop_ev = threading.Event()
        result: dict = {"port": 0, "dst": 0}

        def _bg():
            async def _run():
                for dst in try_ports:
                    if stop_ev.is_set():
                        return
                    ev = asyncio.Event()
                    f = UsbmuxTcpForwarder(serial, dst, 0, listening_event=ev)
                    task = asyncio.create_task(f.start())
                    try:
                        await asyncio.wait_for(ev.wait(), timeout=1.5)
                        with socket.create_connection(("127.0.0.1", f.listening_port), timeout=0.6) as s:
                            banner = s.recv(32)
                            if banner:
                                result["port"] = f.listening_port
                                result["dst"] = dst
                                ready.set()
                                while not stop_ev.is_set():
                                    await asyncio.sleep(0.1)
                                f.stop()
                                task.cancel()
                                return
                    except Exception:
                        pass
                    try:
                        f.stop()
                        task.cancel()
                    except Exception:
                        pass
                ready.set()

            try:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                loop.run_until_complete(_run())
                loop.close()
            except Exception:
                ready.set()

        t = threading.Thread(target=_bg, daemon=True)
        t.start()
        ready.wait(4.5)
        if result["port"]:
            return "127.0.0.1", result["port"], stop_ev.set
        stop_ev.set()
        return None

    def _run_ssh(self, host: str, port: int, remote_cmd: str, timeout: float = 15.0) -> tuple[bool, str]:
        cfg = self.get_ssh_config()
        user = cfg.get("user") or "root"
        pwd = cfg.get("password") or "alpine"
        askpass_file = None
        try:
            fd, askpass_path = tempfile.mkstemp(prefix="iq_ask_", suffix=".cmd")
            os.close(fd)
            askpass_file = Path(askpass_path)
            safe_pwd = pwd.replace("%", "%%").replace("^", "^^").replace("&", "^&").replace("|", "^|").replace("<", "^<").replace(">", "^>")
            askpass_file.write_text(f"@echo off\necho {safe_pwd}\n", encoding="ascii")

            env = os.environ.copy()
            env["SSH_ASKPASS"] = str(askpass_file)
            env["SSH_ASKPASS_REQUIRE"] = "force"
            env["DISPLAY"] = "dummy:0"

            cmd = [
                "ssh",
                "-o", "StrictHostKeyChecking=no",
                "-o", "UserKnownHostsFile=NUL",
                "-o", "ConnectTimeout=4",
                "-o", "NumberOfPasswordPrompts=1",
                "-p", str(port),
                f"{user}@{host}",
                remote_cmd,
            ]
            no_win = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            cp = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout, creationflags=no_win)
            out = (cp.stdout or "") + (cp.stderr or "")
            return cp.returncode == 0, out.strip()
        except Exception as e:
            return False, str(e)
        finally:
            if askpass_file:
                try:
                    askpass_file.unlink(missing_ok=True)
                except Exception:
                    pass

    def _post_daemon_8200(self, serial: str, path: str, payload: dict, timeout: float = 12.0) -> dict | None:
        """Send JSON POST to 5iq_ios_daemon (port 8300/8200) over Wi-Fi or USB usbmux forwarder."""
        if ":" in serial:
            host = serial.split(":", 1)[0]
            for p in (8300, 8200):
                try:
                    r = requests.post(f"http://{host}:{p}{path}", json=payload, headers={"Connection": "close"}, timeout=timeout)
                    if r.status_code == 200:
                        return r.json()
                except Exception:
                    continue
            return None

        tun = self._open_usb_ssh_tunnel(serial, ports=(8300, 8200))
        if not tun:
            return None
        host, port, stop_cb = tun
        try:
            r = requests.post(f"http://{host}:{port}{path}", json=payload, headers={"Connection": "close"}, timeout=timeout)
            if r.status_code == 200:
                return r.json()
        except Exception:
            pass
        finally:
            stop_cb()
        return None

    def probe_ssh(self, serial: str) -> dict:
        if ":" in serial:
            host = serial.split(":", 1)[0]
            for p in (8300, 8200):
                try:
                    r = requests.get(f"http://{host}:{p}/status", timeout=1.0)
                    if r.status_code == 200 and r.json().get("daemon") == "5iq":
                        return {"ok": True, "ssh_ready": True, "detail": f"5iQ Daemon Connected (Port {p})"}
                except Exception:
                    pass
        else:
            tun82 = self._open_usb_ssh_tunnel(serial, ports=(8300, 8200))
            if tun82:
                h82, p82, stop82 = tun82
                try:
                    r = requests.get(f"http://{h82}:{p82}/status", timeout=1.2)
                    if r.status_code == 200 and r.json().get("daemon") == "5iq":
                        return {"ok": True, "ssh_ready": True, "detail": "5iQ Daemon Connected (USB — No OpenSSH needed)"}
                except Exception:
                    pass
                finally:
                    stop82()

        tun = self._open_usb_ssh_tunnel(serial)
        if not tun:
            return {
                "ok": False,
                "ssh_ready": False,
                "detail": "Daemon/SSH closed (install 5iq_ios_daemon or OpenSSH in Sileo)",
            }
        host, port, stop_cb = tun
        try:
            ok, out = self._run_ssh(host, port, "uname -m", timeout=6.0)
            return {
                "ok": ok,
                "ssh_ready": ok,
                "detail": f"SSH Connected ({out})" if ok else f"SSH Auth failed: {out[:120]}",
            }
        finally:
            stop_cb()

    def _ssh_apply_rrs(
        self,
        serial: str,
        bundle_id: str,
        prev_slot: int,
        target_slot: int,
        profile: dict | None = None,
        wipe_target: bool = False,
        keychain_reset: bool = True,
    ) -> tuple[bool, str]:
        """Swap iOS app Data Container + Keychain + Spoof Profile on Dopamine Rootless/Rootful via SSH."""
        tun = self._open_usb_ssh_tunnel(serial)
        if not tun:
            return False, "SSH unavailable"
        host, port, stop_cb = tun
        try:
            q_bid = shlex.quote(bundle_id)
            prof_json = json.dumps(profile or {}, ensure_ascii=False)
            q_prof = shlex.quote(prof_json)
            kc_flag = "1" if keychain_reset else "0"
            wipe_flag = "1" if wipe_target else "0"
            script = f"""
export PATH="/var/jb/usr/bin:/var/jb/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH"
BID={q_bid}
PREV={int(prev_slot)}
TARG={int(target_slot)}
WIPE={wipe_flag}
KC={kc_flag}
BASE="/var/mobile/5iQ_Containers/$BID"
SPOOF_DIR="/var/mobile/5iQ_Spoof"
mkdir -p "$BASE" "$SPOOF_DIR"
[ -d /var/jb/var/mobile ] && mkdir -p /var/jb/var/mobile/5iQ_Spoof || true

printf '%s' {q_prof} > "$SPOOF_DIR/active_profile.json"
chmod 644 "$SPOOF_DIR/active_profile.json" 2>/dev/null || true
if [ -d /var/jb/var/mobile/5iQ_Spoof ]; then
  cp -f "$SPOOF_DIR/active_profile.json" /var/jb/var/mobile/5iQ_Spoof/active_profile.json 2>/dev/null || true
  chmod 644 /var/jb/var/mobile/5iQ_Spoof/active_profile.json 2>/dev/null || true
fi

DATA=""
for d in /var/mobile/Containers/Data/Application/*; do
  [ -d "$d" ] || continue
  META="$d/.com.apple.mobile_container_manager.metadata.plist"
  if [ -f "$META" ] && grep -q "$BID" "$META" 2>/dev/null; then
    DATA="$d"
    break
  fi
done
if [ -z "$DATA" ]; then
  echo "ERR_NO_CONTAINER"
  exit 2
fi

pkill -9 -f "$BID" 2>/dev/null || true

if [ "$PREV" -gt 0 ] && [ "$PREV" -ne "$TARG" ]; then
  mkdir -p "$BASE/slot_$PREV"
  rm -rf "$BASE/slot_$PREV/Documents" "$BASE/slot_$PREV/Library" "$BASE/slot_$PREV/tmp" 2>/dev/null || true
  cp -a "$DATA/Documents" "$DATA/Library" "$DATA/tmp" "$BASE/slot_$PREV/" 2>/dev/null || true
fi

rm -rf "$DATA/Documents/"* "$DATA/Library/"* "$DATA/tmp/"* 2>/dev/null || true

if [ "$WIPE" = "1" ]; then
  rm -rf "$BASE/slot_$TARG" 2>/dev/null || true
fi

if [ "$KC" = "1" ] && command -v sqlite3 >/dev/null 2>&1 && [ -f /var/Keychains/keychain-2.db ]; then
  KC_DB="/var/Keychains/keychain-2.db"
  APP_TAG=$(echo "$BID" | awk -F. '{{print $NF}}')
  sqlite3 "$KC_DB" "DELETE FROM genp WHERE agrp LIKE '%$BID%' OR agrp LIKE '%$APP_TAG%'; DELETE FROM inet WHERE agrp LIKE '%$BID%'; DELETE FROM cert WHERE agrp LIKE '%$BID%'; DELETE FROM keys WHERE agrp LIKE '%$BID%';" 2>/dev/null || true
fi

if [ -d "$BASE/slot_$TARG" ]; then
  cp -a "$BASE/slot_$TARG/Documents" "$BASE/slot_$TARG/Library" "$BASE/slot_$TARG/tmp" "$DATA/" 2>/dev/null || true
  chown -R mobile:mobile "$DATA/Documents" "$DATA/Library" "$DATA/tmp" 2>/dev/null || true
  echo "SWAPPED_EXISTING"
else
  mkdir -p "$DATA/Documents" "$DATA/Library" "$DATA/tmp"
  chown -R mobile:mobile "$DATA/Documents" "$DATA/Library" "$DATA/tmp" 2>/dev/null || true
  echo "SWAPPED_FRESH"
fi
"""
            ok, out = self._run_ssh(host, port, script, timeout=25.0)
            if ok and ("SWAPPED_EXISTING" in out or "SWAPPED_FRESH" in out):
                return True, out.splitlines()[-1]
            return False, out[:180] or "SSH RRS failed"
        finally:
            stop_cb()

    def _launch_app(self, serial: str, bundle_id: str, wda_base: str | None = None, wda_sid: str | None = None) -> bool:
        if wda_base and wda_sid == "5iq-daemon":
            try:
                r = requests.post(f"{wda_base}/launch", json={"bundleId": bundle_id}, headers={"Connection": "close"}, timeout=4.0)
                if r.status_code == 200 and r.json().get("ok"):
                    return True
            except Exception:
                pass
        if wda_base and wda_sid and wda_sid != "5iq-daemon":
            hdrs = {"Connection": "close"}
            try:
                requests.post(f"{wda_base}/session/{wda_sid}/wda/apps/terminate", json={"bundleId": bundle_id}, headers=hdrs, timeout=2.5)
            except Exception:
                pass
            try:
                r = requests.post(f"{wda_base}/session/{wda_sid}/wda/apps/launch", json={"bundleId": bundle_id}, headers=hdrs, timeout=4.0)
                if r.status_code < 400:
                    return True
            except Exception:
                pass
        tun = self._open_usb_ssh_tunnel(serial)
        if tun:
            host, port, stop_cb = tun
            try:
                ok, _ = self._run_ssh(host, port, f"export PATH='/var/jb/usr/bin:/usr/bin:/bin:$PATH'; uiopen {shlex.quote('app-settings:' if bundle_id == 'com.apple.Preferences' else '')} 2>/dev/null || open {shlex.quote(bundle_id)} 2>/dev/null || true", timeout=5.0)
                return ok
            finally:
                stop_cb()
        return False

    def switch_slot(
        self,
        serial: str,
        app_id: str,
        slot_num: int,
        launch: bool = True,
        wda_base: str | None = None,
        wda_sid: str | None = None,
    ) -> dict:
        return self.restore_slot(serial, app_id, slot_num, launch=launch, wda_base=wda_base, wda_sid=wda_sid)

    def reset_slot(
        self,
        serial: str,
        app_id: str,
        slot_num: int,
        launch: bool | None = None,
        wda_base: str | None = None,
        wda_sid: str | None = None,
    ) -> dict:
        """Reset target slot: generate fresh spoof profile + wipe app container + clear keychain + optional auto-open."""
        slot_num = max(1, min(MAX_SLOTS, int(slot_num)))
        app = self.resolve_app(app_id)
        with self.lock:
            dev = self._dev_entry(serial)
            rrs_cfg = json.loads(json.dumps(dev["_rrs"]))
            entry = self._dev_app_entry(serial, app["id"])
            prev_slot = int(entry.get("active_slot") or 0)

        geo = self.resolve_geoip(serial) if rrs_cfg.get("location_preset") == "auto" else None
        profile = self._generate_profile(rrs_cfg, app["bundle_id"], geo=geo)
        do_launch = bool(rrs_cfg.get("auto_open", True)) if launch is None else bool(launch)
        kc_reset = bool(rrs_cfg.get("keychain_reset", True))

        swap_ok, swap_detail, launched = False, "", False
        mode = "profile_only"
        dj = None
        if wda_base and wda_sid == "5iq-daemon":
            try:
                dr = requests.post(
                    f"{wda_base}/containers/rrs",
                    json={"bundleId": app["bundle_id"], "prevSlot": prev_slot, "targetSlot": slot_num, "launch": do_launch, "wipeTarget": True, "keychainReset": kc_reset, "profile": profile},
                    headers={"Connection": "close"},
                    timeout=15.0,
                )
                if dr.status_code == 200:
                    dj = dr.json()
            except Exception:
                pass
        if dj is None:
            dj = self._post_daemon_8200(serial, "/containers/rrs", {"bundleId": app["bundle_id"], "prevSlot": prev_slot, "targetSlot": slot_num, "launch": do_launch, "wipeTarget": True, "keychainReset": kc_reset, "profile": profile})
        if dj and dj.get("ok"):
            swap_ok = True
            mode = "5iq_daemon_rrs"
            swap_detail = str(dj.get("detail") or "SWAPPED_FRESH")
            launched = bool(dj.get("launched"))

        if not swap_ok:
            swap_ok, swap_detail = self._ssh_apply_rrs(
                serial,
                app["bundle_id"],
                prev_slot,
                slot_num,
                profile=profile,
                wipe_target=True,
                keychain_reset=kc_reset,
            )
            mode = "ssh_rrs_reset" if swap_ok else "profile_only"

        now_s = datetime.now().strftime("%Y-%m-%d %H:%M")
        with self.lock:
            entry = self._dev_app_entry(serial, app["id"])
            if prev_slot > 0 and prev_slot != slot_num:
                ps = entry["slots"].setdefault(str(prev_slot), {"status": "saved", "label": "", "note": "", "bookmark": False, "updated_at": now_s})
                if ps.get("status") in ("active", "empty"):
                    ps["status"] = "saved"
                ps["updated_at"] = now_s
            ts = entry["slots"].setdefault(str(slot_num), {"status": "active", "label": "", "note": "", "bookmark": False, "updated_at": now_s})
            ts["status"] = "active"
            ts["label"] = ts.get("label") or datetime.now().strftime("%Y%m%d_%H%M%S")
            ts["profile"] = profile
            ts["updated_at"] = now_s
            entry["active_slot"] = slot_num
            self._save()

        launched = launched or (self._launch_app(serial, app["bundle_id"], wda_base, wda_sid) if do_launch else False)
        return {
            "ok": True,
            "action": "reset",
            "serial": serial,
            "app": app,
            "active_slot": slot_num,
            "prev_slot": prev_slot,
            "mode": mode,
            "swap_detail": swap_detail,
            "profile": profile,
            "launched": launched,
        }

    def restore_slot(
        self,
        serial: str,
        app_id: str,
        slot_num: int,
        launch: bool | None = None,
        wda_base: str | None = None,
        wda_sid: str | None = None,
    ) -> dict:
        """Restore/Switch to an existing slot: apply its saved spoof profile + swap container + optional auto-open."""
        slot_num = max(1, min(MAX_SLOTS, int(slot_num)))
        app = self.resolve_app(app_id)
        with self.lock:
            dev = self._dev_entry(serial)
            rrs_cfg = json.loads(json.dumps(dev["_rrs"]))
            entry = self._dev_app_entry(serial, app["id"])
            prev_slot = int(entry.get("active_slot") or 0)
            slot_obj = entry["slots"].get(str(slot_num)) or {}
            profile = slot_obj.get("profile")

        if not profile:
            geo = self.resolve_geoip(serial) if rrs_cfg.get("location_preset") == "auto" else None
            profile = self._generate_profile(rrs_cfg, app["bundle_id"], geo=geo)
        else:
            profile["target_bundle"] = app["bundle_id"]

        swap_ok, swap_detail = False, ""
        mode = "wda_only"
        do_launch = bool(rrs_cfg.get("auto_open", True)) if launch is None else bool(launch)
        launched = False
        dj = None
        if wda_base and wda_sid == "5iq-daemon":
            try:
                dr = requests.post(
                    f"{wda_base}/containers/rrs",
                    json={"bundleId": app["bundle_id"], "prevSlot": prev_slot, "targetSlot": slot_num, "launch": do_launch, "wipeTarget": False, "keychainReset": False, "profile": profile},
                    headers={"Connection": "close"},
                    timeout=15.0,
                )
                if dr.status_code == 200:
                    dj = dr.json()
            except Exception as e:
                swap_detail = str(e)[:120]
        if dj is None:
            dj = self._post_daemon_8200(serial, "/containers/rrs", {"bundleId": app["bundle_id"], "prevSlot": prev_slot, "targetSlot": slot_num, "launch": do_launch, "wipeTarget": False, "keychainReset": False, "profile": profile})
        if dj and dj.get("ok"):
            swap_ok = True
            mode = "5iq_daemon"
            swap_detail = str(dj.get("detail") or "SWAPPED")
            launched = bool(dj.get("launched"))

        if not swap_ok:
            swap_ok, swap_detail = self._ssh_apply_rrs(
                serial,
                app["bundle_id"],
                prev_slot,
                slot_num,
                profile=profile,
                wipe_target=False,
                keychain_reset=False,
            )
            mode = "ssh_swap" if swap_ok else "wda_only"

        now_s = datetime.now().strftime("%Y-%m-%d %H:%M")
        with self.lock:
            entry = self._dev_app_entry(serial, app["id"])
            if prev_slot > 0 and prev_slot != slot_num:
                ps = entry["slots"].setdefault(str(prev_slot), {"status": "saved", "label": "", "note": "", "bookmark": False, "updated_at": now_s})
                if ps.get("status") in ("active", "empty"):
                    ps["status"] = "saved"
                ps["updated_at"] = now_s
            ts = entry["slots"].setdefault(str(slot_num), {"status": "active", "label": "", "note": "", "bookmark": False, "updated_at": now_s})
            ts["status"] = "active"
            ts["profile"] = profile
            ts["updated_at"] = now_s
            entry["active_slot"] = slot_num
            self._save()

        launched = launched or (self._launch_app(serial, app["bundle_id"], wda_base, wda_sid) if do_launch else False)
        return {
            "ok": True,
            "action": "restore",
            "serial": serial,
            "app": app,
            "active_slot": slot_num,
            "prev_slot": prev_slot,
            "mode": mode,
            "swap_detail": swap_detail,
            "profile": profile,
            "launched": launched,
        }

    def clear_slot(self, serial: str, app_id: str, slot_num: int) -> dict:
        slot_num = max(1, min(MAX_SLOTS, int(slot_num)))
        app = self.resolve_app(app_id)
        dj = self._post_daemon_8200(serial, "/containers/clear", {"bundleId": app["bundle_id"], "slot": slot_num}, timeout=4.0) if serial else None
        if not (dj and dj.get("ok")):
            tun = self._open_usb_ssh_tunnel(serial)
            if tun:
                host, port, stop_cb = tun
                try:
                    q_bid = shlex.quote(app["bundle_id"])
                    self._run_ssh(host, port, f"rm -rf /var/mobile/5iQ_Containers/{q_bid}/slot_{int(slot_num)}", timeout=10.0)
                finally:
                    stop_cb()
        with self.lock:
            entry = self._dev_app_entry(serial, app["id"])
            entry["slots"].pop(str(slot_num), None)
            if int(entry.get("active_slot") or 0) == slot_num:
                entry["active_slot"] = 0
            self._save()
        return {"ok": True, "slot": slot_num}
