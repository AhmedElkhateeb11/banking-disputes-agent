#!/usr/bin/env bash
# Run one Colab GPU from WSL. Usage is billed in compute units until you run `down`.
#   bash scripts/colab.sh up [L4|T4]     start the machine and copy the serving script to it
#   bash scripts/colab.sh tunnel         keep this open: forwards 127.0.0.1:8000 to the model server
#   bash scripts/colab.sh serve qwen     load one model (second window; needs the tunnel)
#   bash scripts/colab.sh down           stop the machine and show the balance
set -euo pipefail
name=niletrust
key=~/.ssh/colab_niletrust
socket=~/.ssh/colab.sock
root=$(cd "$(dirname "$0")/.." && pwd)

case "${1:-}" in
  up)
    mkdir -p ~/.ssh && chmod 700 ~/.ssh
    [ -f "$key" ] || ssh-keygen -q -t ed25519 -N '' -C "$name" -f "$key"
    colab new -s "$name" --gpu "${2:-L4}"
    colab upload -s "$name" "$root/scripts/colab_serve.py" /content/colab_serve.py
    colab upload -s "$name" "$root/config/models.yaml" /content/models.yaml
    ;;
  tunnel)
    # Colab accepts one SSH connection at a time, so `serve` reuses this one through the socket.
    # Host keys change with every machine; the connection itself goes through the signed-in Colab CLI.
    rm -f "$socket"
    exec ssh -N -M -S "$socket" -i "$key" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
      -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 \
      -o "ProxyCommand=colab ssh --proxy-mode --force -s $name -i $key" \
      -L 127.0.0.1:8000:127.0.0.1:8000 root@colab
    ;;
  serve)
    mkdir -p "$root/.cache"
    ssh -S "$socket" root@colab python3 /content/colab_serve.py "${@:2}" | tee "$root/.cache/serve.log"
    sed -n 's/^REPORT //p' "$root/.cache/serve.log" > "$root/.cache/server-$2.json"
    ;;
  down)
    colab stop -s "$name"
    colab usage
    ;;
  *)
    sed -n '2,7p' "$0"
    exit 2
    ;;
esac
