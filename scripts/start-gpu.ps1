# Native CPU startup (optional — Docker is the recommended deployment).
# Run:  docker compose up -d --build
Set-Location (Split-Path $PSScriptRoot -Parent)
$env:VISION_DEVICE = "cpu"
$env:ONNX_PROVIDER = "CPU"
uvicorn backend.main:app --host 0.0.0.0 --port 8000 --reload
