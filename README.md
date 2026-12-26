# live-xn

基于 Docker + Nginx + LiveKit 的小型 Web 直播服务模板：

- `control/`：控制面（Python FastAPI），负责注册登录、超级用户管理、主播入口、加密直播场次、观众昵称、观众列表、踢人封禁、WebSocket 聊天与 emoji；媒体面使用 Chrome WebRTC E2EE 加密
- `media/`：媒体面（LiveKit SFU），负责 WebRTC 推流和分发，1 路主播推流分发给多个观众
- `nginx/`：反向代理 + 自动申请/续期子域名 HTTPS 证书
- `deploy.ps1`：本地 Windows 增量同步脚本，将当前仓库镜像到远端 `/root/live-xn`

推荐全部部署在带宽较大的那台 2C2G 服务器上，业务控制面和媒体面各用一个 Docker 容器，共享 host 网络。

## 目录说明

### control 控制面

- `control/Dockerfile`：Python 3.13 镜像
- `control/requirements.txt`：FastAPI、Uvicorn、itsdangerous、livekit-api
- `control/run.py`：启动 Uvicorn（单 worker，内存状态不跨进程）
- `control/src/main.py`：HTTP API、页面路由、权限校验、WebSocket 聊天
- `control/src/db.py`：SQLite（用户、角色、直播场次、观众会话、封禁、邀请码、账号级退避）；不保存 E2EE 密钥和明文凭据
- `control/src/config.py`：读取环境变量，自动生成并持久化 Session 密钥
- `control/src/livekit_service.py`：调用 LiveKit 创建/删除房间、移除参与者、签发媒体 token
- `control/src/ws.py`：房间在线连接、在线观众列表、聊天广播、踢人
- `control/src/static/`：`login.html`、`register.html`、`index.html`、`admin.html`、`account.html`、`upstream.html`、`watch.html` 及本地 TailwindCSS / Alpine.js / LiveKit 客户端脚本、LiveKit E2EE Worker（`livekit-client.e2ee.worker.js`）、FontAwesome 6.4.0 静态资源（`font-awesome-6-4-0/`）

### media 媒体面

- `media/Dockerfile`：基于 `livekit/livekit-server:latest`
- `media/livekit.yaml.template`：LiveKit 配置模板
- `media/run_in_docker.sh`：自动准备共享密钥、渲染运行时配置并启动 LiveKit 容器，监听 7880（HTTP/WS）、7881（TCP fallback）、50000-50100/udp

### nginx

- `nginx/Dockerfile`：构建带 acme.sh 的 Nginx 镜像
- `nginx/build.sh`：构建镜像
- `nginx/run_in_docker.sh`：启动一个负责单个子域名的容器
- `nginx/nginx.conf`：监听 `22222`，代理 `/` 和 `/ws/` 到控制面 `127.0.0.1:18080`，代理 `/rtc` 到 LiveKit `127.0.0.1:7880`
- `nginx/root/entrypoint.sh`：启动时初始化 ACME、签发/安装证书并启动 Nginx
- `nginx/acme.sh-3.0.7.tar.gz`：内置 acme.sh 安装包

## 功能流程

1. 访问首页 `/` 未登录会跳转 `/login`，登录页可跳转 `/register` 注册账号（用户名 + 密码）
2. 新注册用户默认为普通用户 `user`，只能进入控制台首页，看不到主播入口
3. 固定用户名 `supernas` 是唯一的超级用户 `super`：
   - 不需要提前创建，注册 `supernas` 时自动成为超级用户
   - 只有 `supernas` 可以访问 `/admin` 用户管理页面
   - 超级用户在用户管理页面可以把任意其他用户设置为 `user`（普通用户）或 `host`（主播）
   - 超级用户自身也是主播，可以正常使用主播入口
