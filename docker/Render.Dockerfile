# One public port. Keep ADK dependencies separate from the LangGraph environment.
FROM python:3.13-slim AS notes
COPY notes/requirements.txt /tmp/requirements.txt
RUN python -m venv /opt/notes && /opt/notes/bin/pip install --no-cache-dir -r /tmp/requirements.txt

FROM python:3.13-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPENBLAS_NUM_THREADS=1 \
    OMP_NUM_THREADS=1 RAYON_NUM_THREADS=1 MALLOC_ARENA_MAX=2
COPY pyproject.toml README.md ./
COPY src ./src
RUN python -m pip install --no-cache-dir '.[google]' && PAPERDESK_COMPACT=1 python -m paperdesk.agent.embeddings && useradd -m -u 10001 paperdesk
COPY --from=notes /opt/notes /opt/notes
COPY notes/app /service/app
COPY docker/render_start.py /app/start.py
USER paperdesk
EXPOSE 10000
CMD ["python", "/app/start.py"]
