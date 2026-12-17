# multi-agent (bt-agent) 运行镜像
# 启动方式与端口保持不变：uvicorn web_server:app --host 0.0.0.0 --port 9876
# 运行时数据全部落在容器内，不依赖外部挂载

# ---- 阶段1：构建前端静态资源（保证镜像内 JS/CSS 与源码一致，不再 404）----
FROM node:20-alpine AS frontend-build

WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend/ ./
# 只跑 vite build（跳过 package.json build script 里的 cp 后置步骤，容器内无 ../static）
RUN npx vite build --emptyOutDir
# 构建产物在 /build/dist/（index.html + assets/*）

# ---- 阶段2：Python 运行镜像 ----
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# git 供 update_manager 检测/拉取更新；curl 供健康检查
RUN apt-get update \
    && apt-get install -y --no-install-recommends git curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# 先装依赖（利用 Docker 层缓存）
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# 复制应用代码（.dockerignore 已排除 .venv/.git/logs 等运行时数据）
COPY . /app

# 用阶段1构建产物覆盖前端静态资源：
#   - dist/index.html → /app/index.html（入口，引用 /static/assets/*）
#   - dist/assets/*   → /app/static/assets/
#   - dist/index.html → /app/static/index.html（独立入口）
COPY --from=frontend-build /build/dist/index.html /app/index.html
COPY --from=frontend-build /build/dist/index.html /app/static/index.html
COPY --from=frontend-build /build/dist/assets/ /app/static/assets/

EXPOSE 9876

CMD ["python", "-m", "uvicorn", "web_server:app", "--host", "0.0.0.0", "--port", "9876"]