4. 被赋予 `host` 角色的账号会在控制台首页看到“进入直播”按钮，点击会结束该主播之前的场次、生成新的场次 `session_id` 和浏览器本地 E2EE 密钥，并进入直播推流页 `/upstream`
5. 推流页刷新/重新加载时复用当前有效期内的场次、观看链接和浏览器本地 E2EE 密钥；只有场次已结束或已过期时才创建新场次并生成新密钥。移动端优先的单行 Banner 从左到右为：首页图标、灰色/红色 LIVE 指示灯、加密状态、分享按钮
6. 主播页打开摄像头本地预览，点击“分享”会复制完整加密观看链接 `/watch/<session_id>#key=<256位E2EE密钥>` 到剪切板；密钥放在 URL Fragment 中，不发送给服务端、不进入日志和数据库；进入页面不会自动开播
7. 主播手动点击绿色“开始直播”后才创建/进入启用 E2EE 的 LiveKit 房间并开始 WebRTC 推流；观众可以在开播前通过有效链接进入等待。每次点击“开始直播”都会把场次有效期续到 6 小时后（创建场次时也会初始化为 6 小时）。仅支持具备 WebRTC Encoded Transform 能力的 Chrome/Chromium，不支持时不会降级为明文
8. 提供三档画质：标清 360p、高清 720p、超清 1080p，推流页默认使用 720p；浏览器端设置 VideoEncoding 码率上限，观众端关闭 adaptiveStream 避免被降档到低清晰度
9. 支持选择摄像头和麦克风设备；支持切换摄像头（多摄像头设备）、直播中切换麦克风（只替换音频轨，不中断视频和直播房间）、直播中切换画质和画面比例（横屏 16:9、竖屏 9:16、方形 1:1）；切换视频时会先获取新视频轨再替换旧轨，音频和直播房间保持不断开，观众端会短暂显示等待画面；提供原图、暖色、冷色、黑白、复古、鲜艳、柔和等 CSS 滤镜，填充方式（完整显示/裁切填满）和滤镜可实时切换并同步到观众端
10. 直播中支持“静音/取消静音”和“关闭摄像头/开启摄像头”图标按钮：静音不会停止直播；关闭摄像头会停止视频轨并继续保留直播房间与音频，观众端显示“主播已关闭摄像头”占位，重新开启后自动恢复画面
11. 主播和观众都可以把播放器切换为全屏：主播全屏后底部悬浮“退出全屏”和“结束直播”按钮；观众播放器右上角提供“全屏/退出全屏”按钮
12. 主播点击红色“结束直播”后直播立即结束，场次和观看链接立即失效；已被分享的观看页会直接显示“直播已结束”
13. 观看直播必须登录注册账号：游客打开 `/watch` 或 `/watch/<session_id>#key=...` 时前端先把 URL Fragment 暂存到 sessionStorage 再跳转 `/login?next=...`，登录后恢复密钥并自动回到观看地址；相关观看页、场次验证、加入直播接口均要求已登录。完整链接直接进入就绪状态；缺少密钥时弹出对话框要求粘贴完整观看链接或加密密钥。设置昵称后加入直播间，昵称保存在 localStorage 并自动填入
13.1 主播刷新推流页时，前端按 `session_id` 在 localStorage 复用 E2EE 密钥，老观众仍可继续解密观看；如果当前设备没有本场密钥，页面要求粘贴原观看链接/密钥恢复，或结束当前直播并重新开播。完整观看链接泄露等同于观看权限泄露，E2EE 只保护内容不被服务器/网关解密
14. 观看页右侧提供可折叠的观众侧边栏，自己始终排在列表第一位并标记“我”；主播页右侧也有可折叠观众侧边栏，展开后可直接踢人
15. 观看页交互区除 emoji 和聊天输入外，增加“卡顿、不卡、有声音、没声音、有画面、没画面”快捷反馈按钮；反馈以醒目标签进入聊天记录并实时显示给主播
16. 主播页新增“直播互动”区：主播通过 WebSocket 加入本场聊天，可看到观众聊天、快捷反馈与在线状态，也可以以主播身份发言和发送 emoji；主播消息在观众端带“（主播）”标识
17. 主播页控制区为移动端优化：四个常驻按钮（开始直播、结束直播、静音、关闭摄像头）始终可见，画质、摄像头、画面比例、填充、滤镜等设置收纳在底部抽屉中；预览区高度限制为最多 50vh，竖屏时不再把按钮挤出屏幕，需要大画面可全屏；预览右下角提供低透明度、大触控区的悬浮全屏按钮；设置抽屉带展开/收起过渡动画；侧边栏展开时点击空白遮罩即可收起；直播互动区直接显示聊天列表，emoji 保持单行横向滚动（观看页同样单行横向滚动）
18. 被踢观众的 viewerId 会记入本场封禁，同时断开 WebSocket 和 LiveKit 连接，无法再次进入本场直播；主播侧边栏同时显示在线观众和“本场黑名单”，可以把被踢观众移出黑名单恢复进入
19. 拉黑作用域为当前直播场次（`stream_id`），主播结束直播、从首页重新进入生成新场次或场次过期后会重置
20. 打开侧边栏、设置抽屉或全屏等浮层时会锁定底层页面滚动，浮层内部使用独立滚动并阻止滚动穿透
21. 观看场次有效期为 6 小时：场次创建时初始化，主播每次点击“开始直播”时重新计算；到期后场次自动结束、强制断开观众并关闭房间。主播结束直播也会立即使场次失效。失效后刷新推流页或从首页进入才会生成新场次和新观看链接

