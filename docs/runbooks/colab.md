# Run a model on Colab

You need WSL Ubuntu with the Colab CLI signed in. Run the `colab.sh` commands inside WSL, from the repo folder.

1. `bash scripts/colab.sh up` starts one L4. **Billing starts here.**
2. `bash scripts/colab.sh tunnel` and leave it open.
3. In a second window: `bash scripts/colab.sh serve qwen` (or `gemma`, or `gpt-oss`). Loading another model stops the first.
4. In PowerShell: `uv run python -m scripts.serving_probe qwen --server-report .cache/server-qwen.json`
5. `bash scripts/colab.sh down`. **Billing stops here.** Check that it prints `0.00/hr`.

If SSH answers "Already-active SSH session", a second connection is open. Colab allows one.
