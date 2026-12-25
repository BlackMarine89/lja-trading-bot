#!/usr/bin/env python3
"""
LLM Server untuk bot trading Jarvis
====================================
OpenAI-compatible API server berjalan di Mac Mini.
Bot panggil http://localhost:8789/v1/chat/completions tiap siklus (~2 detik).
Model: Qwen 2.57B Q4_K_M, load sekali, serve terus.
"""

import json
import time
import os
import sys
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from threading import Lock

MODEL_PATH = os.path.join(os.path.dirname(__file__), "..", "models", "qwen2.5-7b-q4km.gguf")
PORT = int(os.environ.get("LLM_SERVER_PORT", "8789"))
HOST = os.environ.get("LLM_SERVER_HOST", "0.0.0.0")

# Global model instance
_model = None
_model_lock = Lock()
_gen_lock = Lock()      # llama.cpp tidak aman untuk generate paralel: permintaan diantre satu per satu (server berutas agar tidak menolak koneksi)
_load_time = 0

def get_model():
    global _model, _load_time
    if _model is None:
        with _model_lock:
            if _model is None:
                from llama_cpp import Llama
                print(f"[LLM] Loading model from {MODEL_PATH}...")
                t0 = time.time()
                _model = Llama(
                    model_path=MODEL_PATH,
                    n_ctx=int(os.environ.get("LLM_N_CTX", "12288")),   # 9 Okt 2026: prompt orkestra V2 (12 kandidat + argumen stage) > 4096 token
                    n_threads=6,
                    n_gpu_layers=-1,  # Metal GPU M4
                    n_batch=512,
                    verbose=False,
                )
                _load_time = time.time() - t0
                print(f"[LLM] Model loaded in {_load_time:.1f}s")
    return _model


class LLMHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Suppress default logging
        pass

    def do_GET(self):
        if self.path == "/health":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            model = get_model()
            self.wfile.write(json.dumps({
                "status": "ok",
                "model": "qwen2.5-7b-q4km",
                "load_time_s": round(_load_time, 1),
            }).encode())
        elif self.path == "/v1/models":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({
                "data": [{"id": "qwen2.5-7b-q4km", "object": "model"}]
            }).encode())
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        if self.path == "/v1/chat/completions":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(content_length))

                model = get_model()
                messages = body.get("messages", [])
                max_tokens = body.get("max_tokens", 200)
                temperature = body.get("temperature", 0.1)

                t0 = time.time()
                with _gen_lock:
                    output = model.create_chat_completion(
                        messages=messages,
                        max_tokens=max_tokens,
                        temperature=temperature,
                    )
                elapsed = time.time() - t0

                # Add timing info
                output["usage"]["total_time_ms"] = int(elapsed * 1000)

                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(output).encode())

            except Exception as e:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"error": str(e)}).encode())
        else:
            self.send_response(404)
            self.end_headers()


def main():
    print(f"[LLM] Starting server on {HOST}:{PORT}")
    print(f"[LLM] Model: {MODEL_PATH}")

    # Pre-load model
    get_model()

    ThreadingHTTPServer.request_queue_size = 64
    ThreadingHTTPServer.daemon_threads = True
    server = ThreadingHTTPServer((HOST, PORT), LLMHandler)
    print(f"[LLM] Ready on http://{HOST}:{PORT}")
    print(f"[LLM] Endpoints: /health, /v1/models, /v1/chat/completions")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[LLM] Shutting down")
        server.shutdown()


if __name__ == "__main__":
    main()