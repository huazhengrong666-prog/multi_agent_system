# ============================================================================
# 电商经营日报系统 — Docker 镜像
# ============================================================================
# 构建:  docker build -t ecommerce-dashboard .
# 运行:  docker run -p 8501:8501 --env-file .env ecommerce-dashboard
# ============================================================================

FROM python:3.12-slim

LABEL maintainer="ecommerce-ops"
LABEL description="AI-Native E-Commerce Operations Intelligence Dashboard"

# ---- 系统依赖 ----
RUN apt-get update && apt-get install -y --no-install-recommends \
    # SQLite 客户端 (调试用)
    sqlite3 \
    && rm -rf /var/lib/apt/lists/*

# ---- 应用目录 ----
WORKDIR /app

# ---- 依赖安装 (分层缓存) ----
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- 源码复制 ----
COPY . .

# ---- 数据目录挂载点 ----
RUN mkdir -p /app/data /app/output/reports

# ---- Streamlit 配置 ----
ENV STREAMLIT_SERVER_PORT=8501
ENV STREAMLIT_SERVER_ADDRESS=0.0.0.0
ENV STREAMLIT_SERVER_HEADLESS=true
ENV STREAMLIT_BROWSER_GATHER_USAGE_STATS=false
ENV STREAMLIT_SERVER_ENABLE_CORS=false
ENV STREAMLIT_SERVER_ENABLE_XSRF_PROTECTION=false

# ---- 健康检查 ----
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8501/_stcore/health')" || exit 1

# ---- 入口 ----
EXPOSE 8501

CMD ["streamlit", "run", "app.py", "--server.port=8501", "--server.address=0.0.0.0"]