## API 响应约定

所有 `/api/*` 接口统一返回 HTTP 200（除网络层/网关异常外），响应体固定为：

```json
{"code": 0, "msg": "ok", "data": {}}
```

- `code = 0`：成功，业务数据在 `data` 中
- `code != 0`：业务失败，`msg` 为可直接展示给用户的错误信息（例如 400、401、403、404、409、410、502）
- 前端 `apiFetch` 已统一处理该结构：成功返回 `data`，失败抛出带 `msg` 的错误
- 仅页面路由（302 跳转、403/404 页面错误）、`/healthz` 和 WebSocket 关闭码继续使用 HTTP/WebSocket 状态码

## 用户注册与角色

- 登录页 `/login` 可跳转 `/register` 注册；用户名需为 3-32 位字母、数字、下划线、点或连字符，密码 6-128 个字符
- 当前为**邀请码注册**：只有超级用户 `supernas` 可以在 `/admin` 的“邀请码管理”生成邀请码；邀请码可设置使用次数、可选有效期和备注，支持撤销和销毁
- 邀请码高熵随机生成，完整邀请码只在创建时显示一次，数据库只保存 HMAC 哈希和前缀；撤销后立即不能注册但保留记录，销毁会永久删除邀请码记录；已注册用户不受影响
- `supernas` 是保留用户名：只有精确小写的 `supernas` 会被接受，注册后自动为 `super`；当系统中还没有超级用户时，首次注册 `supernas` 可不填邀请码，之后所有新注册都必须填写有效邀请码
- 普通用户 `user`：可以登录，不能进入主播页或调用主播接口
- 主播 `host`：由超级用户在 `/admin` 页面设置，可以进入主播页、开播、查看观众和踢人
- 超级用户可在用户管理页将非超级用户标记为“不可用”或恢复使用；停用后该账号无法登录、观看或开播，进行中的直播立即结束、在线观看连接断开；`supernas` 不可停用
- 权限修改立即生效，不需要重启容器
- 部署完成后请尽快注册 `supernas` 账号，避免被其他人抢注；系统不会预置任何账号或默认密码
- 直接打开 `/upstream` 时如果未登录会跳转登录，登录后回到直播推流页；已登录但非主播账号会收到 403
- 控制台首页和用户管理页提供“账号设置”入口 `/account`：支持修改密码（校验当前密码）和永久注销账号（校验当前密码并二次确认）
- 注销是真删除：删除 `users` 记录及该账号创建的直播场次、媒体状态、作为观众的会话、黑名单、已创建邀请码与相关节流记录；进行中的直播会立即结束并断开观众，该账号在其他设备上的会话也会因用户不存在而失效；`supernas` 注销后可重新注册同名账号恢复超级用户
- Python 控制面内置账号级指数退避（不依赖 IP，Nginx/控制面均未做按 IP 限流）：登录/修改密码/注销密码校验连续失败 5 次后开始 5 秒退避，每次翻倍，最高 15 分钟，1 小时无失败后计数重置；登录成功后清零对应失败计数
- 数据库不保存明文凭据：用户密码只保存 scrypt 哈希与盐；邀请码只保存 HMAC 哈希与前缀；旧版直播密码字段、旧设置表和旧 streams 表会在启动迁移时清空/删除。E2EE 原始密钥只存在主播/观众浏览器和 URL Fragment 中，不写数据库、不进日志

