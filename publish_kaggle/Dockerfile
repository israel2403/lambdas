FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/work \
    TMPDIR=/work/tmp \
    XDG_CACHE_HOME=/work/.cache \
    KAGGLE_CONFIG_DIR=/etc/kaggle \
    VERBOSE=false \
    VERBOSE_OUTPUT=false

RUN groupadd --gid 10001 publisher \
    && useradd --uid 10001 --gid 10001 --home-dir /work --no-create-home publisher \
    && mkdir -p /app /work/tmp /etc/kaggle \
    && chown -R 10001:10001 /work \
    && chmod 0700 /work /work/tmp
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY publish.py /app/publish.py
USER 10001:10001
WORKDIR /work
ENTRYPOINT ["python", "/app/publish.py"]
