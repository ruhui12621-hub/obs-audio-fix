# OBS 声音修复 / OBS Audio Fix

<p align="center">
  <a href="https://github.com/ruhui12621-hub/obs-audio-fix/releases/latest/download/OBS-Audio-Fix.exe">
    <img src="https://img.shields.io/badge/%E2%AC%87%20%E4%B8%8B%E8%BD%BD%20OBS--Audio--Fix.exe-2ea043?style=for-the-badge&logo=windows&logoColor=white" alt="下载 OBS-Audio-Fix.exe">
  </a>
</p>

<p align="center">
  <a href="https://github.com/ruhui12621-hub/obs-audio-fix/releases"><img src="https://img.shields.io/github/v/release/ruhui12621-hub/obs-audio-fix?style=flat-square&label=release" alt="release"></a>
  <img src="https://img.shields.io/badge/Windows%2010%20%2F%2011-64--bit-0078d4?style=flat-square&logo=windows" alt="windows">
  <img src="https://img.shields.io/badge/%E6%97%A0%E9%9C%80%20Python-%E5%8D%95%E6%96%87%E4%BB%B6-green?style=flat-square" alt="no python">
</p>

一个针对 Windows 上 **OBS Studio 音量滑块变灰、拖不动、且完全不出声** 问题的一键修复工具。

双击运行，无需任何输入。它会自动定位问题、修好配置、重启 OBS，并把被卡在 1% 的应用音量设回 100%。

---

## 问题现象

- Windows「设置 → 系统 → 声音 → 音量合成器」里，OBS 那一行的滑块**变灰、无法拖动**，值卡在 `1`
- OBS 里音频混音器看起来正常，但**完全听不到声音**
- OBS 日志里出现：

```
[audio monitoring: '音频输入采集'] audio_monitor_init_wasapi: Failed to get device: 80070490
```

`80070490` 是 `ERROR_NOT_FOUND`（找不到元素）。

## 根因

OBS 的 profile 配置 `basic.ini` 里保存了**监听设备的 GUID**，形如：

```ini
MonitoringDeviceId={0.0.0.00000000}.{xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx}
MonitoringDeviceName=头戴式耳机 (EarPods)
```

这个 GUID 是 Windows 首次枚举设备时分配的。当耳机/USB 声卡被**重新枚举**（换 USB 口、拔插、驱动重装、系统更新）后，GUID 会变，而 OBS 仍然指向旧的 GUID。

结果：

1. OBS 打不开监听设备 → 不产生任何播放流
2. Windows 音频服务里 OBS 的会话处于非活动状态
3. 音量合成器就把那一路滑块置灰，值停在默认的 1

**所以滑块本身没坏，是 OBS 没有在出声。**

## 修复逻辑

```
枚举 HKLM\...\MMDevices\Audio\Render 下的真实播放设备
        ↓
读取每个 OBS profile 的 MonitoringDeviceId
        ↓
该 GUID 不存在，或对应设备非活动（DeviceState != 1）？
        ↓ 是
按「设备名」在当前活动设备里重新匹配（兼容 "EarPods" / "头戴式耳机 (EarPods)" 等命名差异）
        ↓
备份 basic.ini → 写入新 GUID
        ↓
优雅关闭 OBS（若在运行）→ 重新拉起 → 读日志确认不再报错
        ↓
把 OBS 在 Windows 里的应用音量设为 100% 并解除静音（pycaw / Core Audio）
```

按**设备名**而不仅是 GUID 匹配，是这个工具能反复生效的关键：GUID 每次变都可能不同，名字通常不变。

## 使用

点击页面顶部的下载按钮，或从 [Releases](https://github.com/ruhui12621-hub/obs-audio-fix/releases) 下载 `OBS-Audio-Fix.exe`，双击即可（可自行重命名为「OBS声音修复.exe」）。处理过程中会显示进度，结束后 8 秒自动关窗。

**安全阀**：检测到 OBS 正在录制或推流时，程序会直接取消退出，不会碰任何文件。

**首次运行提示**：exe 未做数字签名，Windows SmartScreen 可能提示「已保护你的电脑」，点「更多信息 → 仍要运行」即可。

## 构建

需要 Python 3.9+（推荐 3.12）。

```bat
build.bat
```

脚本会自动创建 `.venv`、安装 `requirements.txt` 里的依赖，产出 `dist\OBS声音修复.exe` 并覆盖桌面副本。

手动命令等价于：

```bat
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt pyinstaller
.venv\Scripts\pyinstaller.exe --noconfirm --onefile --windowed --name "OBS声音修复" ^
  --hidden-import pycaw.pycaw --hidden-import comtypes --collect-submodules pycaw ^
  obs_audio_fix.py
```

推送到 `main` 分支时，GitHub Actions 会在 Windows runner 上构建（产物为 `OBS-Audio-Fix.exe`），并自动上传到 Releases（见 `.github/workflows/build.yml`）。

## 零依赖备用方案

`fix_obs_audio.ps1` + `一键修复OBS声音.bat` 是纯 PowerShell 版本，**不需要 Python**，功能相当于主程序的配置修复部分（不含音量重置，因为 PowerShell 调 Core Audio 需编译 COM interop）。

两个文件必须放在同一目录，**只双击 bat**。

## 文件说明

| 文件 | 作用 |
|---|---|
| `obs_audio_fix.py` | 主程序源码（Tkinter 界面 + 修复逻辑） |
| `OBS声音修复.spec` | PyInstaller 打包配置 |
| `build.bat` | 一键重建 exe |
| `requirements.txt` | Python 依赖（pycaw / comtypes / psutil） |
| `fix_obs_audio.ps1` | 零依赖 PowerShell 版逻辑 |
| `一键修复OBS声音.bat` | PowerShell 版入口（双击这个） |

## 日志

运行日志写在 `%TEMP%\OBS声音修复.log`，出问题时可查看每一步停在哪里。

## 说明

- 只读写 `%APPDATA%\obs-studio` 下的文本配置，改动前自动备份为 `basic.ini.bak-<时间戳>`（保留最近 10 个）
- 不需要管理员权限
- 会在必要时关闭并重启 OBS；不会在录制/推流中动手
