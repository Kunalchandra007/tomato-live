FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --create-home tomato
COPY app app
COPY alembic alembic
COPY alembic.ini .
COPY scripts scripts
COPY tests tests
USER tomato
CMD ["python", "scripts/start.py"]
