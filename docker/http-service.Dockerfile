FROM python:3.13-slim

WORKDIR /service
COPY docker/http_service.py ./http_service.py
CMD ["python", "http_service.py"]
