# StellaSoraAutoTower（自动毕业爬塔 / AutoTowerEX）

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![GitHub](https://img.shields.io/badge/GitHub-Yukikumo10%2FStellaSoraAutoTower-181717?logo=github)](https://github.com/Yukikumo10/StellaSoraAutoTower)

**中文** | [English](README_EN.md)

基于 [MaaStellaSora](https://github.com/MaaStellaSora/MaaStellaSora) 的星塔旅人塔 8 自动毕业爬塔扩展（国服）。采用非覆盖增量安装方式，不影响 MaaStellaSora 原生功能，本体更新后重新导入一次即可无缝恢复。

---

## 核心特点

- **粘贴预设码即适配六属性任意三人队**：支持游戏内新版含秘纹/♥心标的预设码及旧版预设码，按主控属性自动切换「水风 / 火暗 / 光土」属性塔。
- **清晰的预设标法（支持 ♥ 心标）**：
  - **`Lv.6`**：必满主力核心。若仅给部分 `Lv.6` 点了 ♥ 心标，带 ♥ 的核心优先抓取、升级，并优先保留全局最后几个 `+3` 额度；全点或全不点则保持平级。
  - **`Lv.1` 且打 ♥ 心标**：只抓 1 级开机制的核心（正常抽牌出 `0→1` 直接拿下，之后不升级、不进强化机、不占全队替补 6 级上限，也不抢 `Lv.6` 核心的 `+3`；若单角色 `Lv.6 + Lv.1♥` 超过 8/7/7 常规位上限，自动等其 `Lv.6` 核心全开卡后再解锁）。
  - **其余 `Lv.1`（无 ♥）与 `Lv.2～5`**：替补/改档抽血卡（按 `5>4>3>2>1` 排先后，不进强化机，全队替补总和封顶 `6` 级并优先堆同一张以对齐 5 点改档上限；推荐不对称队整队放 2 张替补在低抓位，均衡队放 2～3 张）。
- **零手动填秘纹**：新版带秘纹的预设码直接解析 3 张主秘纹与全部 6 协奏；旧版预设码在「秘纹组合」点开始战斗前零点击读取 3 张主位秘纹与初始音符（建议从主页启动；塔内中途启动会在 5 层商店背包自动补认）。
- **两道早退漏斗**：开局 650 币赌局事件未中、到 5 层商店仍未遇到该事件、或 12 层进店体检不达标时自动退出分解重开（支持选潜能界面直接退出、高分自动解锁、不扣目标局数）；过 12 层全部打完 20 层保存。12 层音符门槛按核心音符种数动态缩放。
- **选牌与强化**。普通选牌和普通特饮最多 5 刷，主控定向特饮最多 3 刷。12 层起，均衡队强化先保跨度和心标，同档优先升满，再照顾缺少定向特饮的援护。偏主控构筑沿用主控优先级。
- **按改档后的成品选购**。20 层尾页区分未开卡与已开卡缺级，按已读库存比较买前、买后各自能达到的最高协奏总级数。所有音符共用 15 枚转移额度。结算日志给出潜能补级和音符转移建议，脚本不会消耗改档道具。详见[决策树与运营机制](决策树与运营机制详解.md)。
- **独立便携文字日志与可选匿名上报**：默认保存文字明细至 `logs/auto_tower_ex/爬塔纪录日志.txt`；内置默认关闭的「上传匿名日志」开关，开启后协助优化全队策略与 OCR 容错。

---

## 安装、更新与卸载

1. 从 [Releases](https://github.com/Yukikumo10/StellaSoraAutoTower/releases) 下载并解压压缩包（或直接克隆 `https://github.com/Yukikumo10/StellaSoraAutoTower.git`）。
2. 双击 **`一键导入到MaaStellaSora.bat`**，把你的 MaaStellaSora 根目录（包含 `interface.json` 与 `python` 文件夹的那一层）拖进窗口按回车即可完成安装。
3. 重启 MaaStellaSora，在「星塔」分组中勾选 **「自动毕业爬塔」**，把游戏内导出的潜能预设码粘贴进「潜能预设码」选项，从主页启动即可（如该队伍存在破坏轴的负收益潜能，可顺手填到「禁抓潜能（可选）」里，没有则留空）。
4. **后续版本更新底表（新角色 / 新秘纹）**：游戏出新池子而 MaaStellaSora 本体尚未发版时，双击 **`一键更新秘纹与角色底表.bat`** 拖入 MaaStellaSora 根目录，会自动从上游 `Hiro420/StellaSoraData` 拉取最新国服角色潜能与秘纹协奏表（支持系统代理与 jsDelivr 镜像自动回退），同步更新插件底表与本体 `note_rules.json`。
5. 如需干净还原，双击 **`一键卸载.bat`** 拖入同一目录即可完整移除。

---

## 隐私与匿名日志上传说明

- **默认关闭**：任务面板中的 **「上传匿名日志」** 开关默认处于 **关闭** 状态，未经你手动开启不会发送任何网络请求。
- **开启后仅上传局内策略数据**：脚本版本、预设码、队伍与秘纹名、事件选择、潜能三选一/刷新/兜底记录、商店买卖与强化、12 层体检指标以及通关/早退结算摘要（单局约 4～8 KB 纯 JSON）。
- **绝不收集的内容**：不含游戏 UID、不含截图、不含本地磁盘路径、不含系统用户名或设备标识。
- **开发者自托管中转**：仓库内附 `telemetry-worker/worker.js`（免费 Cloudflare Workers 中转 -> 写入指定 GitHub 仓库，Token 仅存服务端），部署步骤见 [`telemetry-worker/README.md`](telemetry-worker/README.md)。

---

## 扩展文档、反馈与协议

- 详细策略机制与流程图：[`决策树与运营机制详解.md`](决策树与运营机制详解.md)
- 问题反馈与建议：[GitHub Issues](https://github.com/Yukikumo10/StellaSoraAutoTower/issues)
- 本项目采用与 [MaaStellaSora](https://github.com/MaaStellaSora/MaaStellaSora) 一致的 [MIT License](LICENSE) 开源。
