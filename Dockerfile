# ClipVault Studio in one image: web server, clip pipeline and ffmpeg.
#
# Layer order is deliberate — system packages first, Python packages next,
# application code last — so rebuilding after a code change reuses the
# slow layers instead of reinstalling everything.
FROM python:3.11-slim

# ffmpeg does the cutting and caption burn-in; the font packages cover the
# scripts captions may need; bzip2 unpacks the speech model.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg ca-certificates bzip2 fonts-noto-core fonts-noto-cjk fonts-noto-color-emoji \
 && rm -rf /var/lib/apt/lists/*

# yt-dlp shells out to a JavaScript runtime for some YouTube pages.
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY studio studio
COPY web web

ENV CLIPVAULT_STUDIO_DATA=/data \
    CLIPVAULT_STUDIO_HOST=0.0.0.0 \
    CLIPVAULT_STUDIO_PORT=8765 \
    CLIPVAULT_STUDIO_TRUST_PROXY=1 \
    PYTHONUNBUFFERED=1
VOLUME /data
EXPOSE 8765

# First start downloads the speech model (about 480 MB) into /data/models,
# so the start period is generous: failures inside it do not count, and a
# slow first boot is not mistaken for a dead container.
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/healthz', timeout=4)"

CMD ["python", "-m", "studio.server"]
