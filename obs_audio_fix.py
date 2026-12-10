# -*- coding: utf-8 -*-
"""
OBS 声音一键修复（打包版）
=====================================
修复 OBS「Windows 音量合成器里那一路滑块变灰 / 音量调不了」。

根因：OBS 配置里保存的监听设备 ID 失效（设备重新插拔、换口、驱动重装后
GUID 会变），OBS 无法建立播放流，Windows 那边就只剩一条灰色记录。

本程序做的事：
  1. 枚举系统真实的播放设备
  2. 逐个检查 OBS 每个配置（profile）里的监听设备 ID 是否有效
  3. 失效则按设备名重新绑定，先备份原文件
  4. 必要时自动关闭并重新拉起 OBS
  5. 把 Windows 里 OBS 的应用音量重置为 100%
  6. 读新日志确认监听设备真的初始化成功

全程无需任何输入。
"""

import os
import re
import sys
import time
import shutil
import queue
import threading
import subprocess

import tkinter as tk
from tkinter import ttk
from tkinter import font as tkfont

# ----------------------------------------------------------------------------
# 常量
# ----------------------------------------------------------------------------
RENDER_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render"
NAME_PROP = "{b3f8fa53-0004-438e-9003-51a46e139bfc},6"   # 设备友好名，如 EarPods
DESC_PROP = "{a45c254e-df1c-4efd-8020-67d146a850e0},2"   # 设备类型，如 头戴式耳机

OBS_CONFIG = os.path.join(os.environ.get("APPDATA", ""), "obs-studio")
PROFILES_DIR = os.path.join(OBS_CONFIG, "basic", "profiles")
LOGS_DIR = os.path.join(OBS_CONFIG, "logs")

MAX_BACKUP = 10
CLOSE_TIMEOUT = 12        # 等待 OBS 优雅退出的秒数
AUTO_CLOSE_SEC = 8        # 完成后窗口自动关闭倒计时

OBS_EXE_CANDIDATES = [
    r"C:\Program Files\obs-studio\bin\64bit\obs64.exe",
    r"C:\Program Files (x86)\obs-studio\bin\64bit\obs64.exe",
    r"D:\Program Files\obs-studio\bin\64bit\obs64.exe",
    r"D:\obs-studio\bin\64bit\obs64.exe",
]

IFACE_RE = re.compile(r"\{[0-9a-fA-F\-]{36}\}")

# 运行日志（排查用，放在临时目录）
LOG_FILE = os.path.join(os.environ.get("TEMP", os.environ.get("TMP", ".")), "OBS声音修复.log")


def filelog(msg):
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), msg))
    except Exception:
        pass


# ----------------------------------------------------------------------------
# 小工具
# ----------------------------------------------------------------------------
def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def obs_processes():
    """返回 obs64.exe 的 psutil 进程列表"""
    try:
        import psutil
    except Exception:
        return []
    out = []
    for p in psutil.process_iter(["name"]):
        try:
            if (p.info.get("name") or "").lower() == "obs64.exe":
                out.append(p)
        except Exception:
            continue
    return out


def list_render_devices():
    """枚举所有播放设备：[{guid,state,name,desc,display}]"""
    import winreg
    devices = []
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, RENDER_KEY)
    except OSError:
        return devices

    index = 0
    while True:
        try:
            guid = winreg.EnumKey(root, index)
        except OSError:
            break
        index += 1

        state = 0
        name = ""
        desc = ""
        try:
            with winreg.OpenKey(root, guid) as k:
                state = int(winreg.QueryValueEx(k, "DeviceState")[0])
        except OSError:
            pass
        try:
            with winreg.OpenKey(root, guid + r"\Properties") as pk:
                try:
                    name = winreg.QueryValueEx(pk, NAME_PROP)[0]
                except OSError:
                    name = ""
                try:
                    desc = winreg.QueryValueEx(pk, DESC_PROP)[0]
                except OSError:
                    desc = ""
        except OSError:
            pass

        display = name
        if desc and name and desc != name:
            display = "%s (%s)" % (desc, name)
        elif not display:
            display = desc

        devices.append({
            "guid": guid,
            "state": state,
            "name": name,
            "desc": desc,
            "display": display or "(未命名设备)",
        })
    try:
        root.Close()
    except Exception:
        pass
    return devices


def find_obs_exe():
    for path in OBS_EXE_CANDIDATES:
        if os.path.isfile(path):
            return path
    for p in obs_processes():
        try:
            if p.exe():
                return p.exe()
        except Exception:
            pass
    return None


