"""쥬비스 화면을 Nest Hub에 띄운다 (집 와이파이에 연결된 PC/라즈베리파이에서 실행).

사용법
  python cast_to_hub.py --scan                        # 집 안 Cast 기기 이름 찾기
  python cast_to_hub.py "거실 디스플레이" https://내-쥬비스-주소/hub
  python cast_to_hub.py "거실 디스플레이" https://.../hub --keep   # 꺼지면 다시 띄우기(계속 실행)
  python cast_to_hub.py --ip 192.168.0.23 https://.../hub          # 검색이 안 될 때 IP로 직접 연결
  python cast_to_hub.py --find                                     # 공유기가 두 대일 때 IP 범위를 훑어 Hub 찾기

--scan 에 Hub가 안 보이면(PC와 Hub의 와이파이가 다를 때 흔함) Google Home 앱 → Hub → 설정 →
기기 정보에서 IP 주소를 확인해 --ip 로 넘긴다. 두 네트워크 사이가 막혀 있으면 이 방법도 안 된다.

Nest Hub는 DashCast(웹페이지를 띄워 주는 Cast 앱)로 페이지를 연다.
DashCast는 https 페이지 안에서 열리므로, 쥬비스 주소도 https 여야 안정적으로 열린다.
"""
from __future__ import annotations

import argparse
import json
import socket
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import pychromecast
from pychromecast.controllers.dashcast import DashCastController

KEEP_CHECK_SEC = 60


def scan(ip: str | None = None) -> None:
    casts, browser = pychromecast.get_chromecasts(timeout=8, known_hosts=[ip] if ip else None)
    try:
        if not casts:
            print("Cast 기기를 찾지 못했어요. 같은 와이파이인지 확인하거나, --ip 로 Hub의 IP 주소를 지정해 보세요.")
            return
        for c in casts:
            info = c.cast_info
            print(f"- {info.friendly_name}  ({info.model_name}, {info.host})")
    finally:
        browser.stop_discovery()


# 국내 공유기·통신사 기본 주소 범위 (ipTIME 등, KT, SK브로드밴드, LG U+)
COMMON_PREFIXES = ["192.168.0", "192.168.1", "192.168.2", "172.30.1", "192.168.25", "192.168.219", "10.0.0", "10.0.1"]


def _cast_port_open(ip: str) -> bool:
    try:
        with socket.create_connection((ip, 8009), timeout=0.6):
            return True
    except OSError:
        return False


def _device_name(ip: str) -> str:
    """Cast 기기는 8008 포트에서 자기 이름을 알려준다."""
    try:
        with urllib.request.urlopen(f"http://{ip}:8008/setup/eureka_info?params=name,device_info", timeout=2) as r:
            info = json.loads(r.read().decode("utf-8"))
            model = (info.get("device_info") or {}).get("model_name", "")
            return f"{info.get('name', '?')}" + (f" ({model})" if model else "")
    except Exception:  # noqa: BLE001
        return "이름 확인 불가 (Cast 기기일 가능성)"


def sweep(prefixes: list[str]) -> None:
    """mDNS 검색이 다른 공유기를 넘지 못할 때, 주소 범위를 직접 훑어 Cast 기기(8009 포트)를 찾는다."""
    targets = [f"{p}.{i}" for p in prefixes for i in range(1, 255)]
    print(f"{', '.join(p + '.x' for p in prefixes)} 범위를 찾는 중… (최대 30초)")
    with ThreadPoolExecutor(max_workers=128) as ex:
        found = [ip for ip, ok in zip(targets, ex.map(_cast_port_open, targets)) if ok]
    if not found:
        print("찾지 못했어요. 두 공유기 사이가 막혀 있거나 다른 주소 범위를 쓰는 것 같아요.")
        print("맥의 와이파이를 Hub와 같은 공유기로 잠깐 바꾼 뒤 --scan 을 실행해 보세요.")
        return
    for ip in found:
        print(f"- {ip}  {_device_name(ip)}")
    print("\n위 IP로 화면 띄우기:  python cast_to_hub.py --ip <IP> \"<쥬비스 주소>\"")


def find(name: str | None, ip: str | None):
    hosts = [ip] if ip else None
    if name:
        casts, browser = pychromecast.get_listed_chromecasts(friendly_names=[name], timeout=10, known_hosts=hosts)
    else:
        casts, browser = pychromecast.get_chromecasts(timeout=10, known_hosts=hosts)
        casts = [c for c in casts if c.cast_info.host == ip]
    if not casts:
        browser.stop_discovery()
        if ip:
            sys.exit(f"{ip} 에서 Cast 기기를 찾지 못했어요. IP가 맞는지, 두 와이파이 사이 통신이 막혀 있지 않은지 확인하세요.")
        sys.exit(f"'{name}' 기기를 찾지 못했어요. --scan 으로 정확한 이름을 확인하거나 --ip 를 써 보세요.")
    cast = casts[0]
    cast.wait(timeout=10)
    return cast, browser


def show(cast, url: str, dash: DashCastController) -> None:
    dash.load_url(url, force=True)
    print(f"[{time.strftime('%H:%M:%S')}] 화면을 띄웠어요: {url}")


def main() -> None:
    ap = argparse.ArgumentParser(description="쥬비스 화면을 Nest Hub에 띄우기")
    ap.add_argument("device", nargs="?", help="Nest Hub 이름 (Google Home 앱에 보이는 이름)")
    ap.add_argument("url", nargs="?", help="쥬비스 hub 페이지 주소 (예: https://.../hub?key=...)")
    ap.add_argument("--scan", action="store_true", help="집 안 Cast 기기 목록 보기")
    ap.add_argument("--keep", action="store_true", help="다른 앱으로 바뀌거나 꺼지면 다시 띄우기")
    ap.add_argument("--ip", help="Hub의 IP 주소 (검색이 안 될 때 직접 연결)")
    ap.add_argument("--find", nargs="*", metavar="PREFIX",
                    help="IP 범위를 훑어 Cast 기기 찾기 (예: --find 192.168.0). 비우면 흔한 범위를 모두 찾는다")
    args = ap.parse_args()

    if args.find is not None:
        sweep(args.find or COMMON_PREFIXES)
        return

    # --ip 를 쓰면 기기 이름은 생략할 수 있다: cast_to_hub.py --ip 192.168.0.23 https://...
    if args.ip and args.device and not args.url and args.device.startswith("http"):
        args.device, args.url = None, args.device

    if args.scan:
        scan(args.ip)
        return
    if not args.url or not (args.device or args.ip):
        ap.error("기기 이름(또는 --ip)과 주소가 필요해요 (또는 --scan)")

    cast, browser = find(args.device, args.ip)
    dash = DashCastController()
    cast.register_handler(dash)
    try:
        show(cast, args.url, dash)
        if not args.keep:
            time.sleep(3)
            return
        print("계속 지켜보는 중… (Ctrl+C로 종료)")
        while True:
            time.sleep(KEEP_CHECK_SEC)
            app_id = cast.status.app_id if cast.status else None
            # 가족이 유튜브 등 다른 걸 틀고 있으면 건드리지 않는다. 대기화면으로 돌아갔을 때만 다시 띄운다.
            if app_id is None or cast.is_idle:
                show(cast, args.url, dash)
    except KeyboardInterrupt:
        pass
    finally:
        browser.stop_discovery()


if __name__ == "__main__":
    main()
