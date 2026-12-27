# SuperVita

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![GitHub](https://img.shields.io/badge/GitHub-Yukikumo10%2FStellaSoraAutoTower-181717?logo=github)](https://github.com/Yukikumo10/StellaSoraAutoTower)

**中文** | [English](README_EN.md)

《星塔旅人》星塔探索（难度 8）独立桌面端自动冲顶爬塔工具，基于 [MaaFramework](https://github.com/MaaXYZ/MaaFramework) 与 [MaaStellaSora](https://github.com/MaaStellaSora/MaaStellaSora) 开源爬塔模块构建，支持**国服 / 台服 / 国际服 / 日服 / 韩服**。绿色免安装，内置完整 Python 运行环境与 OCR 模型，解压双击 `SuperVita.exe` 即可使用。

---

## 快速上手（无需配置环境）

1. 前往 [Releases](https://github.com/Yukikumo10/StellaSoraAutoTower/releases) 下载最新的绿色便携包 **`SuperVita-win-x64-v2.3.5.zip`**（或最新版 `SuperVita-win-x64-*.zip`）。
2. 将压缩包**完整解压**到任意无权限限制的文件夹（请勿只单独拷出 `SuperVita.exe`）。
3. 双击运行 **`SuperVita.exe`**。
4. 在左侧 **出征台** 页面完成基础配置：
   - 粘贴游戏内导出的**潜能预设码**（可保存到顶部预设栏快速切换）；
   - 选择区服、编队编号、连接方式（PC 端默认 `Win32 后台`，普通权限打开时点击启动会自动引导一键以管理员身份重启；也支持 `Win32 前台`、`ADB 模拟器`、`PlayCover`，模拟器无需管理员权限）与目标局数；
   - 如当前队伍有影响循环的负收益潜能，可填入「禁抓潜能（可选）」。
5. 确保游戏保持 16:9 比例（推荐 1280×720 及以上），停在游戏主界面后点击启动即可全自动爬塔；若中途暂停或重启，切换开始位置后可从本地断点续行。
   - **16:10 笔记本/非 16:9 显示器说明**：游戏内设置无法跨比例改 16:9，请右键游戏本体快捷方式 → 属性 → 在「目标」栏末尾加一个空格后追加 `-screen-fullscreen 0 -screen-width 1280 -screen-height 720`（或改为 `1920` / `1080`），再通过该快捷方式启动；也可改用设置为 16:9 分辨率的安卓模拟器。

> **杀毒软件误报提示**：`SuperVita.exe` 为轻量原生启动器，压缩包内附带独立 Python 运行库与 ONNX/Qt6 DLL，部分安全软件可能误拦截，解压目录加入信任即可。若启动异常，程序会将完整堆栈写入 `logs/startup_crash.log`。

---

## 主要功能

### 桌面端三页面工作台
- **出征台**：预设码实时解析预览（自动识别三人队伍、主位秘纹与协奏所需音符）、三档手动协奏调权（`默认` / `★ 提权` / `↓ 只开 1 级`，支持随预设保存）、结算留档自选开关（前 `1～15` 名滑动擂台自动销毁淘汰档、可选按预设独立「跨轮继承水线」与一键重置水线、固定对比历史最佳的破纪录自动点偏好、普通留存档自动解锁，默认全关并内置防误删安全阀）、内置预设标法速查说明、多预设管理、目标局数与早退开关配置、16:9 窗口校验与一键启动/续行。
- **实时监控**：展示当前层数、金币、已抓潜能与音符库存以及实时运行日志。
- **纪录与更新**：
  - 通关纪录检索、**按改档后预估战力排榜**、三人抓数指纹（如 `86抓(34/26/26)`）与偏好/解锁/销毁状态标识、仅看彩评筛选与一键清空前台视图（不删原始日志文件 `logs/auto_tower_ex/爬塔纪录日志.txt`）；
  - **一键更新角色与秘纹底表**：游戏开新池时直接从上游 `Hiro420/StellaSoraData` 同步最新 5 语角色潜能与秘纹协奏数据；
  - **在线增量热更新**：支持 `< 1 MB` 差量包一键升级（SHA-256 全量校验 + 失败自动回滚，保留 `user_data/` 配置与 `logs/` 日志）；
  - 明暗主题切换与可选自定义背景壁纸。

### 预设码标法说明（支持 ♥ 心标）
- **`Lv.6`**：必满核心潜能。所有 `Lv.6` 核心保持平级，不因 ♥ 牺牲跨度收益；同屏同阶时优先选带 ♥ 核心，结算改档点数紧张时优先补带 ♥ 核心。
- **`Lv.1` 且打 ♥ 心标**：必开 1 级的机制潜能。正常抽牌 `0→1` 优先拿下，不主动挤占核心强化位；仅在可充当改档零损耗供体且不拖累核心时才会顺带拿高。
- **其余 `Lv.1`（无 ♥）与 `Lv.2～5`**：次选潜能与改档供体。决策核心会根据当前缺口、抓位余量与 5 点潜能改档上限动态权衡抓取时机与等级。
- **秘纹与协奏自动识别与三档调权**：新版带秘纹预设码直接解码 3 张主秘纹与 6 条协奏，并支持在出征台点击协奏切换「默认 / ★ 提权 / ↓ 只开 1 级」（降权仅切独享边缘音符、保留共享主音符拉力，20 层 15 音符改档优先把级数让给提权/主力协奏）；旧版无秘纹预设码会在开战前自动读取秘纹界面（中途入塔会在 5 层背包补认），也支持提前手填协奏名或秘纹名调权。

### 冲顶导向决策核心
- **统一收益建模**：以改档后的最终战力上限为目标，联动评估潜能选卡与刷新、`+3` 保留机会成本、5 点潜能改档供体、四次商店（5 / 12 / 19 / 20 层，含 20 层尾页精确背包求解）的金币影子价格，以及高上限事件的期望与上尾收益。
- **两道早退筛局**：开局 650 币赌局未中或到 5 层未遇该事件、以及 12 层进店综合资源明显无法冲顶时自动退出重开（支持潜能选择页直接退出、5800+ 自动锁档解锁、不扣目标局数）；通过 12 层后全程打满 20 层并给出潜能/音符改档建议（脚本不会消耗你的改档道具）。

---

## 隐私与匿名日志上传说明

- **默认关闭**：设置中的「上传匿名日志」默认处于关闭状态，未手动开启不会上传任何对局数据。
- **开启后仅上传局内策略摘要**：版本号、预设码、队伍与秘纹名称、事件与选牌/商店决策、12 层指标与结算结果（单局约 4～8 KB 纯 JSON）。
- **绝不收集**：不包含游戏 UID、截图、本地文件路径、系统用户名或设备标识。
- 开发者自托管中转代码位于 [`telemetry-worker/`](telemetry-worker/README.md)。

---

## 从源码运行（面向开发者）

```powershell
git clone https://github.com/Yukikumo10/StellaSoraAutoTower.git
cd StellaSoraAutoTower
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

打包绿色便携整包与增量热更包：

```powershell
.\.venv\Scripts\python.exe tools\build_standalone.py --delta-only --bundle-python --zip-portable --verify
```

---

## 致谢与协议

- 本项目采用 [MIT License](LICENSE) 开源。
- 感谢 [MaaFramework](https://github.com/MaaXYZ/MaaFramework)、[MaaStellaSora](https://github.com/MaaStellaSora/MaaStellaSora) 与 [Hiro420/StellaSoraData](https://github.com/Hiro420/StellaSoraData) 提供的开源框架、爬塔基础模块与解包数据表。
- 问题反馈与建议请提交至 [GitHub Issues](https://github.com/Yukikumo10/StellaSoraAutoTower/issues)。