## 持久化与自动生成密钥

所有需要长期保存的数据都挂载在宿主机 `${PERSIST_ROOT:-/share/supernas/live-xn}` 目录下：

```text
/share/supernas/live-xn/
├── control/
│   ├── live.db            # SQLite：用户、角色、直播场次、观众会话、封禁、邀请码
│   └── session_secret     # 首次启动自动生成的 Session 签名密钥
├── media/
│   └── livekit.yaml       # 由模板和共享密钥生成的 LiveKit 配置
└── shared/
    └── livekit.env        # 首次启动自动生成的 LiveKit API Key/Secret，media 与 control 共用
```

- 首次启动 `media/run_in_docker.sh` 或 `control/run_in_docker.sh` 时会自动生成 `shared/livekit.env`，两个脚本都会读取同一份文件，无需手工准备 LiveKit 密钥
- `session_secret` 在控制面首次启动时写入挂载的 `/data/session_secret`，之后重启保持不变
- 观看场次 `session_id` 在从首页进入直播、刷新推流页但无有效场次时由后端随机生成；E2EE 密钥由主播浏览器生成并只保存在本地 localStorage，服务端不保存
- 如需迁移或备份，只需备份 `/share/supernas/live-xn` 目录
- 可通过环境变量 `PERSIST_ROOT` 修改持久化根目录，或分别覆盖 `DATA_DIR`、`MEDIA_DATA_DIR`、`SHARED_DIR`

## 部署前准备

### 1. 服务器环境

- Linux 服务器，已安装 Docker，当前用户有 Docker 权限
- 宿主机有 `python3`（`media/run_in_docker.sh` 用于渲染配置模板）
- 已配置从本机到服务器的 SSH 免密登录（`deploy.ps1` 默认使用 `root@xn.madliar.com:19922`）
- 确认挂载目录存在：
  - `/share/backup_minio/cer_ref`：保存 ACME 账户数据和证书
  - `/share/supernas`：持久化数据根目录，脚本会自动创建 `/share/supernas/live-xn/...`
- 防火墙/安全组放行：
  - `22222/tcp`：Nginx HTTPS / WSS 信令
  - `50000-50100/udp`：WebRTC 媒体流
  - `7881/tcp`：WebRTC TCP fallback（建议放行）
- `7880/tcp`、`18080/tcp` 是 host 网络下容器直接监听的内部端口，只应通过本机 Nginx 访问，不要在安全组中对外开放

### 2. DNS API 凭证

唯一需要提前准备的外部凭证是 nginx 申请证书用的阿里云 DNS API 凭证。在服务器的 `~/.zshrc` 中导出，不要提交到仓库：

```zsh
export Ali_Key="你的阿里云AccessKeyId"
export Ali_Secret="你的阿里云AccessKeySecret"
```

执行前确保已生效：

```zsh
source ~/.zshrc
```

### 3. 子域名配置

修改 `nginx/root/entrypoint.sh` 中的：

```sh
DOMAIN="xn.madliar.com"
```

`nginx/nginx.conf` 中按需修改：

- `listen 22222 ssl;` / `listen [::]:22222 ssl ipv6only=on;`：监听端口
- `proxy_pass`：上游服务地址（默认已指向控制面 `127.0.0.1:18080` 和 LiveKit `127.0.0.1:7880`）

控制面启动脚本默认已按 `https://xn.madliar.com:22222` / `wss://xn.madliar.com:22222` 配置 `PUBLIC_BASE_URL` 和 `LIVEKIT_PUBLIC_URL`，如域名或端口不同，启动控制面前用环境变量覆盖即可。

