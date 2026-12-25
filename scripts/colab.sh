#!/usr/bin/env bash
# Run one Colab GPU from WSL. Usage is billed in compute units until you run `down`.
#   bash scripts/colab.sh up [L4|T4] [minutes] [other GPU]   start the machine; it stops itself after 60
#                                        minutes or yours. The other GPU is asked for once if the first is full
#   bash scripts/colab.sh tunnel         keep this open: forwards 127.0.0.1:8000 to the model server
#   bash scripts/colab.sh serve qwen     load one model (second window; needs the tunnel)
#   bash scripts/colab.sh down           stop the machine and show the balance
set -euo pipefail
# One request per `up`. The CLI would otherwise repeat a refused GPU request 3 more times by itself.
# Colab blocked the account on 22 Dec 2026 after many quick retries: when there is no GPU, a person decides
# when to try again (gpu_budget.py refuses for an hour).
export COLAB_CLI_ASSIGN_RETRIES=0
name=niletrust
key=~/.ssh/colab_niletrust
socket=~/.ssh/colab.sock
timer=~/.ssh/colab_timer.pid
root=$(cd "$(dirname "$0")/.." && pwd)

reply=$root/.cache/colab_reply.txt  # what Colab answered to the last request

request() { colab new -s "$name" --gpu "$1" 2>&1 | tee "$reply"; }

no_machine() { colab sessions 2>/dev/null | grep -q "No active sessions"; }

give_up() {
  if colab sessions 2>/dev/null | grep -qw "$name"; then
    colab stop -s "$name"; python3 "$root/scripts/gpu_budget.py" stop
  else
    python3 "$root/scripts/gpu_budget.py" cancel
  fi
  exit 1
}

case "${1:-}" in
  up)
    mkdir -p "$root/.cache"
    mkdir -p ~/.ssh && chmod 700 ~/.ssh
    [ -f "$key" ] || ssh-keygen -q -t ed25519 -N '' -C "$name" -f "$key"
    python3 "$root/scripts/gpu_budget.py" start --gpu "${2:-L4}" --minutes "${3:-60}"
    # No machine, no bill: a refused start removes its booking. But a lost reply can hide a machine that
    # was created, so look once: if it exists, stop it and keep the time used.
    request "${2:-L4}" || {
      # The other GPU gets one request, and only when Colab said "no capacity" and confirms no machine
      # exists. Any other answer (a block, a sign-in error, a lost reply) ends here.
      if [ -n "${4:-}" ] && grep -q "HTTP 503" "$reply" && no_machine; then
        python3 "$root/scripts/gpu_budget.py" switch --gpu "$4"
        request "$4" || give_up
      else
        give_up
      fi
    }
    # A forgotten session must not keep billing. `down` cancels this timer.
    setsid nohup bash -c "sleep $(( ${3:-60} * 60 )); rm -f '$timer'; bash '$root/scripts/colab.sh' down" \
      > /dev/null 2>&1 < /dev/null &
    echo $! > "$timer"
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
    [ ! -f "$timer" ] || { pkill -s "$(cat "$timer")" || true; rm -f "$timer"; }
    colab stop -s "$name"
    python3 "$root/scripts/gpu_budget.py" stop
    colab usage
    ;;
  *)
    sed -n '2,8p' "$0"
    exit 2
    ;;
esac
