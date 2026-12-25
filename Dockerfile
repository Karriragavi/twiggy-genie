FROM python:3.12-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends espeak-ng ca-certificates curl unzip && rm -rf /var/lib/apt/lists/*
# Small Apache-2.0 Vosk models; voice audio stays within this service.
RUN mkdir /app/voice-models && cd /app/voice-models \
 && curl --retry 3 -fsSL https://alphacephei.com/vosk/models/vosk-model-small-en-in-0.4.zip -o en.zip \
 && curl --retry 3 -fsSL https://alphacephei.com/vosk/models/vosk-model-small-hi-0.22.zip -o hi.zip \
 && curl --retry 3 -fsSL https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip -o en-us.zip \
 && echo '30f26242c4eb449f948e42cb302dd7a686cb29a3423a8367f99ff41780942498  en-us.zip' | sha256sum -c - \
 && echo '20663dcac4d5cb783a579c54d98339344a688e4ec6e1b4a4b059fd1235454cc7  en.zip' | sha256sum -c - \
 && echo '7c50a10866889f0ac21d912c20537a055a597ed09fc1d3e5bcd798f9f0017e48  hi.zip' | sha256sum -c - \
 && unzip -q en.zip && unzip -q hi.zip && unzip -q en-us.zip && rm en.zip hi.zip en-us.zip
# Pinned Apache-2.0 FLAN-T5-small ONNX weights (Xenova quantization). No API key.
RUN mkdir /app/local-llm && cd /app/local-llm \
 && curl --retry 3 -fsSL https://huggingface.co/Xenova/flan-t5-small/resolve/311454e83bc784267fd7eef5940ee854144abbec/tokenizer.json -o tokenizer.json \
 && curl --retry 3 -fsSL https://huggingface.co/Xenova/flan-t5-small/resolve/311454e83bc784267fd7eef5940ee854144abbec/onnx/encoder_model_quantized.onnx -o encoder_model_quantized.onnx \
 && curl --retry 3 -fsSL https://huggingface.co/Xenova/flan-t5-small/resolve/311454e83bc784267fd7eef5940ee854144abbec/onnx/decoder_model_quantized.onnx -o decoder_model_quantized.onnx \
 && echo 'd7af4599a1914d04aaf44839418757f40ccca4c78033edeba369484978378335  tokenizer.json' | sha256sum -c - \
 && echo '968ce399b8dcdfd4c36833db51e9f78f327f7272ee9e2777fc2b3c8693208e90  encoder_model_quantized.onnx' | sha256sum -c - \
 && echo '7f090cbd1281a9c896a070b424ceb18df45da6e78d16895a14c72387708db216  decoder_model_quantized.onnx' | sha256sum -c -
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY twiggy ./twiggy
COPY web ./web
COPY data ./data
RUN useradd -m -u 10001 twiggy && mkdir /app/state && chown twiggy:twiggy /app/state
ENV PYTHONUNBUFFERED=1 TWIGGY_DB=/app/state/twiggy.db PORT=8000
EXPOSE 8000
CMD ["python","-m","twiggy.entrypoint"]
