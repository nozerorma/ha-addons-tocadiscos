#!/bin/sh
# Reads the add-on options and starts the bridge (python builds argv, so the gate may contain spaces).
set -eu
exec python3 - <<'EOF'
import json, os
o = json.load(open("/data/options.json"))
argv = ["python3", "-u", "/wled_sound_bridge.py", "render",
        "--host", o["host"], "--source", o["source"], "--gate", o["gate"],
        "--attack", str(o["attack"]), "--decay", str(o["decay"]),
        "--softness", str(o["softness"]), "--floor", str(o["floor"]),
        "--min-peak", str(o["min_peak"]), "--curve", str(o["curve"])]
os.execvp(argv[0], argv)
EOF
