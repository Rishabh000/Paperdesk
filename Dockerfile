FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN python -m pip install --no-cache-dir . && python -m paperdesk.agent.embeddings && useradd --create-home --uid 10001 paperdesk
USER paperdesk
EXPOSE 8000
CMD ["uvicorn", "paperdesk.api.server:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers"]
