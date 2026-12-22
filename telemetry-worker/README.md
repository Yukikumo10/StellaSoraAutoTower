# 匿名日志中转服务部署指南（Cloudflare Workers -> GitHub）

为了避免把 GitHub Token 暴露在公开客户端脚本里，本扩展采用 **Cloudflare Workers 免费中转** 架构（每天免费 10 万次请求）：客户端只把去隐私的匿名 JSON 轨迹 POST 到你的 Worker URL，GitHub Token 仅保存在 Cloudflare 加密环境变量中，由 Worker 校验格式后写入你指定的 GitHub 仓库（推荐新建一个 **Private 私有仓库** 专门存日志，如 `Yukikumo10/StellaSoraAutoTower-Logs`）。

## 三步部署

### 1. 生成最小权限的 GitHub Token（Fine-grained PAT）
1. 在 GitHub 上新建一个专门存日志的私有仓库（例如 `AutoTowerEX-Logs`，勾选初始化一个 README 即可）。
2. 打开 GitHub **Settings -> Developer settings -> Personal access tokens -> Fine-grained tokens -> Generate new token**。
3. **Repository access** 选择 **Only select repositories**，只勾选刚建的日志仓库。
4. **Permissions -> Repository permissions** 中：
   - 如果用默认的文件存档模式（每局一个 JSON 文件，最方便批量分析）：把 **Contents** 设为 **Read and write**。
   - 如果想以 Issue 形式接收：把 **Issues** 设为 **Read and write**。
5. 生成并复制 Token（仅显示一次）。

### 2. 部署 Cloudflare Worker
1. 登录 [Cloudflare Dashboard](https://dash.cloudflare.com/) -> 左侧 **Workers & Pages -> Create -> Create Worker**，命名如 `autotowerex-telemetry` 并点击部署。
2. 点击 **Edit code**，将同目录的 `worker.js` 完整粘进去并点击 **Deploy**。
3. 进入该 Worker 的 **Settings -> Variables and Secrets**，添加以下变量：
   - `GITHUB_TOKEN`（勾选 **Secret / Encrypt**）：填入第 1 步生成的 Token。
   - `GITHUB_REPO`（Text）：填入 `Yukikumo10/StellaSoraAutoTower-Logs`（或你新建的私有日志库名）。
   - `STORAGE_MODE`（可选，Text）：默认 `contents`（按日期在 `logs/YYYY-MM-DD/` 下存 JSON 文件），也可填 `issue`。

### 3. 将 Worker 地址填入客户端脚本
打开 `files/agent/custom/climb_tower/universal_650_script.py`，找到顶部的：

```python
U650_TELEMETRY_ENDPOINT = ""
```

把它改成你刚部署好的 Worker 地址（例如 `"https://autotowerex-telemetry.你的子域.workers.dev"`），然后推送到 GitHub 仓库或重新打包发布即可。用户在任务界面默认关闭「上传匿名日志」，只有手动开启后才会后台静默上报。
