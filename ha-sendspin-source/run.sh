#!/bin/sh
# Reads the add-on options and starts the Sendspin source; settings and pairing live in /data (persistent).
set -eu
OPT=/data/options.json
NAME=$(jq -r .name "$OPT"); DEV=$(jq -r .audio_device "$OPT"); CODEC=$(jq -r .codec "$OPT")
RATE=$(jq -r '.sample_rate // 44100' "$OPT"); THR=$(jq -r .signal_threshold "$OPT"); LOG=$(jq -r .log_level "$OPT")
echo "Inputs visible to PortAudio:"; sendspin audio-devices inputs || true
exec sendspin source --name "$NAME" --audio-device "$DEV" --codec "$CODEC" --sample-rate "$RATE" \
  --signal-threshold "$THR" --log-level "$LOG" --settings-dir /data/sendspin
