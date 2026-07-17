# capture-env — Stage 0 ENV-A 컨테이너 (스펙 T-A1)
# python3.11-slim + Google platform-tools(adb) + 캡처 스택
FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
        libgl1 libglib2.0-0 ffmpeg openssl curl unzip usbutils \
    && rm -rf /var/lib/apt/lists/*

# apt 의 adb 는 glibc 문제 → Google platform-tools 사용 (teleop_dev 검증)
RUN curl -fsSL -o /tmp/pt.zip \
        https://dl.google.com/android/repository/platform-tools-latest-linux.zip \
    && unzip -q /tmp/pt.zip -d /opt && rm /tmp/pt.zip
ENV PATH="/opt/platform-tools:${PATH}"

WORKDIR /app
COPY libs/canonical_schema /app/libs/canonical_schema
RUN pip install --no-cache-dir -e /app/libs/canonical_schema

COPY pyproject.toml /app/
COPY host /app/host
COPY tools /app/tools
COPY xr_client /app/xr_client
RUN pip install --no-cache-dir -e ".[cam,apriltag,dev]"

# 재현성: 이미지 빌드 시점의 repo 커밋 (metadata.capture_env)
ARG GIT_SHA=unknown
ENV CAPTURE_ENV_COMMIT=${GIT_SHA}
ENV CAPTURE_DATA_DIR=/data/episodes

EXPOSE 8443 8765
CMD ["bash"]
