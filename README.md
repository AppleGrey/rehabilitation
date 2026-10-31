# 康复 AI 系统

目录约定：`ai-svc/`（问诊与评估）、`core-svc/`（用户与视频）、`admin-svc/`（管理 API）、`kg-svc/`（知识图谱）、`frontend/`（Flutter App）、`frontend-admin/`（管理平台）。  
配置与数据：根目录 `/.env`、`/kg-svc/.env`，以及 `data/`、`assets/`、`logs/`。

| 服务 | 端口 | 说明 |
|------|------|------|
| PostgreSQL / MinIO | 5432 / 19000 | 数据库与对象存储（见 `docker-compose.infra.yml`） |
| core-svc | 18081 | 用户鉴权、视频播放、方案落库 |
| admin-svc | 18092 | 管理 API 与反向代理 |
| ai-svc | 18000 | 问诊 SSE、方案、动作评估 |
| kg-svc | 18020 | LightRAG 图谱检索（只返回上下文） |
| frontend-admin | 5173 | 管理平台开发服 |

在另一台服务器上从仓库拉代码后，按顺序启动全部服务，见 **[docs/服务启动指南.md](docs/服务启动指南.md)**。

---

## 环境准备

1. **Python**：推荐 Conda 环境 `rehabilitation`（ai-svc）；kg-svc 使用独立 venv `kg-svc/.venv`（Python 3.11）。
2. **根目录 `.env`**：复制 `.env.example`，至少填入 `DEEPSEEK_API_KEY`；使用动作评估时需填 `DASHSCOPE_API_KEY`；按需配置 PostgreSQL、MinIO。
3. **kg-svc `.env`**：复制 `kg-svc/.env.example`，填入 `SILICONFLOW_API_KEY`（DeepSeek 默认复用根目录 `.env`）。
4. **Flutter**：安装 [Flutter SDK](https://docs.flutter.dev/get-started/install)（前端 `sdk: ^3.11.5`）。

---

## 启动 ai-svc（问诊 / 评估后端）

在仓库根目录执行：

```powershell
# 1. 安装依赖（首次）
conda activate rehabilitation
pip install -r ai-svc/requirements.txt

# 2. 配置 API Key（若尚未配置）
copy .env.example .env
# 编辑 .env，填入 DEEPSEEK_API_KEY 等

# 3. 启动（默认 18000）
cd ai-svc
uvicorn app.main:app --reload --host 0.0.0.0 --port 18000
```

也可使用根目录脚本（Windows）：

```powershell
.\start_backend.ps1
```

验证：

- 健康检查：<http://127.0.0.1:18000/api/health>
- 新建会话：`GET /api/session/new`

ai-svc 会通过 `KG_SVC_URL`（默认 `http://127.0.0.1:18020`）调用 kg-svc 做知识检索；使用策略树问诊前需先启动 kg-svc。

---

## 启动 kg-svc（知识图谱检索）

kg-svc 使用**独立虚拟环境**，与 ai-svc 的 Conda 环境分开。

```powershell
# 在仓库根目录

# 1. 配置密钥（若尚未配置）
copy kg-svc\.env.example kg-svc\.env
# 编辑 kg-svc/.env，填入 SILICONFLOW_API_KEY

# 2. 启动 REST 服务（18020）
# Windows 务必设置 PYTHONUTF8=1，避免控制台 GBK 编码导致 LightRAG 崩溃
$env:PYTHONUTF8=1
kg-svc\.venv\Scripts\python.exe -m uvicorn app:app --app-dir kg-svc --host 127.0.0.1 --port 18020
```

说明：

- 默认加载小图 `LightRAG-KF-NEW/KangFu`（联调快）；生产大图在 `kg-svc/.env` 中修改 `KG_WORKING_DIR` 为 `KangFu-Full-QwQ-32B-AWQ`。
- 建议 **单 worker**（`--workers 1`），避免多进程并发写 JSON 缓存文件。
- 首次启动大图约需十几秒加载图谱。

验证：

| 方式 | 地址 / 命令 |
|------|-------------|
| 健康检查 | <http://127.0.0.1:18020/health> |
| 管理后台 KG 检索页 | frontend-admin `/kg`（经 `/kg-svc` 代理到 18020） |
| 命令行探针 | `kg-svc\.venv\Scripts\python.exe kg-svc\_probe.py "膝关节术后康复" hybrid` |
| 直连脚本 | `kg-svc\.venv\Scripts\python.exe kg-svc\smoke_test.py` |

接口：`POST /kg/retrieve`，body 示例 `{"query":"...", "mode":"hybrid", "top_k":20, "only_need_context":true}`。

更多细节见 [kg-svc/README.md](kg-svc/README.md)。

---

## 构建与运行前端（Flutter）

```powershell
cd frontend

# 1. 拉取依赖
flutter pub get

# 2. 配置后端地址（见 lib/config/api_config.dart）
#    - 本机浏览器调试：http://127.0.0.1:18000
#    - Android 模拟器：http://10.0.2.2:18000
#    - 真机：改为电脑局域网 IP，例如 http://192.168.1.112:18000
```

### 本地开发运行

```powershell
# Web（Chrome）
flutter run -d chrome --dart-define=BACKEND_BASE=http://127.0.0.1:18000 --dart-define=CORE_BASE=http://127.0.0.1:18081

# Android 模拟器
flutter run -d emulator-5554 --dart-define=BACKEND_BASE=http://10.0.2.2:18000 --dart-define=CORE_BASE=http://10.0.2.2:18081

# Windows 桌面
flutter run -d windows --dart-define=BACKEND_BASE=http://127.0.0.1:18000 --dart-define=CORE_BASE=http://127.0.0.1:18081
```

也可直接修改 `frontend/lib/config/api_config.dart` 中的 `defaultValue`，再执行 `flutter run`。

### 发布构建

```powershell
# Web（生产：与 Nginx 同域反代时 BACKEND_BASE 留空）
flutter build web --release --dart-define=BACKEND_BASE=

# Android APK
flutter build apk --release --dart-define=BACKEND_BASE=http://你的后端IP:18000 --dart-define=CORE_BASE=http://你的后端IP:18081

flutter build apk --release --build-name=1.0.2 --build-number=3

# Windows 桌面
flutter build windows --release --dart-define=BACKEND_BASE=http://127.0.0.1:18000 --dart-define=CORE_BASE=http://127.0.0.1:18081
```

Web 镜像打包（Nginx + Docker，用于服务器部署）：

```powershell
.\scripts\docker-build-web-export.ps1
```

真机调试时，手机与电脑须在同一局域网，且 ai-svc 需监听 `0.0.0.0`（不要用仅本机地址绑定导致外网连不上）。

---

## LangGraph 节点说明

```
用户输入
  │
  ▼
general_node  ──── 通用问诊（确认关节部位）
  │ [JOINT_CONFIRMED]
  ▼
severity_node ──── 程度问诊（轻/中/重度）
  │ [SEVERITY_CONFIRMED]
  ▼
specific_node ──── 专项追加问诊（关节特有症状）
  │ [SPECIFIC_DONE]
  ▼
mapping_node  ──── 视频映射 + 生成推荐说明  →  END
```

每个节点在输出 AI 文本的同时，通过隐藏标记（`[TAG: value]`）传递结构化信息，LangGraph 条件边读取 `current_step` 决定下一节点。

---

## API 说明（ai-svc）

| 方法 | 路径 | 说明 |
|------|------|------|
| GET  | `/api/session/new` | 新建会话，返回 `session_id` |
| POST | `/api/chat` | SSE 流式对话 |
| GET  | `/api/videos/{video_id}/play` | 视频播放（MinIO） |
| POST | `/api/assess/motion` | 提交动作评估（异步） |
| GET  | `/api/assess/status/{task_id}` | 查询评估结果 |
| GET  | `/api/health` | 健康检查 |

---

## 用户体系与鉴权

用户表、密码哈希、令牌签发全在 **core-svc**；admin-svc 与 ai-svc 只做验签。
三个服务的 `JWT_SECRET` 必须完全一致，否则彼此的令牌解不开。

### 配置

在根目录 `.env` 里设置（`.env.example` 已列出）：

```ini
JWT_SECRET=<用 openssl rand -hex 32 生成>
JWT_TTL_HOURS=720          # App 端令牌 30 天
JWT_ADMIN_TTL_HOURS=12     # 管理端令牌 12 小时
SERVICE_TOKEN=<随机值>      # ai-svc/admin-svc 访问 core-svc 内部接口的凭证
SUPERADMIN_PHONE=13800000000
SUPERADMIN_PASSWORD=admin12345
```

### 首次启动

core-svc 启动时会建 `users` 表；若库里**一个超级管理员都没有**，就按上面两个环境变量创建一个
（已存在则跳过，不会重置密码）。启动日志里会打印：

```
[AUTH] 已创建超级管理员 138****0000 —— 请尽快登录管理平台修改初始密码
```

用它登录管理平台（admin-svc 的 `/login`），在「用户管理」里创建其他管理员。
**管理平台不开放注册**，管理员只能由超级管理员手动创建。

### 角色与权限

| 角色 | 能做什么 |
|---|---|
| `user` | App 注册即得。只能看/操作自己名下的疗程 |
| `admin` | 登录管理平台；查看所有用户与方案、停启用账号、重置用户密码 |
| `superadmin` | 管理员的全部权限 + 创建管理员 / 把管理员降级为普通用户 |

停用账号或降级管理员**立刻生效**——鉴权中间件每次请求都会回库核一次状态，不用等令牌过期。

### 接口边界

| 范围 | 鉴权 |
|---|---|
| core-svc `/api/videos/*`、`/api/app/update/check`、`/api/auth/{register,login}` | 公开 |
| core-svc `/api/auth/{me,password}` | 需登录 |
| core-svc `/api/programs/*`、`/api/uploads/*` | 服务令牌（ai-svc）或管理员 |
| core-svc `/api/admin/*` | 管理员；创建/降级管理员需超管 |
| admin-svc `/admin-api/*`（除 login）、`/core-svc/*`、`/kg-svc/*` 代理 | 管理员 |
| ai-svc `/api/ai/*`、`/api/assess/*` | 需登录，且疗程要归属本人 |

### 已知限制

- 无短信验证码、无找回密码、无第三方登录。
- 令牌是无状态 JWT：改密码会给当前设备换发新令牌，但**其他设备上的旧令牌仍有效到过期**。
- 没有登录限流 / 失败锁定。

细节与其余待补功能见 [docs/完成度盘点与待补功能v0.1.md](docs/完成度盘点与待补功能v0.1.md)。
