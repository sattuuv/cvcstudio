# Speech-to-text worker image: the same codebase, built for an NVIDIA
# graphics card (CUDA 12). Build from the project root:
#   docker build -f deploy/gpu/Dockerfile -t clipvault-studio-asr .
FROM python:3.11-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates bzip2 libasound2 \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .

# Same requirements as the app, except the speech library is swapped for
# its CUDA build, plus the NVIDIA runtime libraries that build loads.
RUN grep -v '^sherpa-onnx' requirements.txt > r.txt \
 && pip install --no-cache-dir -r r.txt \
 && pip install --no-cache-dir "sherpa-onnx==2.0.1+cuda12.cudnn9.onnxruntime1.28.2" -f https://k2-fsa.github.io/sherpa/onnx/cuda.html \
 && pip install --no-cache-dir nvidia-cublas-cu12 "nvidia-cudnn-cu12>=9,<10" nvidia-cufft-cu12 nvidia-curand-cu12 \
      nvidia-cuda-runtime-cu12 nvidia-cuda-nvrtc-cu12 nvidia-nvjitlink-cu12
COPY studio studio

# The pip-installed NVIDIA libraries are not on the loader path by
# default; point LD_LIBRARY_PATH at each one the speech library needs.
ENV N=/usr/local/lib/python3.11/site-packages/nvidia
ENV LD_LIBRARY_PATH=$N/cublas/lib:$N/cudnn/lib:$N/cufft/lib:$N/curand/lib:$N/cuda_runtime/lib:$N/cuda_nvrtc/lib:$N/nvjitlink/lib \
    CLIPVAULT_STUDIO_DATA=/data \
    CLIPVAULT_STUDIO_ASR_PROVIDER=cuda \
    CLIPVAULT_STUDIO_ASR_MODEL=sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-fp16 \
    PYTHONUNBUFFERED=1
VOLUME /data
EXPOSE 9000

# First start fetches the speech model (about 1.1 GB) before the worker
# answers, hence the long start period before failures begin to count.
HEALTHCHECK --interval=30s --timeout=5s --start-period=600s --retries=3 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9000/healthz', timeout=4)"

CMD ["sh", "-c", "python -m studio.fetch_model && python -m studio.asr_worker"]