def newest_log():
    if not os.path.isdir(LOGS_DIR):
        return None
    files = [os.path.join(LOGS_DIR, f) for f in os.listdir(LOGS_DIR) if f.lower().endswith(".txt")]
    if not files:
        return None
    files.sort(key=lambda f: os.path.getmtime(f), reverse=True)
    return files[0]


def live_output_state(log_path):
    """(是否在录制, 是否在推流)"""
    rec = stm = False
    if not log_path:
        return rec, stm
    try:
        with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if "Recording Start" in line:
                    rec = True
                elif "Recording Stop" in line:
                    rec = False
                if "Streaming Start" in line:
                    stm = True
                elif "Streaming Stop" in line:
                    stm = False
    except Exception:
        pass
    return rec, stm


def close_obs(log):
    """关闭 OBS：先优雅关闭（taskkill 不带 /F 等于发 WM_CLOSE），不响应才强制结束"""
    if not obs_processes():
        return True
    try:
        subprocess.run(["taskkill", "/IM", "obs64.exe"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=15, creationflags=0x08000000)  # CREATE_NO_WINDOW
    except Exception:
        pass

    deadline = time.time() + CLOSE_TIMEOUT
    while time.time() < deadline:
        if not obs_processes():
            log("OBS 已关闭")
            return True
        time.sleep(0.4)

    # 不响应关闭请求（常见于弹了确认框），强制结束
    log("OBS 没有响应关闭请求，改为强制结束（配置文件已经单独修好，不受影响）")
    for p in obs_processes():
        try:
            p.kill()
        except Exception:
            pass
    deadline = time.time() + 8
    while time.time() < deadline:
        if not obs_processes():
            log("OBS 已强制关闭")
            return True
        time.sleep(0.3)
    return False


def launch_obs(exe, log):
    """启动 OBS，父子进程解绑，避免本程序退出时连带关掉"""
    DETACHED_PROCESS = 0x00000008
    CREATE_NEW_PROCESS_GROUP = 0x00000200
    CREATE_BREAKAWAY_FROM_JOB = 0x01000000
    wd = os.path.dirname(exe)
    base = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    # 不继承本程序的输入输出句柄：否则从命令行启动时，OBS 会一直占着管道
    kw = dict(cwd=wd, close_fds=True,
              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for flags in (base | CREATE_BREAKAWAY_FROM_JOB, base):
        try:
            subprocess.Popen([exe], creationflags=flags, **kw)
            log("OBS 已重新启动")
            return True
        except OSError:
            continue
    return False


def set_obs_volume(log, target=1.0, timeout=20):
    """把 Windows 里 OBS 的应用音量设为 100%（顺便解除静音）"""
    try:
        from pycaw.pycaw import AudioUtilities
    except Exception as e:
        log("音量接口不可用：%s" % e)
        return 0

    deadline = time.time() + timeout
    while time.time() < deadline:
        taken = 0
        try:
            sessions = AudioUtilities.GetAllSessions()
        except Exception:
            sessions = []
        for s in sessions:
            try:
                proc = s.Process
                if not proc:
                    continue
                if (proc.name() or "").lower() != "obs64.exe":
                    continue
                vol = s.SimpleAudioVolume
                if not vol:
                    continue
                vol.SetMasterVolume(target, None)
                vol.SetMute(0, None)
                taken += 1
            except Exception:
                continue
        if taken:
            log(f"已把 OBS 应用音量重置为 100%（{taken} 条音频会话）")
            return taken
        time.sleep(0.5)
    return 0


def load_text(path):
    """读 ini：去掉 BOM，保留原始换行符"""
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        return f.read()


def save_text(path, text):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        f.write(text)


def prune_backups(ini):
    folder = os.path.dirname(ini)
    base = os.path.basename(ini) + ".bak-"
    items = [os.path.join(folder, f) for f in os.listdir(folder) if f.startswith(base)]
    items.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    for old in items[MAX_BACKUP:]:
        try:
            os.remove(old)
        except OSError:
            pass


def fix_profile(ini_path, devices, active, log):
    """检查并修复单个 basic.ini。返回 0=跳过 / 1=已修复 / 2=异常"""
    if not os.path.isfile(ini_path):
        return 0

    text = load_text(ini_path)
    m_id = re.search(r"(?m)^MonitoringDeviceId=[ \t]*(.*?)[ \t]*$", text)
    m_name = re.search(r"(?m)^MonitoringDeviceName=[ \t]*(.*?)[ \t]*$", text)

    if not m_id:
        log("  这个配置没有独立监听设备项，跳过")
        return 0

    old_raw = m_id.group(1).strip()
    old_name = m_name.group(1).strip() if m_name else ""
    m = IFACE_RE.search(old_raw)
    old_guid = m.group(0) if m else ""

    if not old_guid or old_guid == "{00000000-0000-0000-0000-000000000000}":
        log("  监听设备是「默认设备」，无需处理")
        return 0

    hit = next((d for d in devices if d["guid"].lower() == old_guid.lower()), None)
    if hit and hit["state"] == 1:
        log("  监听设备正常：%s" % hit["display"])
        return 0

    if hit:
        log("  监听设备「%s」状态异常（state=%d），需要修复" % (old_name or old_guid, hit["state"]))
    else:
        log("  监听设备 ID 已失效，需要修复：%s" % old_guid)

    # 1) 同名设备找回新 ID
    target = None
    if old_name:
        same = [d for d in active
                if d["display"] == old_name or d["name"] == old_name or d["desc"] == old_name]
        if same:
            target = same[0]
            if len(same) > 1:
                log("  有 %d 个同名设备，已选用第一个：%s" % (len(same), target["display"]))
    # 2) 唯一可用设备
    if not target and len(active) == 1:
        target = active[0]
        log("  原设备已不在，改用唯一可用设备：%s" % target["display"])
    # 3) 兜底
    if not target:
        target = active[0]
        log("  无法确定原设备，改用第一个可用设备：%s" % target["display"])

    new_raw = "{0.0.0.00000000}." + target["guid"]

    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = "%s.bak-%s" % (ini_path, stamp)
    shutil.copy2(ini_path, backup)
    log("  已备份：%s" % os.path.basename(backup))

    new_text = re.sub(r"(?m)^MonitoringDeviceId=.*$", "MonitoringDeviceId=" + new_raw, text, count=1)
    if m_name:
        new_text = re.sub(r"(?m)^MonitoringDeviceName=.*$",
                          "MonitoringDeviceName=" + target["display"], new_text, count=1)
    save_text(ini_path, new_text)
    log("  已修正为：%s" % target["display"])
    prune_backups(ini_path)
    return 1


# ----------------------------------------------------------------------------
# 主流程（在子线程里跑，通过 log() 往界面推文字）
# ----------------------------------------------------------------------------
def run_fix(log):
    result = {"fixed": 0, "volume": 0, "ok": False, "hint": ""}

    if not os.path.isdir(PROFILES_DIR):
        log("找不到 OBS 配置目录：%s" % PROFILES_DIR)
        log("请先启动一次 OBS 让它生成配置。")
        return result

    log("扫描系统播放设备…")
    devices = list_render_devices()
    active = [d for d in devices if d["state"] == 1]
    if not active:
        log("系统里没有处于「已启用」状态的播放设备。")
        log("请先插好耳机/音箱，在 Windows 声音设置里启用后再试。")
        return result
    log("共 %d 个播放设备，可用 %d 个：" % (len(devices), len(active)))
    for d in active:
        log("  - %s" % d["display"])

    was_running = bool(obs_processes())

    # ---- 正在录制 / 推流就先不动 ----
    if was_running:
        rec, stm = live_output_state(newest_log())
        if rec or stm:
            what = "/".join([n for n, v in (("录制", rec), ("推流", stm)) if v])
            log("OBS 正在%s，为避免中断文件，本次已取消，未做任何修改。" % what)
            log("请先停止%s，再双击一次本程序。" % what)
            return result

    # ---- 先判断有没有东西要修 ----
    profiles = []
    if os.path.isdir(PROFILES_DIR):
        for name in sorted(os.listdir(PROFILES_DIR)):
            p = os.path.join(PROFILES_DIR, name)
            ini = os.path.join(p, "basic.ini")
            if os.path.isdir(p) and os.path.isfile(ini):
                profiles.append((name, ini))
    if not profiles:
        log("OBS 里还没有任何配置（Profile），请先在 OBS 里创建一次。")
        return result

    need = False
    for _, ini in profiles:
        text = load_text(ini)
        m = re.search(r"(?m)^MonitoringDeviceId=[ \t]*(.*?)[ \t]*$", text)
        if not m:
            continue
        raw = m.group(1).strip()
        g = IFACE_RE.search(raw)
        if not g or g.group(0) == "{00000000-0000-0000-0000-000000000000}":
            continue
        d = next((x for x in devices if x["guid"].lower() == g.group(0).lower()), None)
        if not (d and d["state"] == 1):
            need = True
            break

    # ---- 需要改配置就先关 OBS ----
    closed = False
    if need and was_running:
        log("OBS 正在运行，需要先关闭它才能改配置…")
        if not close_obs(log):
            log("OBS 没有正常退出（可能弹了确认框），请手动关闭后再试。")
            return result
        closed = True

    # ---- 逐个配置修复 ----
    for prof_name, ini in profiles:
        log("检查配置：%s" % prof_name)
        result["fixed"] += fix_profile(ini, devices, active, log)

    # ---- 重新拉起 OBS（改过配置时也要拉起，否则没法把音量设回去） ----
    exe = find_obs_exe()
    restart = closed or (need and exe is not None)
    if restart and exe:
        log("重新启动 OBS…")
        if not launch_obs(exe, log):
            log("拉起 OBS 失败，请手动打开（配置已修好，效果一样）。")
        time.sleep(7)

        # 日志验证
        lg = newest_log()
        if lg:
            try:
                with open(lg, "r", encoding="utf-8", errors="ignore") as f:
                    lines = f.readlines()
            except Exception:
                lines = []
            bad = [l.strip() for l in lines if "audio_monitor_init_wasapi" in l and "Failed" in l]
            dev_line = next((l.strip() for l in lines if "Audio monitoring device" in l), "")
            if bad:
                log("新日志里监听设备仍初始化失败，请到 OBS 设置 → 音频 → 监听设备 手动选一次。")
                for b in bad[:3]:
                    log("  " + b)
                result["hint"] = "log_failed"
            else:
                log("日志验证通过：监听设备可以正常初始化")
                if dev_line:
                    log("  " + dev_line)

    # ---- 只要 OBS 在跑，就把 Windows 里那一路应用音量拉回 100% ----
    if obs_processes():
        try:
            result["volume"] = set_obs_volume(log)
        except Exception as e:
            log("音量设置跳过：%s" % e)

    result["ok"] = True
    return result


# ----------------------------------------------------------------------------
# 界面
# ----------------------------------------------------------------------------
class App:
    def __init__(self, root):
        self.root = root
        self.q = queue.Queue()
        self.running = True
        self.countdown = 0

        root.title("OBS 声音修复")
        root.configure(bg="#1e1f22")
        root.resizable(False, False)
        w, h = 560, 400
        root.geometry("%dx%d" % (w, h))

        try:
            root.iconify()
            root.deiconify()
        except Exception:
            pass

        base = tkfont.nametofont("TkDefaultFont")
        base.configure(family="Microsoft YaHei UI", size=9)

        head = tk.Frame(root, bg="#2b2d31", height=64)
        head.pack(fill="x")
        tk.Label(head, text="OBS 声音修复", bg="#2b2d31", fg="#ffffff",
                 font=("Microsoft YaHei UI", 13, "bold")).pack(anchor="w", padx=18, pady=(12, 0))
        tk.Label(head, text="自动修正失效的监听设备，并把应用音量拉回 100%",
                 bg="#2b2d31", fg="#9aa0a6", font=("Microsoft YaHei UI", 9)).pack(anchor="w", padx=18, pady=(2, 10))

        body = tk.Frame(root, bg="#1e1f22")
        body.pack(fill="both", expand=True, padx=16, pady=(12, 0))

        self.status = tk.Label(body, text="正在准备…", bg="#1e1f22", fg="#e6e6e6",
                               font=("Microsoft YaHei UI", 10, "bold"), anchor="w")
        self.status.pack(fill="x")

        wrap = tk.Frame(body, bg="#141517", highlightthickness=1, highlightbackground="#3a3d42")
        wrap.pack(fill="both", expand=True, pady=(8, 0))

        self.text = tk.Text(wrap, bg="#141517", fg="#c9d1d9", bd=0, relief="flat",
                            font=("Consolas", 9), padx=10, pady=8, wrap="word",
                            insertbackground="#c9d1d9", height=13)
        self.text.pack(fill="both", expand=True)
        self.text.configure(state="disabled")

        self.bar = ttk.Progressbar(body, mode="indeterminate")
        self.bar.pack(fill="x", pady=(10, 0))
        self.bar.start(18)

        foot = tk.Frame(root, bg="#1e1f22")
        foot.pack(fill="x", padx=16, pady=12)
        self.btn = tk.Button(foot, text="请稍候…", state="disabled",
                             bg="#3a3d42", fg="#e6e6e6", activebackground="#4a4d52",
                             activeforeground="#ffffff", bd=0, relief="flat",
                             font=("Microsoft YaHei UI", 9), padx=16, pady=6,
                             command=self.close)
        self.btn.pack(side="right")
        self.foot_tip = tk.Label(foot, text="全程无需输入", bg="#1e1f22", fg="#6b7075",
                                 font=("Microsoft YaHei UI", 8))
        self.foot_tip.pack(side="left")

        root.protocol("WM_DELETE_WINDOW", self.close)

        self.thread = threading.Thread(target=self.worker, daemon=True)
        self.thread.start()
        self.root.after(120, self.pump)

    # ---------- 线程 ----------
    def worker(self):
        filelog("---- 开始 ----")
        try:
            res = run_fix(self.log)
            filelog("完成：%r" % (res,))
            self.q.put(("done", res))
        except Exception as e:
            self.q.put(("error", e))

    def log(self, msg):
        filelog(msg)
        self.q.put(("line", msg))

    # ---------- 界面刷新 ----------
    def pump(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "line":
                    self.append(payload)
                elif kind == "done":
                    self.finish(payload)
                elif kind == "error":
                    filelog("异常：%r" % (payload,))
                    self.append("程序异常：%s" % payload)
                    self.status.configure(text="出错了", fg="#ff7b72")
                    self.bar.stop()
                    self.bar.pack_forget()
                    self.btn.configure(text="关闭", state="normal", bg="#4a4d52")
                    self.running = False
                    self.countdown = 20
        except queue.Empty:
            pass

        if self.countdown > 0:
            self.countdown -= 1
            if self.countdown == 0:
                self.close()
            else:
                self.btn.configure(text="关闭（%d）" % self.countdown)

        if self.running or self.countdown > 0:
            self.root.after(1000 if self.countdown > 0 else 120, self.pump)

    def append(self, msg):
        self.text.configure(state="normal")
        self.text.insert("end", msg + "\n")
        self.text.see("end")
        self.text.configure(state="disabled")

    def finish(self, res):
        self.bar.stop()
        self.bar.pack_forget()
        self.running = False
        self.btn.configure(text="关闭", state="normal", bg="#2f6f4f")

        if not res["ok"]:
            self.status.configure(text="未做修改（见上）", fg="#e3b341")
            self.foot_tip.configure(text="关闭窗口即可")
            return

        parts = []
        if res["fixed"]:
            parts.append("修正了 %d 个配置" % res["fixed"])
        else:
            parts.append("配置本来就正常")
        if res["volume"]:
            parts.append("音量已设为 100%")

        self.status.configure(text="完成：" + "，".join(parts), fg="#7ee787")
        self.foot_tip.configure(text="窗口将自动关闭")
        self.countdown = AUTO_CLOSE_SEC
        self.btn.configure(text="关闭（%d）" % self.countdown)

    def close(self):
        if self.running:
            # 处理中不允许关窗，避免改到一半的文件
            self.status.configure(text="正在处理，请稍候…", fg="#e3b341")
            return
        self.countdown = 0
        filelog("窗口关闭")
        try:
            self.root.destroy()
        except Exception as e:
            filelog("destroy 异常：%r" % (e,))
        filelog("进程退出")
        # 打包为 onefile 时偶尔会被 Tcl / 句柄拖住不退出，这里直接收工
        os._exit(0)


def main():
    # 打包为无控制台程序时，stdout 可能是 None，避免第三方库写它时报错
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")

    if "--selftest" in sys.argv:
        import traceback
        print("frozen:", getattr(sys, "frozen", False))
        try:
            print("devices:", len(list_render_devices()))
            print("obs pids:", [p.pid for p in obs_processes()])
        except Exception:
            traceback.print_exc()
        try:
            print("volume sessions:", set_obs_volume(print))
        except Exception:
            traceback.print_exc()
        print("selftest done")
        return

    root = tk.Tk()
    App(root)
    root.mainloop()
    # 打包为 onefile 时，残留的句柄/线程偶尔会拖住进程退出，这里直接结束
    filelog("主循环结束，退出")
    os._exit(0)


if __name__ == "__main__":
    main()
