FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt pyproject.toml ./
RUN pip install --no-cache-dir -r requirements.txt

COPY src ./src

ENV VERIMESH_PUBLIC=1
ENV PORT=8000
EXPOSE 8000

CMD ["sh", "-c", "python -m src.cli serve --reset --db /tmp/verimesh.db --port ${PORT:-8000}"]
