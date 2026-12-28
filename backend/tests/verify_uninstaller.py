"""설치 파일이 만든 **시험용 설치본**을 실제 제거 프로그램으로 지워 보며, 묻는 창과 끝내는 프로그램이 맞는지 본다.

    python installer\\build_installer.py --test                  # 시험용 설치 파일을 만들어 설치한 뒤
    python backend\\tests\\verify_uninstaller.py D:\\mdb33test     # 그 설치 폴더를 준다. **끝나면 제거되어 있다**

제거 프로그램이 띄우는 창의 글을 읽고 단추를 눌러 준다. 실행하는 동안 창이 잠깐씩 뜬다. 1~2분 걸린다.
운영 중인 설치본에서는 돌지 않는다 (verify_e2e_stepnc_xml.py 와 같은 기준).

검사 항목
  1. 켜 둔 프로그램이 없으면 '실행 중'이라고 묻지 않고 바로 제거할지 묻는다. [아니요] 면 그대로 남는다
  2. 컨트롤러와 파이썬 모듈이 켜져 있으면 닫을지 묻는다. [아니요] 면 프로그램도 설치도 그대로다
  3. [예] 면 설치 폴더의 프로그램만 끝내고 제거를 마친다. 다른 폴더의 같은 이름은 두고, 종료 코드는 0 이다
     DB 파일은 [아니요] 라고 답하면 남는다
"""
import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes

import psutil

from verify_e2e_stepnc_xml import check, clean_env, failures, test_install, until

RUNNING, CONFIRM, DELETE_DB, DONE = "실행 중입니다", "제거하시겠습니까", "데이터베이스 파일(", "제거되었습니다"
YES, NO, OK = 6, 7, 1                      # Windows 의 IDYES · IDNO · IDOK
WM_COMMAND, WM_GETTEXT, SMTO_ABORTIFHUNG = 0x0111, 0x000D, 0x0002

user32 = ctypes.WinDLL("user32", use_last_error=True)
EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [EnumProc, wintypes.LPARAM]
user32.EnumChildWindows.argtypes = [wintypes.HWND, EnumProc, wintypes.LPARAM]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPVOID, wintypes.UINT,
                                       wintypes.UINT, wintypes.LPVOID]


def children(hwnd):
    found = []
    user32.EnumChildWindows(hwnd, EnumProc(lambda h, _: found.append(h) or True), 0)
    return found


def class_of(hwnd):
    buf = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(hwnd, buf, 64)
    return buf.value


def text_of(hwnd):
    buf = ctypes.create_unicode_buffer(2048)
    user32.SendMessageTimeoutW(hwnd, WM_GETTEXT, 2048, buf, SMTO_ABORTIFHUNG, 2000, None)
    return buf.value


class Uninstaller:
    """실행한 제거 프로그램 하나. 임시 폴더로 옮겨 도는 뒷단계까지 따라간다."""

    def __init__(self, app_dir, *args):
        self.process = subprocess.Popen([os.path.join(app_dir, "unins000.exe"), *args], cwd=tempfile.gettempdir())
        self.family = {self.process.pid: psutil.Process(self.process.pid)}
        self.answered = set()
        self.asked = []

    def follow(self):
        for p in psutil.process_iter(["ppid"]):
            if p.info["ppid"] in self.family and p.pid not in self.family:
                self.family[p.pid] = p

    def alive(self):
        return any(p.is_running() for p in self.family.values())

    def dialog(self, timeout=60):
        """아직 답하지 않은 창 (손잡이, 글). 창 없이 끝나면 None."""
        end = time.time() + timeout
        while time.time() < end:
            self.follow()
            found = []

            def look(hwnd, _):
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value in self.family and hwnd not in self.answered and user32.IsWindowVisible(hwnd) \
                        and class_of(hwnd) == "#32770":
                    found.append(hwnd)
                return True

            user32.EnumWindows(EnumProc(look), 0)
            for hwnd in found:
                text = " ".join(t for t in (text_of(h) for h in children(hwnd) if class_of(h) == "Static") if t)
                if text:
                    self.asked.append(text)
                    return hwnd, text
            if not self.alive():
                return None
            time.sleep(0.2)
        return None

    def expect(self, label, wanted, answer):
        """다음 창이 wanted 를 담은 창인지 보고 answer 단추를 누른다. 다른 창이면 [아니요] 로 닫고 거짓."""
        found = self.dialog()
        ok = check(label, found and wanted in found[1], f"나온 창: {found[1] if found else '없음'!r}")
        if found:
            self.answered.add(found[0])
            user32.PostMessageW(found[0], WM_COMMAND, answer if ok else NO, 0)
        return ok

    def finish(self, timeout=90):
        """앞뒤 단계가 모두 끝나기를 기다려 종료 코드를 준다. 앞 단계가 먼저 끝나므로 뒷단계까지 기다려야 한다."""
        self.follow()
        until(lambda: not self.alive(), timeout)
        return self.process.poll()

    def close(self):
        """시험이 중간에 어긋났을 때 이 제거 프로그램만 끝낸다."""
        for p in self.family.values():
            if p.is_running():
                p.kill()


