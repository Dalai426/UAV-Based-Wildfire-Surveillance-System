FROM python:3.13-slim

WORKDIR /app

COPY cloud-sync/requirements.txt .

# Install Python dependencies
RUN pip install --no-cache-dir -r requirements.txt

# Install traffic control
RUN apt-get update \
    && apt-get install -y --no-install-recommends iproute2 \
    && rm -rf /var/lib/apt/lists/*


COPY cloud-sync/app ./app
COPY shared_logger ./shared_logger

# # Run Cloud Sync as a non-root user in Core's shared data group.
# RUN groupadd --gid 10000 gsdata \
#     && useradd --uid 10002 --gid gsdata \
#        --create-home --shell /usr/sbin/nologin cloudsync

# USER cloudsync

CMD ["python", "-m", "app.main"]
