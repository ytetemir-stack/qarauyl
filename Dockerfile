# Distroless: Python and its libraries, no shell and no package manager.
FROM gcr.io/distroless/python3-debian13

COPY src/qarauyl /app/qarauyl
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
VOLUME /data
ENTRYPOINT ["/usr/bin/python3", "-m", "qarauyl"]
CMD ["run"]
