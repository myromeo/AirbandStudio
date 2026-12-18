FROM mirror.gcr.io/library/python:3.12-slim
COPY airband_sim /app/airband_sim
RUN useradd --uid 10001 --create-home airband && install -d -o 10001 -g 10001 /run/airband
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1
USER airband
# Exit code 75 (reload) and config changes are handled by the restart policy.
CMD ["python", "-m", "airband_sim.server"]