证书路径由 `entrypoint.sh` 自动软链接到当前域名，不需要手动改。

### 4. 构建参数（可选）

`nginx` 镜像支持构建参数 `ACME_EMAIL`，默认是 `admin@example.com`。需要指定真实邮箱时：

```bash
ACME_EMAIL=you@example.com ./build.sh
```

## 构建和启动

### 本地同步到服务器

```powershell
.\deploy.ps1 -DryRun   # 预览变更
.\deploy.ps1           # 增量同步
```

### 服务器上启动媒体面

不需要提前设置任何密钥：

```bash
cd /root/live-xn/media
./build.sh
./run_in_docker.sh
```

### 服务器上启动控制面

同样不需要提前设置任何密钥：

```bash
cd /root/live-xn/control
./build.sh
./run_in_docker.sh
```

控制面会自动读取 `/share/supernas/live-xn/shared/livekit.env`，并在首次启动时生成 `/share/supernas/live-xn/control/session_secret` 与 `live.db`。

### 服务器上启动 Nginx

```bash
cd /root/live-xn/nginx
./build.sh
./run_in_docker.sh
```

首次启动会自动生成自签占位证书，随后通过阿里云 DNS API 签发正式证书并 reload Nginx。

### 首次使用

1. 浏览器打开 `https://xn.madliar.com:22222/register`
2. 注册用户名 `supernas`（自动成为唯一超级用户）
3. 登录后在控制台点击“用户管理”进入 `/admin`
4. 其他用户自行注册后，由 `supernas` 在用户管理页面设置为主播 `host` 或普通用户 `user`

### 健康检查

```bash
curl -k https://127.0.0.1:22222/healthz
curl -k -6 https://[::1]:22222/healthz
curl -s http://127.0.0.1:18080/healthz
curl -s http://127.0.0.1:7880/
```

Nginx 正常返回 `ok`。

## 环境变量说明

以下环境变量均有合理默认值，正常情况下不需要提前设置。运行脚本启动时会自动生成并保存的密钥文件位于 `${PERSIST_ROOT}`。

### control

| 变量 | 默认值 | 说明 |
|---|---|---|
| `APP_PORT` | `18080` | 控制面 HTTP 端口 |
| `DATABASE_PATH` | `/data/live.db` | SQLite 路径（容器内，`/data` 挂载到 `PERSIST_ROOT/control`） |
| `SESSION_SECRET` | 空 | 为空时自动读取/生成 `/data/session_secret` |
| `SESSION_SECRET_FILE` | `/data/session_secret` | Session 密钥持久化文件 |
| `SESSION_HTTPS_ONLY` | 启动脚本默认 `true` | 生产 HTTPS 环境保持 `true` |
| `PUBLIC_BASE_URL` | `https://xn.madliar.com:22222` | 生成观看链接使用的外部地址 |
| `LIVEKIT_PUBLIC_URL` | `wss://xn.madliar.com:22222` | 浏览器访问 LiveKit 的地址 |
| `LIVEKIT_URL` | `http://127.0.0.1:7880` | 控制面访问 LiveKit 的内网地址 |
| `LIVEKIT_API_KEY` / `LIVEKIT_API_SECRET` | 自动生成 | 由共享文件 `PERSIST_ROOT/shared/livekit.env` 提供 |
| `BROADCAST_TTL_SECONDS` | `21600` | 观看场次有效期（秒），默认 6 小时；创建场次和每次点击“开始直播”时重新计时 |

### media

- `LIVEKIT_API_KEY`、`LIVEKIT_API_SECRET`：自动生成并保存在 `PERSIST_ROOT/shared/livekit.env`，需要轮换时修改该文件后重启 media 和 control 两个容器
- `livekit.yaml.template` 中媒体端口：7880 / 7881 / 50000-50100 udp
- `rtc.use_external_ip: true`：适合有公网 IP 的云服务器；如服务器在 NAT 后需要额外配置 `node_ip`

## 多子域名/多容器

同一台宿主机运行多个容器时，需要保证：

