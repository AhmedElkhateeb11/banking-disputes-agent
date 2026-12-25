# Run a model on Colab

You need WSL Ubuntu with the Colab CLI signed in. Run the `colab.sh` commands inside WSL, from the repo folder.

1. `bash scripts/colab.sh up L4 60` starts one L4 for at most 60 minutes. **Billing starts here.** It refuses to start if the project would pass its 80-unit limit (`results/gpu_usage.csv`). `up L4 60 T4` asks for one T4 if Colab has no L4; if that is full too, it stops and refuses new requests for an hour.
2. `bash scripts/colab.sh tunnel` and leave it open.
3. In a second window: `bash scripts/colab.sh serve qwen` (or `gemma`, or `gpt-oss`). Loading another model stops the first.
4. In PowerShell: `uv run python -m scripts.serving_probe qwen --server-report .cache/server-qwen.json`
5. `bash scripts/colab.sh down`. **Billing stops here.** Check that it prints `0.00/hr`. If you forget, the timer from step 1 does it, as long as WSL is still running.

If SSH answers "Already-active SSH session", a second connection is open. Colab allows one.