def running_in(folder):
    """그 폴더에서 도는 프로그램. mysqld 는 뺀다."""
    prefix, found = os.path.join(folder, "").lower(), []
    for p in psutil.process_iter(["exe", "name"]):
        if (p.info["exe"] or "").lower().startswith(prefix) and p.info["name"].lower() != "mysqld.exe":
            found.append(p.info["name"])
    return sorted(found)


def main(app_dir):
    app_dir = os.path.abspath(app_dir)
    mysql = test_install(app_dir)
    if running_in(app_dir):
        sys.exit(f"이 설치본의 프로그램이 돌고 있어 시작하지 않습니다: {', '.join(running_in(app_dir))}")
    pid = int(mysql["pid"])
    if not psutil.pid_exists(pid) or psutil.Process(pid).name().lower() != "mysqld.exe":
        sys.exit(f"이 설치본의 MySQL 이 꺼져 있어 시작하지 않습니다. 설치 파일을 다시 실행하면 켜집니다: {app_dir}")
    database, started, uninstallers = psutil.Process(pid), [], []

    def installed():
        return all(os.path.exists(os.path.join(app_dir, n)) for n in ("unins000.exe", "system_controller.exe", "runtime")) \
            and database.is_running()

    def run(*command):
        started.append(subprocess.Popen(command, cwd=os.path.dirname(command[0]), env=clean_env(), stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        return started[-1]

    def uninstall():
        uninstallers.append(Uninstaller(app_dir))
        return uninstallers[-1]

    # 이름이 같거나 폴더 이름이 겹쳐도 설치 폴더 밖이면 건드리지 않아야 한다. 오래 도는 Windows 프로그램을 복사해 쓴다
    neighbor = tempfile.mkdtemp(prefix=os.path.basename(app_dir), dir=os.path.dirname(app_dir))
    try:
        print("\n[1] 켜 둔 프로그램이 없을 때")
        u = uninstall()
        u.expect("실행 중이라고 묻지 않고 바로 제거할지 묻는다", CONFIRM, NO)
        u.finish()
        check("[아니요] 면 창이 더 나오지 않고 설치가 그대로 남는다", len(u.asked) == 1 and installed(), u.asked)

        print("\n[2] 컨트롤러와 파이썬 모듈이 켜져 있을 때 [아니요]")
        ping = shutil.copy(os.path.join(os.environ["SystemRoot"], "System32", "PING.EXE"),
                           os.path.join(neighbor, "system_controller.exe"))
        outside = run(ping, "-n", "600", "127.0.0.1")
        inside = [run(os.path.join(app_dir, "system_controller.exe")),
                  run(os.path.join(app_dir, "runtime", "python.exe"), "-c", "import time; time.sleep(600)")]
        time.sleep(2)
        check("시험할 프로그램이 모두 켜졌다", all(p.poll() is None for p in (outside, *inside)), running_in(app_dir))
        u = uninstall()
        u.expect("실행 중이라고 알리고 닫을지 묻는다", RUNNING, NO)
        u.finish()
        check("[아니요] 면 창이 더 나오지 않고 프로그램도 설치도 그대로다",
              len(u.asked) == 1 and installed() and all(p.poll() is None for p in inside), u.asked)

        print("\n[3] 같은 상태에서 [예] 로 끝까지 제거")
        u = uninstall()
        done = u.expect("실행 중이라고 알리고 닫을지 묻는다", RUNNING, YES) \
            and u.expect("제거할지 묻는다", CONFIRM, YES) \
            and u.expect("데이터베이스 파일을 지울지 묻는다", DELETE_DB, NO) \
            and u.expect("제거했다고 알린다", DONE, OK)
        code = u.finish()
        check("제거 프로그램의 종료 코드가 0 이다", done and code == 0, code)
        check("설치 폴더의 컨트롤러와 파이썬을 끝냈다", all(p.poll() is not None for p in inside) and not running_in(app_dir),
              running_in(app_dir))
        check("설치 폴더 밖의 같은 이름 프로그램은 그대로 돈다", outside.poll() is None)
        check("이 설치본의 MySQL 을 껐다", not database.is_running())
        check("프로그램 파일을 지웠다", not any(os.path.exists(os.path.join(app_dir, n)) for n in
                                      ("unins000.exe", "unins000.dat", "system_controller.exe", "runtime", "mysql", "frontend")),
              os.listdir(app_dir) if os.path.isdir(app_dir) else "")
        check("[아니요] 라고 답한 데이터베이스 파일은 남았다", os.path.exists(os.path.join(mysql["datadir"], "ibdata1")))
    finally:
        for u in uninstallers:
            u.close()
        for p in started:
            if p.poll() is None:
                p.kill()
            p.wait(20)
        shutil.rmtree(neighbor, ignore_errors=True)
    print("\n" + (f"실패 {len(failures)}건: {failures}" if failures else
                  f"모두 통과 — 제거했습니다. 남은 폴더는 직접 지우세요: {app_dir}, {mysql['datadir']}"))
    return 1 if failures else 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1]))
