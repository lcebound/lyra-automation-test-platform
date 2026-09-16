FROM python:3.12-slim
WORKDIR /app
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock
COPY src ./src
ENV PYTHONPATH=/app/src
CMD ["uvicorn", "game_test_agent.api.main:app", "--host", "0.0.0.0", "--port", "8090"]
