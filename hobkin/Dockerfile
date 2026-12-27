FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
COPY requirements.txt /app/
RUN pip install -r /app/requirements.txt
COPY *.py /app/
CMD ["python3", "/app/app.py"]
