FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py products.json ./
# As variáveis (BOT_TOKEN, ADMIN_CHAT_IDS, IBAN, ...) vêm da plataforma
# (Railway/Render/etc.) ou de um ficheiro .env montado em /app/.env
CMD ["python", "bot.py"]
