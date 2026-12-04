FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml ./
COPY backend ./backend
COPY plugins ./plugins
COPY datasets ./datasets
RUN pip install --no-cache-dir . && useradd --create-home harness && mkdir -p /app/data && chown harness /app/data
USER harness
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "backend.app.main:app", "--host", "0.0.0.0", "--port", "8000"]