1. `nginx/nginx.conf` 使用不同的监听端口
2. 启动时指定不同的容器名：

```bash
DOCKER_NAME=nginx-other ./run_in_docker.sh
```

控制面和媒体面也支持通过 `DOCKER_NAME`、`DOCKER_IMAGE`、`APP_PORT`、`PERSIST_ROOT` 等环境变量调整，避免端口、容器名和持久化目录冲突。

## 已知边界

- 观看直播必须是已登录的注册用户；游客无法打开观看页、验证密码或加入房间。`viewerId` 由登录账号稳定生成，同一账号清 Cookie、换浏览器或重新登录仍保持同一观众身份
- 踢人封禁按“场次 + 注册账号”生效；主播结束直播、从首页重新进入生成新场次或密码过期后会重置
- 观看链接包含 `session_id` 和 URL Fragment 中的 E2EE 密钥；完整链接属于访问凭证，请只分享给可信观众。原始 E2EE 密钥不经过服务端；主播端只上传 SHA-256 校验值用于在加入前拒绝错误 key，校验值不可逆，不能用于解密音视频；没有 key 或 key 错误的用户无法进入房间，不会建立媒体连接。聊天和快捷反馈目前仍走服务端 WebSocket，未做端到端加密
- 修改 URL Fragment 中的 key 后如果页面只发生同文档 hash 变化，观看页会自动刷新；关闭标签页后建议新开标签页粘贴新链接，避免浏览器恢复旧页面缓存
- 当前 E2EE 仅支持 Chrome/Chromium；Safari、Firefox 或 iOS 上的 Chrome 若能力检测不通过会被阻止开始直播/观看，不会降级为明文
- 主播离开直播页会暂停推流，旧场次和观看链接在有效期（最近一次点击“开始直播”后 6 小时内）仍保留；到期后场次自动结束、旧链接失效、观众被强制下线。刷新推流页可恢复当前有效场次和本地 E2EE 密钥；从首页点击“进入直播”会立即生成新场次、新 session_id 和新密钥
- 浏览器推流要求 HTTPS，且主播直播期间不要锁屏、切后台或关闭页面
- 直播中切换摄像头、画质、画面比例会短暂重建视频轨，期间观众端显示等待画面；音频和直播房间不会中断。部分手机或摄像头不允许同时打开两路采集时会先释放旧轨再获取新轨，失败时自动进入关闭摄像头状态，可点“开启摄像头”重试
- 滤镜和填充方式可直播中实时调整
- 1080p 取决于摄像头是否支持以及本地上行带宽；观众端关闭 adaptiveStream 后会订阅最高层，流量消耗会高于自适应模式
- 滤镜使用浏览器 CSS filter 实现，作用于主播预览和观众端播放画面，不会写入服务端媒体流，也不影响录制/截图等外部消费方式
- 浏览器之间可能因 NAT/防火墙无法直连，条件允许时可后续增加 TURN（如 coturn）作为兜底
- 当前 LiveKit 配置只使用 `use_external_ip` + UDP 端口直连；如果云厂商安全组限制 UDP，可放行 TCP 7881 作为 fallback
- 当前为邀请码注册，不再开放自由注册；完整邀请码只显示一次，请超级用户妥善保存并注意使用次数与有效期。系统不按 IP 限流，按账号的 Python 层指数退避主要防脚本暴力尝试，避免误伤同一出口 IP 下的正常用户；如果站点公开暴露仍建议在云防火墙/WAF 层按需补充 DDoS 防护

## 安全注意

- 不要提交 `.env`、`Ali_Key`、`Ali_Secret`、私钥和证书文件
- 自动生成的 `livekit.env`、`session_secret`、`live.db` 位于宿主机持久化目录，注意目录权限和备份，不要公开分享
- 部署完成后尽快注册 `supernas`，防止唯一超级用户名被他人先占用
- 正式证书由 acme.sh 在运行期生成，缺失时 entrypoint 会临时生成自签占位证书
- 如密钥曾经泄露，请立即在阿里云控制台及对应服务轮换
