# live-xn

用于通过 Docker + Nginx + acme.sh 自动申请和续期子域名 HTTPS 证书，并部署 `nginx` 配置。

## 目录说明

- `deploy.ps1`：本地 Windows 增量同步脚本，将当前仓库镜像到远端 `/root/live-xn`
- `nginx/Dockerfile`：构建带 acme.sh 的 Nginx 镜像
- `nginx/build.sh`：构建镜像
- `nginx/run_in_docker.sh`：启动一个负责单个子域名的容器
- `nginx/nginx.conf`：Nginx 配置，按需修改监听端口、反向代理等
- `nginx/root/entrypoint.sh`：启动时初始化 ACME、签发/安装证书并启动 Nginx
- `nginx/acme.sh-3.0.7.tar.gz`：内置 acme.sh 安装包

## 部署前准备

### 1. 服务器环境

- Linux 服务器，已安装 Docker，当前用户有 Docker 权限
- 已配置从本机到服务器的 SSH 免密登录（`deploy.ps1` 默认使用 `root@xn.madliar.com:19922`）
- 确认挂载目录存在：
  - `/share/backup_minio/cer_ref`：保存 ACME 账户数据和证书
  - `/share/supernas`：按需挂载的业务目录

### 2. DNS API 凭证

在服务器的 `~/.zshrc` 中导出阿里云 DNS API 凭证，不要提交到仓库：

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
- `proxy_pass`：上游服务地址（当前配置中按需补充）

证书路径由 `entrypoint.sh` 自动软链接到当前域名，不需要手动改。

### 4. 构建参数（可选）

`nginx` 镜像支持构建参数 `ACME_EMAIL`，默认是 `admin@example.com`。需要指定真实邮箱时：

```bash
ACME_EMAIL=you@example.com ./build.sh
```

或直接执行：

```bash
docker build --build-arg ACME_EMAIL=you@example.com -t calom1992/ng-auto-fresh-ssl:v1 .
```

## 部署和启动

### 本地同步到服务器

```powershell
.\deploy.ps1 -DryRun   # 预览变更
.\deploy.ps1           # 增量同步
```

### 服务器上构建并启动

```bash
cd /root/live-xn/nginx
./build.sh
./run_in_docker.sh
```

首次启动会自动生成自签占位证书，随后通过阿里云 DNS API 签发正式证书并 reload Nginx。

### 健康检查

```bash
curl -k https://127.0.0.1:22222/healthz
curl -k -6 https://[::1]:22222/healthz
```

正常返回 `ok`。

## 多子域名/多容器

同一台宿主机运行多个容器时，需要保证：

1. `nginx/nginx.conf` 使用不同的监听端口
2. 启动时指定不同的容器名：

```bash
DOCKER_NAME=nginx-other ./run_in_docker.sh
```

## 安全注意

- 不要提交 `.env`、`Ali_Key`、`Ali_Secret`、私钥和证书文件
- 正式证书由 acme.sh 在运行期生成，缺失时 entrypoint 会临时生成自签占位证书
- 如密钥曾经泄露，请立即在阿里云控制台轮换
